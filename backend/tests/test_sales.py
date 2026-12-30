import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.services import connected_context as cc
from app.services.radar_store import FileStore
from app.services.sales_service import DEFAULT_PRODUCTS, SalesService, clean_leads, render_mail

LEAD = {"name": "u/sam", "platform": "reddit", "url": "https://www.reddit.com/r/Teachers/comments/abc/x/", "product": "happy pages",
        "need": "Games from a storybook", "intent": "high", "quote": "<script>alert(1)</script>"}


class Claude:
    def __init__(self, answer):
        self.answer = answer

    async def run_custom(self, prompt, options, timeout=0, sem=None):
        return json.dumps(self.answer)


class Mail:
    sender = "radar@example.com"
    recipients = ["team@example.com"]

    def __init__(self):
        self.sent = []

    async def send_message(self, subject, body, to, cc=None):
        self.sent.append((subject, body, to))


def search(svc, send_mail=True):
    async def go():
        jid = svc.start_search("happy-pages", ["India"], "", send_mail)
        await asyncio.gather(*svc.tasks)
        return svc.jobs[jid]

    return asyncio.run(go())


def test_a_lead_needs_a_link_to_the_post_and_is_kept_once():
    bad = [{**LEAD, "url": u} for u in ("", "javascript:alert(1)", "https://reddit.com/")]
    got = clean_leads([LEAD, {**LEAD, "url": "https://reddit.com/r/Teachers/comments/abc/x"}, *bad], set(), DEFAULT_PRODUCTS)
    assert len(got) == 1 and got[0]["product"] == "Happy Pages" and got[0]["stage"] == "New"


def test_search_saves_new_leads_and_emails_only_the_team(tmp_path):
    mail = Mail()
    svc = SalesService(Claude({"summary": "one", "leads": [LEAD]}), "", FileStore(tmp_path), mail)
    job = search(svc)
    assert job["status"] == "done" and job["found"] == 1 and "1 people" in job["mail"]
    assert mail.sent[0][2] == ["team@example.com"] and "<script>" not in mail.sent[0][1]
    assert svc.leads()[0]["emailed_at"]
    assert search(svc)["found"] == 0 and len(mail.sent) == 1  # the same post again: nothing new, nothing sent


def test_stage_and_next_step_are_checked_and_saved(tmp_path):
    svc = SalesService(Claude({"leads": [LEAD]}), "", FileStore(tmp_path))
    search(svc, send_mail=False)
    lead_id = svc.leads()[0]["id"]
    svc.update_lead(lead_id, {"stage": "Demo", "next_step": "Send the video", "due": "2027-01-04", "owner": "Madhavan"})
    assert "stage: Demo; owner: Madhavan; next step: Send the video; due: 2027-01-04" in svc.describe()
    for bad in ({"stage": "Sold"}, {"due": "tomorrow"}):
        with pytest.raises(ValueError):
            svc.update_lead(lead_id, bad)


def test_products_can_be_added_and_all_removed(tmp_path):
    svc = SalesService(Claude({}), "", FileStore(tmp_path))
    assert [p["name"] for p in svc.products()] == ["Happy Pages", "Dhisai", "Meeting Agent"]
    svc.save_product("", "TalkWise", "Speaking practice", "")
    with pytest.raises(ValueError):
        svc.save_product("", "talkwise", "again", "")
    for p in svc.products():
        assert svc.delete_product(p["id"])
    assert svc.products() == []


def test_chat_reads_sales_only_for_sales_questions():
    assert cc.wants_sales("Which leads need a follow-up this week?") and cc.wants_sales("show sales leads")
    assert not cc.wants_sales("who is the lead developer") and not cc.wants_sales("which pipeline failed")


def test_mail_with_no_page_link_has_none():
    assert "Open Sales" not in render_mail(clean_leads([LEAD], set(), DEFAULT_PRODUCTS))


def test_it_searches_by_itself_every_30_minutes_and_never_adds_a_removed_lead_again(tmp_path):
    svc = SalesService(Claude({"leads": [LEAD]}), "", FileStore(tmp_path), Mail())
    start = datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc)

    async def step(minutes):
        jid = svc.auto_step(start + timedelta(minutes=minutes))
        await asyncio.gather(*svc.tasks)
        return svc.jobs.get(jid)

    async def go():
        first = await step(0)
        assert first["auto"] and first["title"] == "Happy Pages" and first["found"] == 1
        assert await step(29) is None
        svc.delete_lead(svc.leads()[0]["id"])
        assert (await step(30))["kind"] == "wishes"  # every other search is for product demand
        second = await step(60)
        assert second["title"] == "Dhisai" and second["found"] == 0 and len(svc.mailer.sent) == 1
        svc.set_auto(False, 30, True)
        assert await step(120) is None

    asyncio.run(go())


def test_the_test_mail_goes_to_one_address_and_marks_nothing(tmp_path):
    mail = Mail()
    svc = SalesService(Claude({}), "", FileStore(tmp_path), mail)
    assert asyncio.run(svc.send_test("me@example.com")) == "me@example.com"
    subject, body, to = mail.sent[0]
    assert subject.startswith("TEST") and to == ["me@example.com"] and "not a real person" in body and svc.leads() == []


def test_demand_mail_leaves_by_itself_every_hour_and_never_repeats(tmp_path):
    def wish(n, **more):
        return {"name": f"user{n}", "platform": "reddit", "url": f"https://reddit.com/r/x/comments/{n}/", "wanted": f"Tool number {n}.", **more}

    claude, mail = Claude({"wishes": [wish(1, price="$5 a month"), wish(2), wish(3, name="user1"), wish(4, url="")]}), Mail()
    svc = SalesService(claude, "", FileStore(tmp_path), mail)
    start = datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc)

    async def search_and_mail(minutes):
        svc.start_wish_search()
        await asyncio.gather(*svc.tasks)
        return await svc.mail_step(start + timedelta(minutes=minutes))

    async def go():
        assert await search_and_mail(0) and "2 new" in mail.sent[0][0]
        assert not await svc.mail_step(start + timedelta(hours=3))  # nothing new: nothing is sent
        claude.answer = {"wishes": [wish(2), wish(30)]}
        assert await search_and_mail(200)
        subject, body, to = mail.sent[1]
        assert "1 new" in subject and "Tool number 30." in body and "Tool number 1." not in body and to == ["team@example.com"]
        claude.answer = {"wishes": [wish(31)]}
        assert not await search_and_mail(230)  # new, but the last e-mail was under an hour ago
        svc.set_auto(True, 30, False)
        assert not await svc.mail_step(start + timedelta(hours=9))

    asyncio.run(go())


def test_hacker_news_cannot_crowd_out_the_other_sites():
    hn = [{**LEAD, "url": f"https://news.ycombinator.com/item?id={n}"} for n in range(5)]
    got = clean_leads([*hn, LEAD], set(), DEFAULT_PRODUCTS)
    assert [x["url"] for x in got] == [hn[0]["url"], hn[1]["url"], LEAD["url"]]


def test_contacting_notes_the_date_and_a_reply_brings_a_follow_up(tmp_path):
    mail = Mail()
    claude = Claude({"leads": [LEAD, {**LEAD, "name": "u/kim", "url": "https://www.reddit.com/r/Teachers/comments/def/y/"}]})
    svc = SalesService(claude, "", FileStore(tmp_path), mail)
    search(svc, send_mail=False)
    first, second = (x["id"] for x in svc.leads())
    lead = svc.update_lead(first, {"stage": "Contacted"})
    assert lead["contacted_at"] and lead["next_step"] == "Check for their reply" and lead["due"]
    claude.answer = {"posts": [
        {"id": first, "ours_found": True, "their_reply": "Does it work on Android?", "follow_up": "Yes, there is an Android app."},
        {"id": second, "ours_found": True, "their_reply": ""},  # we answered it by hand: it moves by itself
        {"id": "made-up", "their_reply": "x"},
    ]}

    async def check():
        jid = svc.start_reply_check()
        await asyncio.gather(*svc.tasks)
        return svc.jobs[jid]

    job = asyncio.run(check())
    leads = {x["id"]: x for x in svc.leads()}
    assert job["status"] == "done" and job["found"] == 1 and len(mail.sent) == 1
    assert leads[first]["follow_up"] and leads[first]["next_step"] == "Answer their reply"
    assert leads[second]["stage"] == "Contacted" and not leads[second]["reply"]
    assert asyncio.run(check())["found"] == 0 and len(mail.sent) == 1  # the same reply is told only once


def test_contacting_someone_from_product_demand_makes_them_a_contacted_lead(tmp_path):
    svc = SalesService(Claude({"suggested_reply": "Try a shared calendar first. We can build the rest."}), "", FileStore(tmp_path))
    ms = [{"name": f"m{i}", "platform": "forum", "url": f"https://techcommunity.microsoft.com/t/{i}", "wanted": "a rota app"} for i in range(5)]
    svc._add_wishes([*ms, {"name": "jo", "platform": "shopify", "url": "https://community.shopify.com/t/x/1", "wanted": "a booking app"}])
    assert len(svc.wishes()) == 3  # two from Microsoft at most, so other sites are not crowded out
    wish = next(x for x in svc.wishes() if x["name"] == "jo")
    assert asyncio.run(svc.write_reply(wish["id"])).startswith("Try a shared")
    lead = svc.contact_wish(wish["id"], "sam")
    assert lead["stage"] == "Contacted" and lead["owner"] == "sam" and lead["suggested_reply"] and svc.leads()[0]["id"] == lead["id"]
    svc.contact_wish(wish["id"], "sam")
    assert len(svc.leads()) == 1 and next(x for x in svc.wishes() if x["name"] == "jo")["contacted_at"]
