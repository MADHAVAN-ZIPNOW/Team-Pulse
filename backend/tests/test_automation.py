import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from types import SimpleNamespace

from app.auth.dependencies import get_current_session
from app.config import get_settings
from app.routes import automation_routes
from app.services.automation_store import AutomationStore, hide_secrets
from app.services.radar_store import FileStore


def make(tmp_path):
    return AutomationStore(FileStore(tmp_path))


def test_job_runs_from_queue_to_done_with_events_and_numbers(tmp_path):
    st = make(tmp_path)
    job = st.create("feature", "Add pagination to the orders API", "Abi@x.com", "orders")
    assert job["state"] == "queued" and job["by"] == "abi@x.com"
    got = st.claim("abi-pc")
    assert got["id"] == job["id"] and got["state"] == "working"
    assert st.claim("abi-pc") is None
    st.event(job["id"], "prompt", "Implement pagination")
    st.event(job["id"], "error", "pytest failed")
    st.event(job["id"], "commit", "Add pagination", {"branch": "feature/orders-page"})
    st.event(job["id"], "push", "pushed")
    j = st.event(job["id"], "pr", "PR raised", {"url": "https://dev.azure.com/x/pr/1"})
    assert j["state"] == "waiting_review" and j["pr"].endswith("/1") and j["branch"] == "feature/orders-page"
    st.finish(job["id"], True)
    s = st.summary()
    assert s["jobs"] == 1 and s["byState"]["done"] == 1 and s["errors"] == 1 and s["commits"] == 1 and s["prs"] == 1
    assert s["avgSeconds"] is not None
    with pytest.raises(ValueError):
        st.event(job["id"], "note", "late")


def test_claim_can_be_limited_to_one_person_and_bad_input_is_refused(tmp_path):
    st = make(tmp_path)
    a = st.create("pbi", "Build login page", "a@x.com")
    st.create("repo", "create a repo called shop", "b@x.com")
    assert st.claim("w", "b@x.com")["by"] == "b@x.com"
    assert st.claim("w", "a@x.com")["id"] == a["id"]
    with pytest.raises(ValueError):
        st.create("hack", "something", "a@x.com")
    with pytest.raises(ValueError):
        st.create("pbi", "  ", "a@x.com")


def test_secrets_are_hidden_before_saving(tmp_path):
    assert "abc123" not in hide_secrets("password = abc123 and Bearer abcdefghijklmnop1234")
    st = make(tmp_path)
    job = st.create("feature", "use token: hunter2hunter2 to log in", "a@x.com")
    assert "hunter2" not in st.get(job["id"])["text"]


def test_worker_routes_need_the_shared_token(tmp_path):
    app = FastAPI()
    app.include_router(automation_routes.router)
    app.state.automation = make(tmp_path)
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(worker_token="s3cret-worker")
    c = TestClient(app)
    job = app.state.automation.create("feature", "Add a search box", "a@x.com")
    assert c.post("/api/automation/worker/claim?name=pc1&who=a@x.com", headers={"X-Worker-Token": "s3cret-worker"}).json() == {"job": None}  # stopped: nothing handed out
    app.state.automation.set_enabled("a@x.com", True)
    assert c.post("/api/automation/worker/claim").status_code == 401
    assert c.post("/api/automation/worker/claim", headers={"X-Worker-Token": "wrong"}).status_code == 401
    h = {"X-Worker-Token": "s3cret-worker"}
    got = c.post("/api/automation/worker/claim?name=pc1&who=a@x.com", headers=h).json()["job"]
    assert got["id"] == job["id"]
    assert c.post(f"/api/automation/worker/jobs/{job['id']}/events", headers=h, json={"kind": "step", "text": "cloning"}).status_code == 200
    assert c.post(f"/api/automation/worker/jobs/{job['id']}/events", headers=h, json={"kind": "bogus", "text": "x"}).status_code == 409
    assert c.post(f"/api/automation/worker/jobs/{job['id']}/finish", headers=h, json={"ok": True}).status_code == 200


def test_worker_is_off_without_a_token(tmp_path):
    app = FastAPI()
    app.include_router(automation_routes.router)
    app.state.automation = make(tmp_path)
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(worker_token="")
    assert TestClient(app).post("/api/automation/worker/claim", headers={"X-Worker-Token": ""}).status_code == 401


def test_stage_and_progress_follow_what_the_worker_reported(tmp_path):
    from app.services.automation_store import stage_of

    st = make(tmp_path)
    j = st.create("auto", "I need a login page", "a@x.com")
    assert stage_of(st.get(j["id"])) == (0, 5)
    st.claim("w")
    st.event(j["id"], "step", "Plan: Login page (2 sub-tasks)")
    assert stage_of(st.get(j["id"]))[0] == 1
    st.event(j["id"], "commit", "abc API")
    idx, pct = stage_of(st.get(j["id"]))
    assert idx == 2 and 33 < pct < 50
    st.event(j["id"], "pr", "Pull request !1 into development", {"url": "https://x/1"})
    assert stage_of(st.get(j["id"])) == (3, 50)
    st.event(j["id"], "review", "Pull request !1 approved and merged into development", {"waited": "120"})
    assert stage_of(st.get(j["id"]))[0] == 4
    st.event(j["id"], "pr", "Release pull request !2 development into main")
    assert stage_of(st.get(j["id"]))[0] == 5
    st.finish(j["id"], True)
    assert stage_of(st.get(j["id"])) == (6, 100)
    s = st.summary()
    assert s["stages"][6] == 1 and s["reviewWaitSeconds"] == 120 and len(s["daily"]) == 14 and s["daily"][-1]["done"] == 1 and s["feed"]
    assert st.list()[0]["progress"] == 100 and st.list()[0]["stage"] == 6


def test_claude_is_off_until_a_person_presses_start_and_each_person_has_their_own_switch(tmp_path):
    st = make(tmp_path)
    assert st.enabled("a@x.com") is False
    st.set_enabled("A@x.com", True)
    assert st.enabled("a@x.com") is True and st.enabled("b@x.com") is False
    st.ping("pc", "a@x.com")
    assert st.workers()[0]["enabled"] is True
    st.set_enabled("a@x.com", False)
    assert st.enabled("a@x.com") is False


def test_worker_ping_reports_the_switch_and_a_stopped_person_cannot_queue_jobs(tmp_path):
    app = FastAPI()
    app.include_router(automation_routes.router)
    app.state.automation = make(tmp_path)
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(worker_token="t0k")
    c = TestClient(app)
    h = {"X-Worker-Token": "t0k"}
    assert c.post("/api/automation/worker/ping?name=pc&user=a@x.com", headers=h).json()["enabled"] is False
    body = {"kind": "pbi", "text": "5 x", "project": "P", "by": "a@x.com", "meta": {"pbi": "5"}}
    assert c.post("/api/automation/worker/jobs", headers=h, json=body).status_code == 409
    app.state.automation.set_enabled("a@x.com", True)
    assert c.post("/api/automation/worker/ping?name=pc&user=a@x.com", headers=h).json()["enabled"] is True
    assert c.post("/api/automation/worker/jobs", headers=h, json=body).status_code == 201


def test_summary_follows_the_chosen_dates_and_the_persons_own_day(tmp_path):
    import time as _t

    st = make(tmp_path)
    old = st.create("auto", "an old request", "a@x.com")
    new = st.create("auto", "a new request", "a@x.com")
    j = st.get(old["id"]); j["created"] = _t.time() - 20 * 86400; st.store.put(f"job_{old['id']}", j)
    now = _t.time()
    last7 = st.summary(now - 6 * 86400, now)
    last30 = st.summary(now - 29 * 86400, now)
    assert last7["jobs"] == 1 and last30["jobs"] == 2
    assert len(last7["daily"]) in (7, 8) and len(last30["daily"]) in (30, 31)
    assert sum(d["asked"] for d in last30["daily"]) == 2 and sum(d["asked"] for d in last7["daily"]) == 1
    assert st.summary(now + 86400, now + 2 * 86400)["jobs"] == 0                     # a range with nothing in it is simply empty
    assert len(st.summary(now - 400 * 86400, now)["daily"]) <= 92                       # never more than 92 bars
    assert new["id"]


def test_the_localhost_link_is_stored_listed_and_e_mailed_to_the_person_who_asked(tmp_path):
    import asyncio

    app = FastAPI()
    app.include_router(automation_routes.router)
    st = make(tmp_path)
    app.state.automation = st
    sent = []

    class Mail:
        async def send_message(self, subject, body, to): sent.append((subject, body, to))
    app.state.radar = SimpleNamespace(mailer=Mail())
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(worker_token="t0k")
    c = TestClient(app)
    h = {"X-Worker-Token": "t0k"}
    st.set_enabled("a@x.com", True)
    job = st.create("auto", "I need a login page", "a@x.com")
    st.claim("pc", "a@x.com")
    r = c.post(f"/api/automation/worker/jobs/{job['id']}/events", headers=h, json={"kind": "preview", "text": "Running", "meta": {"url": "http://localhost:7101", "repo": "shop", "project": "P", "branch": "feature/1-x"}})
    assert r.status_code == 200
    assert st.get(job["id"])["preview"]["url"] == "http://localhost:7101"
    assert len(sent) == 1 and sent[0][2] == ["a@x.com"] and sent[0][0].startswith("[Team Pulse] Claude finished") and "http://localhost:7101" in sent[0][1] and "App: Team Pulse" in sent[0][1]
    assert st.summary()["previews"][0]["url"] == "http://localhost:7101"
    # a link that is not localhost is never stored, so nothing outside can be shown as a "preview"
    j2 = st.create("auto", "another", "a@x.com"); st.claim("pc", "a@x.com")
    c.post(f"/api/automation/worker/jobs/{j2['id']}/events", headers=h, json={"kind": "preview", "text": "x", "meta": {"url": "https://evil.example"}})
    assert not st.get(j2["id"]).get("preview") and len(sent) == 1


def test_start_and_stop_work_through_the_real_routes_for_the_signed_in_person(tmp_path):
    from app.auth.dependencies import get_current_session

    app = FastAPI()
    app.include_router(automation_routes.router)
    st = make(tmp_path)
    app.state.automation = st
    me = SimpleNamespace(user=SimpleNamespace(email="Abi@X.com", name="Abi"))
    app.dependency_overrides[get_current_session] = lambda: me
    c = TestClient(app)
    assert c.get("/api/automation/status").json()["enabled"] is False           # off until Start
    assert c.post("/api/automation/switch", json={"enabled": True}).json() == {"enabled": True}
    assert c.get("/api/automation/status").json()["enabled"] is True and st.enabled("abi@x.com")
    assert c.post("/api/automation/switch", json={"enabled": False}).json() == {"enabled": False}
    assert c.get("/api/automation/status").json()["enabled"] is False
    # every route of the page answers (a crash in any of them stops the page from working)
    assert c.get("/api/automation/jobs").status_code == 200
    assert c.get("/api/automation/micro?tzo=-330").status_code == 200


def test_talk_answers_chat_directly_and_marks_real_work_as_a_task(tmp_path):
    from app.auth.dependencies import get_current_session, require_same_origin

    class FakeClaude:
        def __init__(self, answer):
            self.answer, self.prompts = answer, []

        async def run_custom(self, prompt, options, timeout=0):
            self.prompts.append((prompt, options))
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    def client(answer):
        app = FastAPI()
        app.include_router(automation_routes.router)
        app.state.automation = make(tmp_path)
        app.state.claude = FakeClaude(answer)
        app.dependency_overrides[get_current_session] = lambda: SimpleNamespace(user=SimpleNamespace(email="a@x.com", name="A"))
        app.dependency_overrides[require_same_origin] = lambda: None
        return TestClient(app), app.state.claude

    c, claude = client('Sure: {"task": false, "reply": "I am Claude, the assistant of your team.", "reply_ta": "நான் Claude, உங்கள் குழுவின் உதவியாளர்."}')
    r = c.post("/api/automation/talk", json={"text": "what's your name"}).json()
    assert r == {"task": False, "reply": "I am Claude, the assistant of your team.", "reply_ta": "நான் Claude, உங்கள் குழுவின் உதவியாளர்.", "summary": ""}
    prompt, options = claude.prompts[0]
    assert "what's your name" in prompt and options.model == "haiku" and options.tools == ["WebSearch", "WebFetch"]      # fast model; the web only, nothing on this PC
    c, _ = client('{"task": true, "reply": "I will create a login page with password reset."}')
    assert c.post("/api/automation/talk", json={"text": "I need a login page"}).json()["task"] is True
    # Claude failing or answering nonsense never creates work and never says something false: it says it could not answer
    for bad in (RuntimeError("down"), "not json at all", '{"task": false}'):
        c, _ = client(bad)
        got = c.post("/api/automation/talk", json={"text": "hello"}).json()
        assert got["task"] is False and "could not answer" in got["reply"] and got["reply_ta"]   # honest, and nothing is created


def test_transcribe_reads_a_recording_with_whisper_and_deletes_it(tmp_path, monkeypatch):
    import os

    from app.auth.dependencies import get_current_session, require_same_origin
    from app.services import voice_stt

    seen = {}

    def fake(path):
        seen["path"], seen["size"] = path, os.path.getsize(path)
        return {"text": "வணக்கம் create a login page", "language": "ta"}
    monkeypatch.setattr(voice_stt, "transcribe_file", fake)
    monkeypatch.setattr(voice_stt, "available", lambda: True)
    app = FastAPI()
    app.include_router(automation_routes.router)
    app.state.automation = make(tmp_path)
    app.dependency_overrides[get_current_session] = lambda: SimpleNamespace(user=SimpleNamespace(email="a@x.com", name="A"))
    app.dependency_overrides[require_same_origin] = lambda: None
    c = TestClient(app)
    audio = b"\x1a\x45\xdf\xa3" + b"x" * 5000
    r = c.post("/api/automation/transcribe", content=audio, headers={"Content-Type": "audio/webm"})
    assert r.status_code == 200 and r.json() == {"text": "வணக்கம் create a login page", "language": "ta"}
    assert seen["size"] == len(audio) and not os.path.exists(seen["path"])            # the recording is deleted straight after
    assert c.post("/api/automation/transcribe", content=b"tiny", headers={"Content-Type": "audio/webm"}).json() == {"text": "", "language": "en"}   # silence: nothing to read
    assert c.post("/api/automation/transcribe", content=b"x" * (7 * 1024 * 1024), headers={"Content-Type": "audio/webm"}).status_code == 413
    monkeypatch.setattr(voice_stt, "available", lambda: False)
    assert c.post("/api/automation/transcribe", content=audio, headers={"Content-Type": "audio/webm"}).status_code == 503


def test_fast_model_first_accurate_model_only_for_tamil_or_when_unsure(monkeypatch):
    from app.services import voice_stt

    used = []

    def fake_pass(model, path, language):
        used.append(model)
        table = {"fast-en": ("create a login page", -0.2, "en", 0.99), "acc-en": ("never used", -0.1, "en", 0.99),
                 "fast-ta": ("garbage tamil", -1.4, "ta", 0.9), "acc-ta": ("நல்ல தமிழ் பேச்சு", -0.4, "ta", 0.95)}
        return table[model]
    monkeypatch.setattr(voice_stt, "_pass", fake_pass)
    monkeypatch.setattr(voice_stt, "_load", lambda name="": ("fast-" if (name or voice_stt.FAST) == voice_stt.FAST else "acc-") + ("ta" if mode[0] == "ta" else "en"))
    mode = ["en"]
    assert voice_stt.transcribe_file("a.webm") == {"text": "create a login page", "language": "en"} and len(used) == 1       # English: one fast pass, nothing else
    used.clear(); mode[0] = "ta"
    out = voice_stt.transcribe_file("b.webm")
    assert out == {"text": "நல்ல தமிழ் பேச்சு", "language": "ta"} and len(used) == 2                                        # Tamil: the accurate model reads it again


def test_language_choice_tries_tamil_and_english_when_whisper_guesses_another_language(monkeypatch):
    from app.services import voice_stt

    calls = []

    def fake_pass(model, path, language):
        calls.append(language)
        if language is None:
            return "garbled", -1.2, "ml", 0.4                  # guessed Malayalam, not sure
        return ("நல்ல பேச்சு", -0.3, language, 1.0) if language == "ta" else ("poor text", -1.0, language, 1.0)
    monkeypatch.setattr(voice_stt, "_pass", fake_pass)
    monkeypatch.setattr(voice_stt, "_load", lambda name="": object())
    monkeypatch.setattr(voice_stt, "ACCURATE", voice_stt.FAST)       # one model here: only the language logic is tested
    out = voice_stt.transcribe_file("x.webm")
    assert out == {"text": "நல்ல பேச்சு", "language": "ta"} and calls == [None, "ta", "en"]


def test_speak_returns_sound_and_falls_back_cleanly(tmp_path, monkeypatch):
    from app.auth.dependencies import get_current_session, require_same_origin
    from app.services import voice_tts

    asked = []

    async def fake_speak(text, lang):
        asked.append((text, lang))
        return b"ID3-fake-mp3-bytes"
    monkeypatch.setattr(voice_tts, "speak", fake_speak)
    monkeypatch.setattr(voice_tts, "available", lambda: True)
    app = FastAPI()
    app.include_router(automation_routes.router)
    app.state.automation = make(tmp_path)
    app.dependency_overrides[get_current_session] = lambda: SimpleNamespace(user=SimpleNamespace(email="a@x.com", name="A"))
    app.dependency_overrides[require_same_origin] = lambda: None
    c = TestClient(app)
    r = c.post("/api/automation/speak", json={"text": "வணக்கம்", "lang": "ta"})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg" and r.content == b"ID3-fake-mp3-bytes" and asked == [("வணக்கம்", "ta")]

    async def broken(text, lang):
        raise RuntimeError("service down")
    monkeypatch.setattr(voice_tts, "speak", broken)
    assert c.post("/api/automation/speak", json={"text": "hi", "lang": "en"}).status_code == 502          # the page then uses the browser's voice
    monkeypatch.setattr(voice_tts, "available", lambda: False)
    assert c.post("/api/automation/speak", json={"text": "hi", "lang": "en"}).status_code == 503
    assert c.post("/api/automation/speak", json={"text": "", "lang": "en"}).status_code == 422


def test_a_whisper_loop_is_thrown_away_and_a_single_repeat_is_collapsed():
    from app.services import voice_stt

    loop = " ".join(["I'm not going to get a new PBI."] * 12)
    assert voice_stt._clean(loop) == ""                                           # the same invented sentence again and again = silence
    assert voice_stt._clean("Create a login page. Create a login page.") == "Create a login page."   # said twice in a row: kept once
    assert voice_stt._clean("Create a login page with password reset. Use the Lawyer AI project.") == "Create a login page with password reset. Use the Lawyer AI project."
    assert voice_stt._clean("") == ""
    assert "PBI" in voice_stt.HINT and "." == voice_stt.HINT[-1] and voice_stt.HINT.count(".") == 1                   # the hint is a word list, not a sentence to repeat


def test_whisper_is_off_on_render_and_can_be_forced(monkeypatch):
    from app.services import voice_stt

    monkeypatch.setenv("VOICE_GROQ", "0")                        # this test is about the local Whisper only
    monkeypatch.delenv("VOICE_STT", raising=False)
    monkeypatch.delenv("RENDER", raising=False)
    assert voice_stt.enabled() is True                          # a PC
    monkeypatch.setenv("RENDER", "true")
    assert voice_stt.enabled() is False and voice_stt.available() is False                # Render's free server is too small for it
    monkeypatch.setenv("VOICE_STT", "1")
    assert voice_stt.enabled() is True
    monkeypatch.setenv("VOICE_STT", "0")
    monkeypatch.delenv("RENDER")
    assert voice_stt.enabled() is False


def test_a_cancelled_job_stays_cancelled_when_the_worker_reports_its_end(tmp_path):
    st = make(tmp_path)
    j = st.create("auto", "build something", "a@x.com")
    st.claim("w")
    st.cancel(j["id"])
    st.finish(j["id"], False, "Stopped by you")
    assert st.get(j["id"])["state"] == "cancelled"


def test_approval_flow_yes_continues_no_cancels_and_only_the_asker_can_answer(tmp_path):
    from app.auth.dependencies import get_current_session, require_same_origin

    app = FastAPI()
    app.include_router(automation_routes.router)
    st = make(tmp_path)
    app.state.automation = st
    who = {"email": "madhavan@x.com"}
    app.dependency_overrides[get_current_session] = lambda: SimpleNamespace(user=SimpleNamespace(email=who["email"], name="M"))
    app.dependency_overrides[require_same_origin] = lambda: None
    c = TestClient(app)
    j = st.create("auto", "build a calculator", "madhavan@x.com")
    st.claim("w")
    st.event(j["id"], "approval", "In Lawyer AI I will create a new PBI. Nothing changes until you approve.")
    assert st.get(j["id"])["state"] == "needs_approval" and st.list()[0]["approvalText"].startswith("In Lawyer AI I will")
    who["email"] = "other@x.com"
    assert c.post(f"/api/automation/jobs/{j['id']}/approve", json={"yes": True}).status_code == 403        # nobody else can say yes for you
    who["email"] = "madhavan@x.com"
    r = c.post(f"/api/automation/jobs/{j['id']}/approve", json={"yes": True})
    assert r.status_code == 200 and r.json()["state"] == "working" and st.get(j["id"])["approval"] == "yes"
    assert c.post(f"/api/automation/jobs/{j['id']}/approve", json={"yes": True}).status_code == 409           # already answered
    k = st.create("auto", "build another", "madhavan@x.com")
    st.claim("w")
    st.event(k["id"], "approval", "In WeCare4U I will ...")
    assert c.post(f"/api/automation/jobs/{k['id']}/approve", json={"yes": False}).json()["state"] == "cancelled"
    assert st.get(k["id"])["approval"] == "no"


def test_chat_is_marked_as_chat_and_is_never_counted_as_work(tmp_path):
    st = make(tmp_path)
    talk = st.create("auto", "hello, what is your name", "a@x.com", meta={"voice": "1"})
    st.claim("w")
    st.finish(talk["id"], True, "That was not a work request, so nothing was created or changed.")
    work = st.create("auto", "create a login page", "a@x.com", meta={"voice": "1"})
    st.claim("w")
    st.event(work["id"], "commit", "abc Login page")
    st.finish(work["id"], True, "Merged into main.")
    rows = {j["id"]: j for j in st.list()}
    assert rows[talk["id"]]["chat"] is True and rows[work["id"]]["chat"] is False
    s = st.summary()
    assert s["jobs"] == 1 and s["stages"][6] == 1 and s["byState"]["done"] == 1          # the chat sentence is not a "merged" job
    assert s["perPerson"][0]["jobs"] == 1


def test_retry_continues_a_failed_job_and_only_for_its_owner(tmp_path):
    from app.auth.dependencies import get_current_session, require_same_origin

    app = FastAPI()
    app.include_router(automation_routes.router)
    st = make(tmp_path)
    app.state.automation = st
    who = {"email": "madhavan@x.com"}
    app.dependency_overrides[get_current_session] = lambda: SimpleNamespace(user=SimpleNamespace(email=who["email"], name="M"))
    app.dependency_overrides[require_same_origin] = lambda: None
    c = TestClient(app)
    j = st.create("auto", "create a calculator in Lawyer AI", "madhavan@x.com", "Lawyer AI", {"voice": "1"})
    st.claim("w")
    st.event(j["id"], "approval", "In Lawyer AI I will ...")
    st.approve(j["id"], True)
    st.event(j["id"], "step", "Created Product Backlog Item #2123: Calculator", {"pbi": "2123"})
    assert c.post(f"/api/automation/jobs/{j['id']}/retry").status_code == 409                 # it is still working: nothing to retry
    st.finish(j["id"], False, "Claude failed: no answer")
    who["email"] = "other@x.com"
    assert c.post(f"/api/automation/jobs/{j['id']}/retry").status_code == 409                 # not your request
    who["email"] = "madhavan@x.com"
    r = c.post(f"/api/automation/jobs/{j['id']}/retry")
    assert r.status_code == 201
    new = st.get(r.json()["id"])
    assert new["text"] == "create a calculator in Lawyer AI" and new["project"] == "Lawyer AI" and new["state"] == "queued"
    assert new["meta"]["approved"] == "yes" and new["meta"]["pbi_hint"] == "2123" and new["meta"]["retry_of"] == j["id"]


def test_the_worker_gets_the_shared_claude_account_and_a_full_account_switches_the_app(tmp_path):
    app = FastAPI()
    app.include_router(automation_routes.router)
    app.state.automation = make(tmp_path)
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(worker_token="t0k")

    class Usage:
        active = "Madhavan"
        _tokens = {"Madhavan": "tok-madhavan", "Dhamu": "tok-dhamu"}

        def active_token(self):
            return self._tokens.get(self.active, "")

    class Switcher:
        async def switch_away(self, label):
            if label != Usage.active:
                return None
            Usage.active = "Dhamu"
            return "Dhamu"
    app.state.claude_usage, app.state.switcher = Usage(), Switcher()
    c = TestClient(app)
    h = {"X-Worker-Token": "t0k"}
    assert c.get("/api/automation/worker/claude").status_code == 401                      # only the worker may ask for a token
    assert c.get("/api/automation/worker/claude", headers={"X-Worker-Token": "wrong"}).status_code == 401
    assert c.get("/api/automation/worker/claude", headers=h).json() == {"label": "Madhavan", "token": "tok-madhavan"}
    r = c.post("/api/automation/worker/claude/limit?label=Madhavan", headers=h).json()      # Madhavan's account is full
    assert r == {"switched": True, "label": "Dhamu", "token": "tok-dhamu"}
    assert c.post("/api/automation/worker/claude/limit?label=Madhavan", headers=h).json()["switched"] is False    # somebody already moved the app on
    app.state.claude_usage = None                                                           # no shared accounts: the worker uses its PC's own login
    assert c.get("/api/automation/worker/claude", headers=h).json() == {"label": "", "token": ""}


def test_the_git_picture_of_a_job_shows_branches_what_they_were_cut_from_commits_and_pull_requests(tmp_path):
    from app.services.automation_store import git_info

    st = make(tmp_path)
    j = st.create("auto", "create a calculator in Lawyer AI", "a@x.com")
    st.claim("w")
    st.event(j["id"], "step", "Working on branch feature/2123-calculator (from development)", {"branch": "feature/2123-calculator"})
    st.event(j["id"], "commit", "6072d4d Implement calculator calculation engine (took 79s)", {"sha": "6072d4d", "task": "2124"})
    st.event(j["id"], "commit", "be69f35 Add calculator to Lawyer AI navigation (took 54s)", {"sha": "be69f35"})
    st.event(j["id"], "pr", "Pull request !285 into development (435 changed lines). Reviewers: eazhumalai, dhamu",
             {"url": "https://dev.azure.com/dteksoftware/Lawyer%20AI/_git/Lawyer%20AI/pullrequest/285", "branch": "feature/2123-calculator", "lines": "435"})
    st.event(j["id"], "step", "Working on branch feature/2123-calculator-part2 (from feature/2123-calculator)", {"branch": "feature/2123-calculator-part2"})
    st.event(j["id"], "commit", "f1bd6f2 Write unit tests (took 57s)", {"sha": "f1bd6f2"})
    st.event(j["id"], "pr", "Pull request !286 into feature/2123-calculator (253 changed lines).", {"url": "https://dev.azure.com/dteksoftware/Lawyer%20AI/_git/Lawyer%20AI/pullrequest/286", "branch": "feature/2123-calculator-part2"})
    g = git_info(st.get(j["id"]))
    assert g["repo"] == "Lawyer AI" and g["project"] == "Lawyer AI"
    one, two = g["branches"]
    assert one["name"] == "feature/2123-calculator" and one["from"] == "development" and [c["sha"] for c in one["commits"]] == ["6072d4d", "be69f35"]
    assert one["commits"][0]["title"] == "Implement calculator calculation engine"
    assert one["pr"]["id"] == 285 and one["pr"]["target"] == "development" and one["pr"]["lines"] == 435 and one["pr"]["reviewers"] == ["eazhumalai", "dhamu"]
    assert two["name"] == "feature/2123-calculator-part2" and two["from"] == "feature/2123-calculator" and two["pr"]["id"] == 286 and two["pr"]["target"] == "feature/2123-calculator"
    row = st.list()[0]
    assert row["git"]["branches"][1]["from"] == "feature/2123-calculator"                       # the list and the dashboard get it too
    assert st.summary()["now"][0]["branch"] == "feature/2123-calculator-part2" if st.summary()["now"] else True


def test_the_live_state_of_pull_requests_is_stored_and_listed(tmp_path):
    app = FastAPI()
    app.include_router(automation_routes.router)
    st = make(tmp_path)
    app.state.automation = st
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(worker_token="t0k")
    c = TestClient(app)
    j = st.create("auto", "calculator", "a@x.com")
    pr = {"id": 285, "source": "feature/x", "target": "development", "url": "https://x/pr/285", "status": "active", "merge": "succeeded", "created": 1.0, "stage": "dev", "lines": 435,
          "threads": 2, "reviewers": [{"name": "Eazhumalai", "vote": 10, "required": True}, {"name": "Dhamu", "vote": 0, "required": False}]}
    assert c.post(f"/api/automation/worker/jobs/{j['id']}/live", json={"prs": [pr]}).status_code == 401           # only the worker
    r = c.post(f"/api/automation/worker/jobs/{j['id']}/live", headers={"X-Worker-Token": "t0k"}, json={"prs": [pr]})
    assert r.status_code == 200
    live = st.list()[0]["live"]
    assert live["prs"][0]["reviewers"][0] == {"name": "Eazhumalai", "vote": 10, "required": True} and live["prs"][0]["threads"] == 2 and live["at"] > 0


def test_only_an_admin_can_accept_or_decline_and_the_worker_receives_it(tmp_path):
    app = FastAPI()
    app.include_router(automation_routes.router)
    st = make(tmp_path)
    app.state.automation = st
    j = st.create("auto", "calculator", "a@x.com")
    st.set_live(j["id"], [{"id": 285, "status": "active", "reviewers": []}])
    for admin, code in ((False, 403), (True, 200)):
        app.dependency_overrides[get_settings] = lambda a=admin: SimpleNamespace(worker_token="t0k", admin_users=("a@x.com",) if a else ())
        app.dependency_overrides[get_current_session] = lambda: SimpleNamespace(user=SimpleNamespace(email="a@x.com", name="Abi"))
        c = TestClient(app)
        assert c.post(f"/api/automation/jobs/{j['id']}/pr/285/accept").status_code == code
    assert c.post(f"/api/automation/jobs/{j['id']}/pr/999/accept").status_code == 409      # not an open pull request of this job
    assert c.post(f"/api/automation/jobs/{j['id']}/pr/285/merge-it").status_code == 409
    got = c.post(f"/api/automation/worker/jobs/{j['id']}/pr-actions", headers={"X-Worker-Token": "t0k"}).json()["actions"]
    assert [(a["pr"], a["do"]) for a in got] == [(285, "accept")]
    assert c.post(f"/api/automation/worker/jobs/{j['id']}/pr-actions", headers={"X-Worker-Token": "t0k"}).json()["actions"] == []   # taken once


def test_a_request_can_be_deleted_by_its_owner_but_not_while_working(tmp_path):
    app = FastAPI()
    app.include_router(automation_routes.router)
    st = make(tmp_path)
    app.state.automation = st
    me = {"who": "a@x.com"}
    app.dependency_overrides[get_settings] = lambda: SimpleNamespace(worker_token="t0k", admin_users=())
    app.dependency_overrides[get_current_session] = lambda: SimpleNamespace(user=SimpleNamespace(email=me["who"], name="A"))
    c = TestClient(app)
    j = st.create("auto", "calculator", "a@x.com")
    me["who"] = "b@x.com"
    assert c.delete(f"/api/automation/jobs/{j['id']}").status_code == 403                  # somebody else's request
    me["who"] = "a@x.com"
    st.claim("pc", "a@x.com")
    assert c.delete(f"/api/automation/jobs/{j['id']}").status_code == 409                  # being worked on: cancel first
    st.cancel(j["id"])
    assert c.delete(f"/api/automation/jobs/{j['id']}").status_code == 200
    assert st.list() == [] and c.delete(f"/api/automation/jobs/{j['id']}").status_code == 404


def test_a_change_request_while_reviewing_locally_goes_back_to_claude(tmp_path):
    st = make(tmp_path)
    j = st.create("auto", "calc", "a@x.com")
    st.event(j["id"], "approval", "I finished the code.", {"ask": "review"})
    assert st.get(j["id"])["state"] == "needs_approval" and st.list()[0]["approvalKind"] == "review"
    r = st.approve(j["id"], False, "make the button blue")
    assert r["approval"] == "changes" and r["approval_note"] == "make the button blue" and r["state"] == "working"
    st.event(j["id"], "approval", "I finished the code again.", {"ask": "review"})
    assert st.get(j["id"])["approval"] == ""                                                                          # asked again: no stale answer
    assert st.approve(j["id"], False)["state"] == "cancelled"                                                         # a plain no still cancels


def test_talk_passes_the_conversation_and_returns_a_proposal_summary(tmp_path):
    import asyncio

    app = FastAPI()
    app.include_router(automation_routes.router)
    seen = {}

    class FakeClaude:
        async def run_custom(self, prompt, options, timeout=0):
            seen["prompt"] = prompt
            return '{"task": true, "summary": "Create a tip calculator PBI in Lawyer AI", "reply": "Based on our talk, I will create the PBI. Shall I go ahead?", "reply_ta": "சரி"}'

    app.state.claude = FakeClaude()
    app.dependency_overrides[get_current_session] = lambda: SimpleNamespace(user=SimpleNamespace(email="a@x.com", name="A"))
    c = TestClient(app)
    r = c.post("/api/automation/talk", json={"text": "assign it to Madhavan", "history": [{"role": "user", "text": "create a tip calculator in Lawyer AI"}, {"role": "claude", "text": "Which project?"}]})
    assert r.status_code == 200
    body = r.json()
    assert body["task"] is True and body["summary"].startswith("Create a tip calculator") and body["reply"].startswith("Based on our talk")
    assert "create a tip calculator in Lawyer AI" in seen["prompt"] and "Which project?" in seen["prompt"]          # the earlier talk is in the prompt
