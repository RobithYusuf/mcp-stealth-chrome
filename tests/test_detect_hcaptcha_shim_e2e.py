"""detect_anti_bot: hCaptcha's reCAPTCHA-compatible shim (window.grecaptcha, g-recaptcha-response)
is not reported as reCAPTCHA; Google's own script still is. Local data: pages, no network."""
import asyncio
import json
import os
import urllib.parse

import pytest

from mcp_stealth_chrome import server

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

SHIM = ("<textarea name='g-recaptcha-response'></textarea><script>"
        "window.hcaptcha = {render(){}}; window.grecaptcha = {render(){}, execute(){}};</script>")
GOOGLE = ("<script>window.grecaptcha = {render(){}};</script>"
          "<iframe src='https://www.google.com/recaptcha/api2/anchor?k=x' srcdoc='<p>stub</p>'></iframe>")


def _call(name, **kw):
    return asyncio.get_event_loop().run_until_complete(server.mcp._tool_manager._tools[name].fn(**kw))


@pytest.fixture(scope="module", autouse=True)
def browser():
    asyncio.set_event_loop(asyncio.new_event_loop())
    out = _call("browser_launch", url="about:blank", headless=True, persistent=False, auto_verify=False)
    assert not out.startswith("Error"), out
    yield
    _call("browser_close")


def _detect(html):
    _call("navigate", url="data:text/html," + urllib.parse.quote(html))
    text = _call("detect_anti_bot")
    return json.loads(text[text.index("{"):])["detected"]


def test_hcaptcha_shim_is_not_recaptcha():
    found = _detect(SHIM)
    assert not any(d.startswith("reCAPTCHA") for d in found), found
    assert "hCaptcha (with its reCAPTCHA-compatible API shim)" in found, found


def test_google_recaptcha_is_still_recaptcha():
    found = _detect(GOOGLE)
    assert "reCAPTCHA (v2 or v3)" in found, found
