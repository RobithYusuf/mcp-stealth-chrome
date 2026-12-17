"""Pictures from workflow_run and batch_actions steps reach the caller, a data: URL cut at a raw '#' is
warned about, and the evaluate redeclaration error says how to avoid it. Real Chrome over a real MCP
client (the output schema and the image blocks only show over the protocol), headless, an ephemeral
profile, loopback pages only.

Needs MCP_E2E=1 (the unit tests at the top do not).
"""
import http.server
import json
import os
import re
import threading

import pytest

from _protocol import SAFE_ARGS, Client

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")


# ── the collector, no browser ──────────────────────────────────────────────

def _inline(path, size):
    from mcp_stealth_chrome.image_output import ImageResult
    return ImageResult(f"{path}\nimage", path=path, delivery="inline_image", inline_b64="A" * size,
                       mime="image/png")


def test_the_collector_keeps_four_pictures_and_names_the_rest():
    from mcp_stealth_chrome.image_output import MAX_REPLY_IMAGES, ReplyImages
    pics = ReplyImages()
    for i in range(MAX_REPLY_IMAGES + 2):
        pics.offer(_inline(f"/x/{i}.png", 100))
    assert len(pics.kept) == MAX_REPLY_IMAGES
    assert [p for p, _ in pics.left_out] == ["/x/4.png", "/x/5.png"]
    info = pics.summary()
    assert info["attached"][0] == "/x/0.png" and len(info["not_attached"]) == 2 and "saved at the paths" in info["note"]
    assert "2 not attached" in pics.line()


def test_the_collector_stops_at_the_byte_budget():
    from mcp_stealth_chrome.image_output import ReplyImages
    pics = ReplyImages()
    pics.offer(_inline("/x/big.png", 1_390_000))  # one picture may be up to 1.4 MB of base64
    pics.offer(_inline("/x/two.png", 700_000))    # 2.09 MB in all: over the 2 MB budget
    assert [i.path for i in pics.kept] == ["/x/big.png"]
    assert pics.left_out[0][0] == "/x/two.png" and "base64 characters" in pics.left_out[0][1]


def test_the_collector_ignores_everything_that_is_not_an_inline_picture():
    from mcp_stealth_chrome.image_output import ImageResult, ReplyImages
    pics = ReplyImages()
    pics.offer("Error: nothing")
    pics.offer(ImageResult("t", path="/x/a.png", delivery="artifact", resource_uri="u"))
    pics.offer(_inline("/x/n.png", 0))  # no bytes: nothing to attach
    assert not pics.kept and not pics.left_out and pics.summary() == {} and pics.line() == ""
    assert pics.wrap("plain") == "plain" and type(pics.wrap("plain")) is str


def test_a_filter_notice_keeps_the_pictures():
    from mcp_stealth_chrome.image_output import ImagesResult
    wrapped = ImagesResult("t", [_inline("/x/a.png", 8)])
    assert len(wrapped.to_mcp_content()) == 2 and wrapped.to_mcp_content()[1].type == "image"


def test_data_url_note_counts_what_follows_the_hash():
    from mcp_stealth_chrome.helpers import data_url_fragment_note
    url = "data:text/html,<style>a{color:#000}</style>hello"
    note = data_url_fragment_note(url)
    assert "17 character(s)" in note and "%23" in note and "not part of the page" in note, note
    assert data_url_fragment_note("data:text/html,<p>no hash</p>") == ""
    assert data_url_fragment_note("DATA:text/html,a#b").startswith("WARNING")
    assert data_url_fragment_note("https://x.test/#frag") == ""
    assert data_url_fragment_note(None) == ""


def test_redeclared_hint_only_for_that_error():
    from mcp_stealth_chrome.top_level_await import redeclared_hint
    assert "IIFE" not in redeclared_hint("x") and redeclared_hint("x") == ""
    assert "(async () =>" in redeclared_hint("SyntaxError: Identifier 'L' has already been declared")


# ── over the protocol ──────────────────────────────────────────────────────

PAGE = ("<!doctype html><title>Pics</title><body style='margin:0'>"
        "<div style='width:120px;height:60px;background:#39c'>one</div>"
        "<div style='width:90px;height:40px;background:#c33'>two</div>")


@pytest.fixture(scope="module")
def mcp():
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=f"http://localhost:{srv.server_port}/",
                        headless=True, persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()
    srv.shutdown()


def _shot(output_mode="inline_image", **extra):
    return {"tool": "screenshot", "args": {"output_mode": output_mode, **extra}}


def _images(reply):
    return [c for c in reply._raw_content if c.type == "image"]


@e2e
def test_workflow_two_inline_screenshots_return_two_images_and_the_text(mcp):
    steps = [_shot(region_selector="div:nth-of-type(1)"), _shot(region_selector="div:nth-of-type(2)")]
    reply = mcp.call("workflow_run", steps=steps)
    assert not reply.failed, reply.text
    assert reply.kinds == ["text", "image", "image"], reply.kinds
    assert all(i.data and i.mimeType.startswith("image/") for i in _images(reply))
    doc = json.loads(reply._raw_content[0].text)
    assert len(doc["inline_images"]["attached"]) == 2 and "not_attached" not in doc["inline_images"], doc
    # The output schema every tool advertises: the structured content carries the text as "result".
    assert reply.structured and json.loads(reply.structured["result"]) == doc


@e2e
def test_workflow_over_the_cap_names_the_rest_by_path(mcp):
    reply = mcp.call("workflow_run", steps=[_shot() for _ in range(6)], _timeout=90)
    assert not reply.failed, reply.text
    assert reply.kinds.count("image") == 4, reply.kinds
    doc = json.loads(reply._raw_content[0].text)
    left = doc["inline_images"]["not_attached"]
    assert len(doc["inline_images"]["attached"]) == 4 and len(left) == 2, doc
    assert all(os.path.isfile(item["path"]) for item in left), left
    assert "saved at the paths" in doc["inline_images"]["note"]


@e2e
def test_workflow_steps_that_did_not_ask_for_inline_stay_as_they_were(mcp):
    reply = mcp.call("workflow_run", steps=[_shot("path"), _shot("artifact")])
    assert not reply.failed, reply.text
    assert reply.kinds == ["text"], reply.kinds
    assert "inline_images" not in json.loads(reply.text)


@e2e
def test_a_failed_workflow_still_brings_the_pictures_it_took(mcp):
    reply = mcp.call("workflow_run", steps=[_shot(), {"tool": "click", "args": {"selector": "#nope"}}])
    assert reply.failed and reply.kinds == ["text", "image"], (reply.kinds, reply.text[:300])


@e2e
def test_batch_actions_inline_screenshots_return_images(mcp):
    acts = [{"type": "screenshot", "output_mode": "inline_image", "region_selector": "div:nth-of-type(1)"},
            {"type": "screenshot", "output_mode": "inline_image", "region_selector": "div:nth-of-type(2)"}]
    reply = mcp.call("batch_actions", actions=acts)
    assert not reply.failed, reply.text
    assert reply.kinds == ["text", "image", "image"], reply.kinds
    assert "inline pictures: 2 attached to this reply" in reply.text, reply.text
    assert reply.structured and "inline pictures" in reply.structured["result"]


@e2e
def test_batch_actions_over_the_cap(mcp):
    acts = [{"type": "screenshot", "output_mode": "inline_image"} for _ in range(5)]
    reply = mcp.call("batch_actions", actions=acts, _timeout=90)
    assert reply.kinds.count("image") == 4, reply.kinds
    assert re.search(r"inline pictures: 4 attached .*; 1 not attached", reply.text, re.S), reply.text


@e2e
def test_batch_actions_without_inline_has_no_picture_line(mcp):
    reply = mcp.call("batch_actions", actions=[{"type": "screenshot", "output_mode": "path"}])
    assert reply.kinds == ["text"] and "inline pictures" not in reply.text


@e2e
def test_a_screenshot_called_alone_is_unchanged(mcp):
    reply = mcp.call("screenshot", output_mode="inline_image")
    assert reply.kinds == ["text", "image"], reply.kinds


# ── data: URLs ─────────────────────────────────────────────────────────────

CUT = "data:text/html,<title>cut</title><style>p{color:#000}</style><p id=late>late</p>"
CLEAN = "data:text/html,<title>clean</title><style>p{color:%23000}</style><p id=late>late</p>"


@e2e
def test_tab_new_and_navigate_warn_for_a_raw_hash_in_a_data_url(mcp):
    after = len(CUT) - CUT.index("#") - 1
    for tool, kw in (("tab_new", {}), ("navigate", {})):
        reply = mcp.call(tool, url=CUT, **kw)
        assert not reply.failed, (tool, reply.text)
        assert f"{after} character(s)" in reply.text and "%23" in reply.text, (tool, reply.text)
        assert mcp.evaluate("document.querySelector('#late') === null").strip() == "true"  # really cut
    both = mcp.call("navigate_and_snapshot", url=CUT)
    assert both.text.count("WARNING: this data: URL") == 1, both.text


@e2e
def test_a_data_url_without_a_raw_hash_does_not_warn(mcp):
    for tool in ("tab_new", "navigate"):
        reply = mcp.call(tool, url=CLEAN)
        assert not reply.failed and "WARNING: this data:" not in reply.text, (tool, reply.text)
    assert mcp.evaluate("document.querySelector('#late') !== null").strip() == "true"


@e2e
def test_an_http_url_with_a_fragment_does_not_warn(mcp):
    reply = mcp.call("navigate", url="about:blank#frag")
    assert not reply.failed and "WARNING: this data:" not in reply.text


# ── evaluate: a name declared twice ────────────────────────────────────────

@e2e
def test_evaluate_redeclared_const_says_how_to_avoid_it(mcp):
    mcp.call("navigate", url=CLEAN)
    assert not mcp.call("evaluate", expression="const L = 1").failed
    reply = mcp.call("evaluate", expression="const L = 2")
    assert reply.failed and "already been declared" in reply.text, reply.text
    assert "(async () =>" in reply.text and "{ ... }" in reply.text, reply.text
    # An error of another kind carries no such line.
    assert "(async () =>" not in mcp.call("evaluate", expression="nope.x").text
    # Wrapped, the same name works.
    assert mcp.evaluate("(() => { const L = 3; return L })()").strip() == "3"


# ── a result filter that adds a notice must not drop the pictures ───────────

def test_a_result_filter_notice_keeps_the_pictures(monkeypatch):
    import asyncio
    import types

    from mcp_stealth_chrome import _app
    from mcp_stealth_chrome.image_output import ImagesResult

    async def run(arguments, context=None, convert_result=False):
        return ImagesResult("done", [_inline("/x/a.png", 8)])

    tool = types.SimpleNamespace(run=run, fn_metadata=types.SimpleNamespace(convert_result=lambda r: r))
    monkeypatch.setattr(_app, "RESULT_FILTERS", [lambda _key, text: text + " [notice]"])
    reply = asyncio.run(_app.mcp._call_bound("not_a_tab_tool", {}, None, tool))
    assert [c.type for c in reply.content] == ["text", "image"], reply.content
    assert reply.content[0].text == "done [notice]"
    assert reply.structuredContent == {"result": "done [notice]"}


@e2e
def test_spawn_browser_warns_for_a_raw_hash_in_its_first_url(mcp):
    reply = mcp.call("spawn_browser", instance_id="hashwarn", url=CUT, headless=True, persistent=False,
                     extra_args=SAFE_ARGS, _timeout=90)
    try:
        assert "WARNING: this data: URL holds a raw '#'" in reply.text, reply.text
    finally:
        mcp.call("close_instance", instance_id="hashwarn", _timeout=40)
