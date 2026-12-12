import httpx

from atlas.api.turnstile import VERIFY, verifier


def cloudflare(reply):
    """A client whose requests to Cloudflare get this reply, and a list of what was sent."""
    sent = []

    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return reply(request)

    return httpx.Client(transport=httpx.MockTransport(handle)), sent


def test_a_token_cloudflare_accepts_passes():
    client, sent = cloudflare(lambda r: httpx.Response(200, json={"success": True}))
    assert verifier("s3cret", client)("token", "203.0.113.7") is True
    assert str(sent[0].url) == VERIFY
    form = dict(httpx.QueryParams(sent[0].content.decode()))
    assert form == {"secret": "s3cret", "response": "token", "remoteip": "203.0.113.7"}


def test_a_token_cloudflare_refuses_fails():
    client, _ = cloudflare(
        lambda r: httpx.Response(
            200, json={"success": False, "error-codes": ["invalid-input-response"]}
        )
    )
    assert verifier("s3cret", client)("token", "203.0.113.7") is False


def test_no_token_fails_without_asking():
    client, sent = cloudflare(lambda r: httpx.Response(200, json={"success": True}))
    check = verifier("s3cret", client)
    assert check("", "203.0.113.7") is False
    assert check("x" * 2049, "203.0.113.7") is False
    assert sent == []


def test_cloudflare_out_of_reach_fails():
    def down(request):
        raise httpx.ConnectError("no route", request=request)

    client, _ = cloudflare(down)
    assert verifier("s3cret", client)("token", "203.0.113.7") is False
    bad, _ = cloudflare(lambda r: httpx.Response(502, text="<html>bad gateway</html>"))
    assert verifier("s3cret", bad)("token", "203.0.113.7") is False
