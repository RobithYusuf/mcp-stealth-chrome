"""Plain http:// sites, which Chrome 159 stops with a warning page. No network: a name is mapped to a local server.
Needs MCP_E2E=1."""
import asyncio
import http.server
import os
import threading

import pytest

from mcp_stealth_chrome import error_page
from mcp_stealth_chrome import server as srv
from mcp_stealth_chrome.state import BrowserState

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs MCP_E2E=1 (real Chrome)")
SITE = "http://plain.example.com/"


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(b"<title>plain</title><p>an unencrypted page</p>")

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def loop():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield loop
    loop.close()


@pytest.fixture(scope="module")
def rules():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # 443 goes to a closed port, as on a site that has no https.
    yield (f"--host-resolver-rules=MAP plain.example.com:80 127.0.0.1:{server.server_port},"
           "MAP plain.example.com:443 127.0.0.1:1")
    server.shutdown()


def run(loop, name, *args, **kw):
    out = loop.run_until_complete(asyncio.wait_for(srv.mcp._tool_manager.get_tool(name).fn(*args, **kw), 60))
    return out if isinstance(out, str) else "\n".join(getattr(c, "text", "") for c in out.content)


@pytest.fixture
def launch(loop, rules):
    def go(*more):
        out = run(loop, "browser_launch", url="about:blank", headless=True, persistent=False, extra_args=[rules, *more])
        assert not out.startswith("Error"), out
    yield go
    run(loop, "browser_close")


def test_a_site_chrome_stops_is_an_error_that_says_why_and_what_to_do(loop, launch):
    launch()
    out = run(loop, "navigate", SITE)
    if not out.startswith("Error"):
        pytest.skip("this Chrome opens http:// sites without a warning")
    assert "unencrypted http://" in out and error_page.HTTP_SWITCH in out and "http_request" in out, out
    assert f'"failed_url": "{SITE}"' in out, out
    assert "no page is open here: http://plain.example.com/, which did NOT open" in run(loop, "describe_page")

    run(loop, "navigate", f"data:text/html,<a id=a href='{SITE}'>go</a>")
    out = run(loop, "click", selector="#a")
    assert "http://plain.example.com/, which did NOT open" in out and "chrome-error" not in out, out


def test_the_named_switch_opens_it_and_keeps_the_servers_own(loop, launch):
    launch(error_page.HTTP_SWITCH)
    out = run(loop, "navigate", SITE)
    assert out.startswith("Navigated: http://plain.example.com/") and "status 200" in out, out
    last = [a for a in BrowserState.browser.config() if a.startswith("--disable-features=")][-1]
    assert "site-per-process" in last and "HttpsFirstBalancedModeAutoEnable" in last, last


def test_a_dead_address_is_not_called_an_http_warning(loop, launch):
    launch()
    run(loop, "navigate", "data:text/html,<a id=a href='https://plain.example.com/'>go</a>")
    out = run(loop, "click", selector="#a")
    assert "did NOT open: Chrome shows its error page (ERR_CONNECTION_REFUSED)" in out, out
    out = run(loop, "navigate", "http://no-such-name.invalid/")        # http, and dead: no warning is claimed
    assert out.startswith("Error") and "ERR_NAME_NOT_RESOLVED" in out and "unencrypted" not in out, out
    out = run(loop, "navigate", "https://plain.example.com/")
    assert out.startswith("Error") and "ERR_CONNECTION_REFUSED" in out and "unencrypted" not in out, out
