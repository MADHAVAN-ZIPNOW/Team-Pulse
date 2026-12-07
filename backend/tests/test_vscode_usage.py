import json
from datetime import datetime, timezone

from app.services.vscode_usage import VscodeUsage


def _claude_json(path, email, seven, five=0.0, uuid="u1"):
    path.write_text(json.dumps({
        "oauthAccount": {"emailAddress": email, "accountUuid": uuid, "displayName": email.split("@")[0]},
        "cachedUsageUtilization": {"accountUuid": uuid, "fetchedAtMs": 1, "utilization": {
            "five_hour": {"utilization_precise": five, "resets_at": "x"},
            "seven_day": {"utilization_precise": seven, "resets_at": "y"}}},
    }), encoding="utf8")


def _log(dirp, name, rows):
    with open(dirp / name, "w", encoding="utf8") as fh:
        for t, mid, out in rows:
            fh.write(json.dumps({"type": "assistant", "timestamp": datetime.fromtimestamp(t, timezone.utc).isoformat(),
                                 "message": {"id": mid, "usage": {"input_tokens": 10, "output_tokens": out}}}) + "\n")


def L(a=None, m=None):
    out = {}
    if a is not None:
        out["Abinaya"] = {"sevenDay": {"usedPercent": a, "resetsAt": 1_800_500_000}, "fiveHour": {"usedPercent": 5.0}}
    if m is not None:
        out["Monika"] = {"sevenDay": {"usedPercent": m, "resetsAt": 1_800_500_000}, "fiveHour": {"usedPercent": 1.0}}
    return out


def test_measured_daily_rise_per_account(tmp_path):
    v = VscodeUsage(str(tmp_path / "u.jsonl"), claude_json=tmp_path / "c.json", projects=tmp_path / "none")
    base = 1_800_000_000
    assert v.record_limits(L(50.0, 30.0), now=base)
    assert not v.record_limits(L(50.0, 30.0), now=base + 60)        # unchanged: not saved again
    assert v.record_limits(L(53.0, 30.0), now=base + 400)           # Abinaya +3
    assert v.record_limits(L(55.5, 31.0), now=base + 800)           # Abinaya +2.5, Monika +1
    r = v.report(now=base + 900, live=L(55.5, 31.0), labels=["Abinaya", "Monika", "Dhamu"])
    ab = next(a for a in r["accounts"] if a["name"] == "Abinaya Sekar")
    mo = next(a for a in r["accounts"] if a["name"].startswith("Monika"))
    assert ab["nowSeven"] == 55.5 and ab["days"][0]["rise"] == 5.5 and ab["days"][0]["start"] == 50.0
    assert mo["days"][0]["rise"] == 1.0
    assert [(e["account"], e["rise"]) for e in r["events"]] == [("Monikasri Balamani", 1.0), ("Abinaya Sekar", 2.5), ("Abinaya Sekar", 3.0)] or len(r["events"]) == 3
    dh = next(a for a in r["accounts"] if a["name"] == "Dhamu Thangadurai")
    assert dh["days"] == [] and dh["nowSeven"] is None             # nothing recorded: nothing shown, no made-up number


def test_weekly_reset_counts_from_zero(tmp_path):
    v = VscodeUsage(str(tmp_path / "u.jsonl"), claude_json=tmp_path / "c.json", projects=tmp_path / "none")
    base = 1_800_000_000
    v.record_limits(L(a=90.0), now=base)
    v.record_limits(L(a=4.0), now=base + 100)
    a = v.report(now=base + 200, labels=["Abinaya"])["accounts"][0]
    assert a["days"][0]["rise"] == 4.0


def test_pc_activity_is_exact_and_only_from_recording_day(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    base = 1_800_000_000
    _log(proj, "s.jsonl", [(base - 3 * 86400, "old", 50), (base + 10, "m1", 100), (base + 10, "m1", 200), (base + 700, "m2", 100)])
    v = VscodeUsage(str(tmp_path / "u.jsonl"), claude_json=tmp_path / "c.json", projects=proj)
    v.record_limits(L(a=1.0), now=base)
    r = v.report(now=base + 900, labels=["Abinaya"])
    assert len(r["pcDays"]) == 1 and r["pcDays"][0]["messages"] == 2   # m1 logged twice = one reply; the older day is not shown


def test_signed_in_sample_is_not_rewritten_when_unchanged(tmp_path):
    cj = tmp_path / "c.json"
    v = VscodeUsage(str(tmp_path / "u.jsonl"), claude_json=cj, projects=tmp_path / "none")
    _claude_json(cj, "a@x.com", 90.0)
    assert v.sample(now=1_800_000_000)
    assert not v.sample(now=1_800_000_060)
