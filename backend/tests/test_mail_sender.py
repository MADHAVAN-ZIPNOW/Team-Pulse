"""The e-mail sender shown to people: one mailbox, a proper display name."""
import asyncio

import httpx

from app.services.radar_mail import Mailer


def _send(name):
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["body"] = str(req.url), req.read().decode()
        return httpx.Response(202)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            m = Mailer("t", "c", "s", "info@dteksoftware.com", ["a@x.com"], http, sender_name=name)

            async def tok():
                return "tkn"
            m._token = tok  # no real Microsoft call
            await m.send_message("Subject", "<p>hi</p>", ["a@x.com"])
    asyncio.run(go())
    return seen


def test_mail_is_sent_from_the_one_configured_mailbox_with_a_clean_name():
    seen = _send("Team Pulse")
    assert "/users/info@dteksoftware.com/sendMail" in seen["url"]
    import json
    assert json.loads(seen["body"])["message"]["from"] == {"emailAddress": {"name": "Team Pulse", "address": "info@dteksoftware.com"}}


def test_no_name_means_the_mailbox_name_is_used():
    assert '"from"' not in _send("")["body"]
