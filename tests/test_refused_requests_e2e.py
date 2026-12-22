"""The page's own requests that were refused, named after a navigation and by describe_page (refused.py), on real
Chrome. A local server on two origins: 127.0.0.1 is the page, localhost the third party. Needs MCP_E2E=1."""
import http.server
import json
import os
import threading
import time

import pytest

from test_wait_pixel_fixes_e2e import browser, js, jsonout, loop, run, shots  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

PAGES = {
    # the reported case: the page's own file and a worker's, both refused; and what must not be named
    "/refused": """<!doctype html><body>ok<script>
fetch('/model.bin?token=sesame');
new Worker('/w.js');
fetch('/missing.bin');
fetch('THIRD/third.challenge');
fetch('/plain401.json');
new Image().src = '/plain403.png';
</script></body>""",
    "/w.js": "fetch('/file.wasm'); fetch('/missing.wasm'); fetch('/fine.txt')",
    "/clean": "<!doctype html><body>nothing refused<script>fetch('/fine.txt'); fetch('/missing.bin')</script></body>",
    "/later": "<!doctype html><body>later<script>setTimeout(() => fetch('/late.challenge'), 1000)</script></body>",
    # an image refused with cf-mitigated (only the events know the header), and a 503 script without it
    "/image": """<!doctype html><body><img src='/pic.challenge503'><script src='/plain503.js'></script></body>""",
    "/many": "<!doctype html><body><script>for (let i = 0; i < 5; i++) fetch('/f' + i + '.plain403')</script></body>",
    "/plain": "<!doctype html><body><script>fetch('/api.plain403')</script></body>",
    "/popup": "<!doctype html><body><a id=go href='/plain' target=_blank>open</a></body>",
    # a worker that never answers a read
    "/busy": "<!doctype html><body>busy<script>new Worker('/spin.js')</script></body>",
    "/spin.js": "fetch('/spin.wasm').then(() => { for (;;) {} })",
}


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        status, headers, kind = 200, {}, "text/html"
        body = PAGES.get(path)
        if body is not None:
            body = body.replace("THIRD", f"http://localhost:{self.server.server_port}")
            if path.endswith(".js"):
                kind = "text/javascript"
        elif "missing" in path:
            status, body = 404, "no"
        else:
            body, kind = "x", "text/plain"
            if path in ("/model.bin", "/file.wasm") or path.endswith((".challenge", ".challenge503")):
                status = 503 if path.endswith("503") else 403
                headers["cf-mitigated"] = "challenge"
            elif path == "/favicon.ico":
                status, headers = 403, {"cf-mitigated": "challenge"}
            elif "plain401" in path:
                status = 401
            elif "plain503" in path:
                status, kind = 503, "text/javascript"
            elif "403" in path or path.endswith(".wasm"):
                status = 403
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture()
def go(loop, browser, site):  # noqa: F811
    def open_(path):
        out = run(loop, "navigate", site + path, auto_verify=False)
        assert out.startswith("Navigated"), out
        return out
    return open_


def refusals(loop):
    return jsonout(run(loop, "describe_page")).get("refused_requests", "")


def until(loop, wanted, seconds=6.0):
    end = time.monotonic() + seconds
    while True:
        said = refusals(loop)
        if wanted in said or time.monotonic() > end:
            return said
        run(loop, "evaluate", "new Promise(r => setTimeout(r, 200))")


def test_the_pages_and_the_workers_refusals_are_named_and_nothing_else(loop, go, site):
    go("/refused")
    said = until(loop, "file.wasm")
    assert said.startswith("2 same-origin requests were refused: "), said
    assert f"{site}/model.bin?token=" in said and "sesame" not in said, said
    assert "403 cf-mitigated=challenge" in said, said
    assert f"{site}/file.wasm 403 (in a worker, response headers not read)" in said, said
    for other in ("missing", "third", "plain401", "plain403.png", "favicon", "fine.txt"):
        assert other not in said, said
    errors = jsonout(run(loop, "get_page_errors"))
    assert errors["refused_requests"] == said, errors


def test_the_navigation_result_says_it_and_a_second_navigation_clears_it(loop, go):
    go("/refused")
    until(loop, "file.wasm")
    again = run(loop, "reload")
    assert "/model.bin" in again and "were refused" in again or "was refused" in again, again
    clean = go("/clean")
    assert "refused" not in clean, clean
    assert refusals(loop) == ""
    assert "refused_requests" not in jsonout(run(loop, "get_page_errors"))


def test_a_refusal_after_the_result_is_named_by_describe_page(loop, go):
    result = go("/later")
    assert "refused" not in result, result
    said = until(loop, "late.challenge")
    assert said.startswith("1 same-origin request was refused: ") and said.endswith("cf-mitigated=challenge"), said


def test_cf_mitigated_counts_for_any_type_and_a_503_without_it_does_not(loop, go):
    go("/image")
    said = until(loop, "pic.challenge503")
    assert "pic.challenge503 503 cf-mitigated=challenge" in said, said
    assert "plain503" not in said, said


def test_at_most_three_urls_then_a_count(loop, go):
    go("/many")
    said = until(loop, "5 same-origin")
    assert said.startswith("5 same-origin requests were refused: ") and said.endswith("; and 2 more"), said
    assert said.count(".plain403 403") == 3, said


def test_a_tab_no_navigation_tool_opened_is_read_from_its_resource_timing(loop, go):
    go("/popup")
    run(loop, "click", selector="#go")
    listed = run(loop, "tab_list")
    run(loop, "tab_select", 1)
    try:
        said = until(loop, "api.plain403")
        assert "api.plain403 403" in said, (said, listed)
    finally:
        run(loop, "tab_close", 1)
        run(loop, "tab_select", 0)


def test_a_worker_that_cannot_be_read_is_said_as_not_measured(loop, go):
    go("/busy")
    time.sleep(0.5)
    started = time.monotonic()
    said = refusals(loop)
    assert "1 of the page's 1 worker(s) could not be read, so refusals there were not measured" in said, said
    assert time.monotonic() - started < 8
    assert "not measured" not in go("/clean")


def test_reading_a_worker_is_not_seen_by_the_page(loop, go):
    """No Runtime.enable and no pause: an error logged in the worker is never serialised for a client."""
    PAGES["/quiet"] = "<!doctype html><body><script>window.w = new Worker('/probe.js'); window.seen = [];" \
                      "w.onmessage = e => seen.push(e.data)</script></body>"
    PAGES["/probe.js"] = """let looked = 0; Error.prepareStackTrace = () => { looked++; return ''; };
let last = performance.now(), gap = 0;
setInterval(() => { const now = performance.now(); gap = Math.max(gap, now - last); last = now; debugger;
  console.debug(new Error('p')); postMessage([looked, gap]); }, 4);"""
    go("/quiet")
    for _ in range(10):
        refusals(loop)
    time.sleep(0.4)
    looked, gap = json.loads(run(loop, "evaluate", "JSON.stringify(seen.at(-1))"))
    assert looked == 0 and gap < 1000, (looked, gap)


def test_a_worker_of_a_page_kept_in_the_back_forward_cache_is_not_named_on_the_next(loop, go):
    PAGES["/left"] = "<!doctype html><body>left<script>new Worker('/w.js')</script></body>"
    go("/left")
    assert "file.wasm" in until(loop, "file.wasm")
    go("/clean")
    time.sleep(0.3)
    assert refusals(loop) == ""
    # With no script request on record (a tab not watched), only its start time tells the old worker apart.
    from mcp_stealth_chrome import refused
    from mcp_stealth_chrome.state import BrowserState
    refused._SCRIPTS.pop(str(BrowserState.active_tab().target.target_id), None)
    assert refusals(loop) == ""
    back = run(loop, "go_back")
    assert "/left" in back and refusals(loop) == "", (back, refusals(loop))


def test_a_closed_tabs_record_is_forgotten(loop, go, site):
    from mcp_stealth_chrome import refused
    from mcp_stealth_chrome.state import BrowserState
    out = run(loop, "tab_new", site + "/plain")
    assert not out.startswith("Error"), out
    key = str(BrowserState.active_tab().target.target_id)
    end = time.monotonic() + 5
    while key not in refused._SEEN and time.monotonic() < end:
        run(loop, "evaluate", "new Promise(r => setTimeout(r, 100))")
    assert key in refused._SEEN
    run(loop, "tab_close", len(BrowserState.tabs) - 1)
    assert key not in refused._SEEN
    run(loop, "tab_select", 0)


def test_a_record_of_another_document_is_not_named(loop, go, site):
    """A handler nodriver dropped never saw the new document: the loader still tells the two apart."""
    from mcp_stealth_chrome import refused
    from mcp_stealth_chrome.state import BrowserState
    go("/clean")
    key = str(BrowserState.active_tab().target.target_id)
    refused._SEEN[key] = {f"{site}/old.challenge": ("an-earlier-loader", 403, "challenge", "fetch")}
    assert refusals(loop) == ""
    refused._SEEN.pop(key, None)


def test_a_worker_of_an_earlier_page_is_not_even_asked(loop, go, site, monkeypatch):
    """One frozen with its page never answers (seen on real sites): asked, it cost a second on every later page and
    was reported as a worker of that page."""
    from mcp_stealth_chrome import refused
    from mcp_stealth_chrome.state import BrowserState
    # A tab of its own: a test before this one dropped the record of the workers its pages left in the first tab.
    out = run(loop, "tab_new", site + "/plain")
    assert not out.startswith("Error"), out
    PAGES["/left"] = "<!doctype html><body>left<script>new Worker('/w.js')</script></body>"
    go("/left")
    until(loop, "file.wasm")
    read = refused._read_workers
    asked = []

    async def spy(*args):
        asked.append(args)
        return await read(*args)

    monkeypatch.setattr(refused, "_read_workers", spy)
    go("/clean")
    assert refusals(loop) == "" and not asked, asked
    # An unanswering worker that no script request of this document accounts for is not called this page's.
    go("/busy")
    time.sleep(0.5)
    refused._SCRIPTS.pop(str(BrowserState.active_tab().target.target_id), None)
    assert "not measured" not in refusals(loop)
    run(loop, "tab_close", len(BrowserState.tabs) - 1)
    run(loop, "tab_select", 0)


def test_a_nested_worker_of_an_earlier_page_is_not_named_either(loop, go):
    """A worker another worker started is read too, and not on the page after."""
    PAGES["/nest"] = "<!doctype html><body>nest<script>new Worker('/outer.js')</script></body>"
    PAGES["/outer.js"] = "self.inner = new Worker('/w.js')"
    go("/nest")
    assert "file.wasm" in until(loop, "file.wasm")
    go("/clean")
    time.sleep(0.3)
    assert refusals(loop) == ""


def test_going_back_does_not_name_what_the_page_left_was_refused(loop, go):
    go("/clean")
    go("/left")
    assert "file.wasm" in until(loop, "file.wasm")
    assert "/clean" in run(loop, "go_back")
    time.sleep(0.3)
    assert refusals(loop) == ""
