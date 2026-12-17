"""paste_text(html=...): a trusted paste or drop into a rich editor, over a real MCP client.

Headless Chrome, a throwaway profile, local fixtures. Needs MCP_E2E=1.
"""
import functools
import http.server
import json
import os
import pathlib
import subprocess
import sys
import threading

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
HTML = '<p><strong>bold</strong> and <em>ital</em> <a href="http://x.test/">lnk</a></p>'


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(FIXTURES)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://localhost:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(base):
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=f"{base}/rich_editors.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


@pytest.fixture
def page(mcp, base):
    assert not mcp.call("navigate", url=f"{base}/rich_editors.html").failed
    return mcp


def html_of(page, sel):
    return page.evaluate(f"document.querySelector({json.dumps(sel)}).innerHTML")


def log_of(page):
    return json.loads(page.evaluate("JSON.stringify(log)"))


def pasteboard():
    if sys.platform != "darwin":
        return None
    return subprocess.run(["pbpaste"], capture_output=True).stdout


def test_trusted_paste_keeps_formatting_in_an_editor_that_reads_clipboard_html(page):
    before = pasteboard()
    reply = page.call("paste_text", text="", html=HTML, selector="#pm", method="paste", replace=True)
    assert not reply.failed, reply.text
    assert "isTrusted=true" in reply.text and "text/html" in reply.text, reply.text
    assert "kept a, em, strong" in reply.text, reply.text
    inner = html_of(page, "#pm")
    assert "<strong>bold</strong>" in inner and "<em>ital</em>" in inner and "<a " in inner, inner
    events = [e for e in log_of(page) if e["el"] == "pm" and e["type"] == "paste"]
    assert events and events[0]["trusted"] is True and "text/html" in events[0]["types"], events
    assert pasteboard() == before, "headless paste must not touch the system clipboard"


def test_auto_picks_paste_headless_and_default_text_stays_synthetic_and_labelled(page):
    reply = page.call("paste_text", text="", html=HTML, selector="#pm", replace=True)
    assert not reply.failed and "trusted paste" in reply.text, reply.text
    synth = page.call("paste_text", text="plain words", selector="#plain")
    assert not synth.failed and "isTrusted false" in synth.text, synth.text
    assert page.evaluate("document.querySelector('#pm').innerHTML").count("<strong>") == 1


def test_untrusted_synthetic_paste_is_ignored_by_that_editor_the_trusted_one_is_not(page):
    # The synthetic path dispatches an untrusted ClipboardEvent: the editor ignores it and the call
    # reports the field's text from its own fallback, with the label. The trusted path works.
    page.call("paste_text", text="Z", selector="#pm", method="synthetic")
    assert not any(e["trusted"] for e in log_of(page) if e["type"] == "paste" and e["el"] == "pm")
    reply = page.call("paste_text", text="", html=HTML, selector="#pm", method="paste")
    assert not reply.failed, reply.text
    assert any(e["trusted"] for e in log_of(page) if e["type"] == "paste" and e["el"] == "pm")


def test_a_drop_keeps_formatting_and_uses_no_clipboard(page):
    before = pasteboard()
    reply = page.call("paste_text", text="", html=HTML, selector="#pm", method="drop")
    assert not reply.failed, reply.text
    assert "trusted drop" in reply.text and "no clipboard used" in reply.text, reply.text
    assert "<strong>bold</strong>" in html_of(page, "#pm")
    assert any(e["type"] == "drop" and e["trusted"] for e in log_of(page))
    assert pasteboard() == before


def test_an_editor_that_strips_formatting_is_an_error_naming_the_lost_tags(page):
    reply = page.call("paste_text", text="", html=HTML, selector="#stripper", method="paste", replace=True)
    assert reply.failed, reply.text
    assert "strong" in reply.text and "dropped" in reply.text, reply.text
    assert "bold and ital lnk" in page.evaluate("document.querySelector('#stripper').innerText")


def test_plain_contenteditable_keeps_the_html_a_browser_would(page):
    reply = page.call("paste_text", text="", html=HTML, selector="#plain", method="paste", replace=True)
    assert not reply.failed, reply.text
    inner = html_of(page, "#plain")
    assert "<b>" in inner or "<strong>" in inner, inner


def test_text_paste_into_a_field_is_trusted_and_says_plain_only(page):
    reply = page.call("paste_text", text="hello", html="<b>hello</b>", selector="#field", method="paste")
    assert not reply.failed, reply.text
    assert "plain text only" in reply.text, reply.text
    assert page.evaluate("document.querySelector('#field').value") == "hello"


def test_refusals(page):
    assert page.call("paste_text", text="x", html="<b>x</b>", selector="#pm", method="synthetic").failed
    assert page.call("paste_text", text="x", html="<b>x</b>", selector="#pm", method="nope").failed
    drop_replace = page.call("paste_text", text="", html=HTML, selector="#pm", method="drop", replace=True)
    assert drop_replace.failed and "cannot replace" in drop_replace.text
    assert page.call("paste_text", text="", html="", selector="#pm", method="paste").failed
