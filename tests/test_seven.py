"""The seven.io channel, against a fake of its API.

Its errors arrive as HTTP 200 with a code in the body, so what matters is that
a refused call is never recorded as one that was placed.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import parse_qs

import pytest

httpx = pytest.importorskip("httpx")

from pydantic import ValidationError  # noqa: E402

from agent.channels import ChannelError, Notification, build  # noqa: E402
from agent.channels import seven  # noqa: E402
from core.config import SevenChannel  # noqa: E402

PLACED = {"success": "100", "messages": [{"success": True, "error": None, "error_text": None}]}


def _sender(**over):
    base = dict(kind="seven", name="call", api_key="k", to="+49170", repeat=1)
    return build(SevenChannel(**{**base, **over}))


def _note(summary="Dentist"):
    now = datetime(2026, 1, 1, 9, 0)
    return Notification(
        title=summary, body="", fields={"summary": summary, "when": "in 5 minutes"},
        channel="call", fire_at=now, start_utc=now, all_day=False,
    )


@pytest.fixture
def api(monkeypatch):
    """Answers every request with ``api.answer`` and remembers what was asked."""

    class Api:
        answer = httpx.Response(200, json=PLACED)
        seen: list = []

        def form(self) -> dict:
            return {k: v[0] for k, v in parse_qs(self.seen[-1].content.decode()).items()}

    fake = Api()
    fake.seen = []

    def handler(request):
        fake.seen.append(request)
        if isinstance(fake.answer, Exception):
            raise fake.answer
        return fake.answer

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(seven.httpx, "request", client.request)
    return fake


def test_a_call_carries_the_key_the_number_and_the_text(api):
    _sender(ring_seconds=5).send(_note())
    request = api.seen[0]
    assert (request.method, str(request.url)) == ("POST", "https://gateway.seven.io/api/voice")
    assert request.headers["X-Api-Key"] == "k"
    assert api.form() == {"to": "+49170", "text": "Dentist. in 5 minutes.", "ringtime": "5"}


def test_from_is_sent_only_when_set(api):
    _sender(**{"from": "+49171"}).send(_note())
    assert api.form()["from"] == "+49171"


def test_the_sentence_is_repeated(api):
    _sender(repeat=2, say="{summary}!").send(_note())
    assert api.form()["text"] == "Dentist! Dentist!"


def test_a_title_cannot_become_markup(api):
    _sender(say="{summary}").send(_note("<audio>"))
    assert "<" not in api.form()["text"]
    _sender(say="{summary}", voice="de-de-female").send(_note("<audio>"))
    assert api.form()["text"] == '<voice name="de-de-female">&lt;audio&gt;</voice>'


@pytest.mark.parametrize(
    "answer, says",
    [
        ("900", "rejected the API key"),
        ({"success": "600", "messages": []}, "code 600"),
        ({"success": "100", "messages": [{"success": False, "error_text": "no route"}]}, "no route"),
    ],
)
def test_an_error_inside_a_200_is_an_error(api, answer, says):
    api.answer = httpx.Response(200, json=answer)
    with pytest.raises(ChannelError, match=says) as caught:
        _sender().send(_note())
    assert caught.value.permanent


@pytest.mark.parametrize("answer", [httpx.Response(503), httpx.ConnectError("down")])
def test_an_outage_is_retried(api, answer):
    api.answer = answer
    with pytest.raises(ChannelError) as caught:
        _sender().send(_note())
    assert not caught.value.permanent


def test_check_reads_the_balance_and_places_no_call(api):
    api.answer = httpx.Response(200, json={"amount": 0.5, "currency": "EUR"})
    assert "0.5 EUR" in _sender().check()
    assert [(r.method, r.url.path) for r in api.seen] == [("GET", "/api/balance")]


def test_a_missing_key_names_the_variable(api, monkeypatch):
    monkeypatch.delenv("SEVEN_API_KEY", raising=False)
    sender = _sender(api_key="", api_key_env="SEVEN_API_KEY")
    with pytest.raises(ChannelError, match="SEVEN_API_KEY is not set"):
        sender.check()
    with pytest.raises(ChannelError) as caught:
        sender.send(_note())
    assert caught.value.permanent and not api.seen


@pytest.mark.parametrize("seconds", [4, 61])
def test_ring_seconds_stays_inside_what_seven_accepts(seconds):
    with pytest.raises(ValidationError):
        SevenChannel(kind="seven", ring_seconds=seconds)
