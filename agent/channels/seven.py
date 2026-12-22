"""A phone call over seven.io's voice API.

The same idea as the Twilio channel with less to set up: one authenticated
POST with the text to read out. seven.io calls from a number of its own, so
none has to be bought, and a call nobody answers costs nothing. That makes it
the channel for somebody who only wants the phone to ring.

The trap in this API is that errors arrive as HTTP 200. The verdict is a code
in the body, "100" for success, and a refused key is a bare "900" with no
object around it. Trusting the status line would record every failed call as
sent.
"""

from __future__ import annotations

from xml.sax.saxutils import escape, quoteattr

import httpx

from .base import Channel, ChannelError, Notification

API = "https://gateway.seven.io/api/{resource}"
TIMEOUT = httpx.Timeout(30.0, connect=10.0)

OK = "100"
BAD_KEY = "900"


class SevenSender(Channel):
    def send(self, note: Notification) -> None:
        cfg = self.config
        missing = self._missing()
        if missing:
            raise ChannelError(f"needs {missing}", permanent=True)

        data = {"to": cfg.to, "text": _text(cfg, note), "ringtime": str(cfg.ring_seconds)}
        if cfg.from_:
            data["from"] = cfg.from_

        payload = self._request("POST", "voice", data=data)
        code = str(payload.get("success")) if isinstance(payload, dict) else str(payload)
        if code != OK:
            raise ChannelError(f"seven.io refused the call (code {code})", permanent=True)
        for message in payload.get("messages") or []:
            if not message.get("success"):
                why = message.get("error_text") or message.get("error") or "no reason given"
                raise ChannelError(f"seven.io could not place the call: {why}", permanent=True)

    def check(self) -> str:
        missing = self._missing()
        if missing:
            raise ChannelError(f"missing: {missing}")

        # The balance proves the key without placing a call.
        payload = self._request("GET", "balance")
        if not isinstance(payload, dict) or "amount" not in payload:
            raise ChannelError(f"seven.io: unexpected answer to the balance request: {payload!r}")
        cfg = self.config
        cap = f", at most {cfg.max_per_day}/day" if cfg.max_per_day else ""
        return (
            f"call {cfg.to}, balance {payload['amount']} {payload.get('currency', '')}{cap} "
            f"(key verified; no call placed)"
        )

    def _missing(self) -> str:
        cfg = self.config
        missing = [n for n, v in (("api_key", cfg.key), ("to", cfg.to)) if not v]
        extra = ""
        if "api_key" in missing and cfg.api_key_env:
            extra = f" ({cfg.api_key_env} is not set in the environment)"
        return ", ".join(missing) + extra if missing else ""

    def _request(self, method: str, resource: str, data: dict | None = None):
        try:
            response = httpx.request(
                method,
                API.format(resource=resource),
                data=data,
                headers={"X-Api-Key": self.config.key, "Accept": "application/json"},
                timeout=TIMEOUT,
            )
        except httpx.HTTPError as exc:
            raise ChannelError(f"{type(exc).__name__}: {exc}") from exc

        if response.status_code >= 400:
            raise ChannelError(
                f"seven.io returned {response.status_code}: {response.text[:200]}",
                permanent=response.status_code < 500,
            )
        try:
            payload = response.json()
        except ValueError:
            raise ChannelError(f"seven.io did not answer in JSON: {response.text[:200]}") from None
        if str(payload) == BAD_KEY:
            raise ChannelError(
                "seven.io rejected the API key; check api_key or api_key_env", permanent=True
            )
        return payload


def _text(cfg, note: Notification) -> str:
    """What is read out, as plain text, or as SSML when a voice is named."""
    from core.reminders import render

    said = render(cfg.say, note.fields)
    text = " ".join([said] * max(1, cfg.repeat))
    if cfg.voice:
        return f"<voice name={quoteattr(cfg.voice)}>{escape(text)}</voice>"
    # seven.io takes SSML in this same field, so a title with a tag in it must
    # not be able to become one.
    return text.replace("<", " ").replace(">", " ")
