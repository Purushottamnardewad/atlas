"""Cloudflare Turnstile: a check that a person, not a script, is behind a request.

The page gets a one-time token from Cloudflare and sends it along. The server
asks Cloudflare whether the token is good. A token works once and for five
minutes, so a script cannot reuse one it caught.
"""

from collections.abc import Callable

import httpx

VERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
# Cloudflare's own limit. anything longer is not a token
MAX_TOKEN = 2048


def verifier(secret: str, client: httpx.Client | None = None) -> Callable[[str, str], bool]:
    """A check of a token and the visitor's address that says whether it passes."""
    http = client or httpx.Client(timeout=10)

    def passes(token: str, ip: str) -> bool:
        if not token or len(token) > MAX_TOKEN:
            return False
        data = {"secret": secret, "response": token}
        if ip:
            data["remoteip"] = ip
        try:
            reply = http.post(VERIFY, data=data)
            return reply.json().get("success") is True
        except (httpx.HTTPError, ValueError):
            # Cloudflare could not be asked. better a visitor tries again than
            # a paid call goes through unchecked
            return False

    return passes
