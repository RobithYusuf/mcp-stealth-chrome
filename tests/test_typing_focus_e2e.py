"""type_text says where its keys went when the page moves the focus in the middle of a text (real Chrome).

12 of 17 keys went into an iframe, into another field or nowhere, and the reply said "typed", or blamed a page that
"changed the field while typing". Needs MCP_E2E=1.
"""
import json
import os
import re
import urllib.parse

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

PAGE = """<!doctype html><meta charset=utf-8><input id=a><input id=b><input id=secret type=password>
<iframe id=ad srcdoc="<input id=f>"></iframe>
<div id=otp><input maxlength=1><input maxlength=1><input maxlength=1><input maxlength=1></div>
<div id=drawn><input id=again></div>
<script>
let n = 0; window.steal = '';
a.addEventListener('input', () => { if (++n !== 5) return;
  if (steal === 'field') b.focus();
  if (steal === 'secret') secret.focus();
  if (steal === 'none') a.blur();
  if (steal === 'frame') ad.contentDocument.querySelector('input').focus(); });
const boxes = [...document.querySelectorAll('#otp input')];
boxes.forEach((box, i) => box.addEventListener('input', () => boxes[i + 1] ? boxes[i + 1].focus() : box.blur()));
drawn.addEventListener('input', (e) => {
  const next = document.createElement('input'); next.id = 'again'; next.value = e.target.value;
  drawn.replaceChildren(next); next.focus(); next.setSelectionRange(99, 99); });
</script>"""
TEXT = "hello world again"


@pytest.fixture(scope="module")
def mcp():
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url="about:blank", headless=True, persistent=False,
                        extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


@pytest.fixture
def page(mcp):
    assert not mcp.call("navigate", url="data:text/html," + urllib.parse.quote(PAGE)).failed
    return mcp


def _held(page):
    return json.loads(page.evaluate("JSON.stringify([a.value, b.value, ad.contentDocument.querySelector('input').value])"))


@pytest.mark.parametrize("how", [{}, {"typing_profile": {"wpm": 200, "seed": 1}}])
@pytest.mark.parametrize("steal,failed,went", [("field", False, "12 to <input#b>"), ("none", True, "12 to no field"),
                                               ("frame", True, "12 into <iframe#ad>")])
def test_keys_that_went_elsewhere_are_counted(page, steal, failed, went, how):
    page.evaluate(f"steal = '{steal}'")
    reply = page.call("type_text", text=TEXT, selector="#a", **how)
    assert _held(page)[0] == "hello"
    assert reply.failed is failed and "of 17 keys, 5 to <input#a>" in reply.text and went in reply.text, reply.text
    assert "page's doing" not in reply.text and "matches" not in reply.text, reply.text


def test_a_password_that_got_the_rest_is_not_shown(page):
    page.evaluate("steal = 'secret'")
    reply = page.call("type_text", text=TEXT, selector="#a")
    assert "12 to <input#secret>" in reply.text and "reads 12 chars" in reply.text and "world" not in reply.text, reply.text


@pytest.mark.parametrize("steal,index", [("field", 1), ("frame", 2), ("none", None)])
def test_require_focus_stops_the_typing(page, steal, index):
    page.evaluate(f"steal = '{steal}'")
    reply = page.call("type_text", text=TEXT * 3, selector="#a", require_focus="#a", typing_profile={"wpm": 200, "seed": 1})
    assert reply.failed and "the focus left require_focus '#a'" in reply.text, reply.text
    typed = int(re.search(r"typed (\d+) of 51 characters", reply.text).group(1))
    held = _held(page)
    assert held[0] == "hello" and 5 <= typed <= 15, reply.text   # 40 ms a look and 60 ms a key; the rest is a slow machine
    if index is not None:
        assert len(held[index]) == typed - 5, (held, reply.text)


def test_require_focus_refuses_before_the_first_key(page):
    page.evaluate("b.focus()")
    reply = page.call("type_text", text="x", require_focus="#a")
    assert reply.failed and "the focus is on <input#b>, not in require_focus '#a', so nothing was typed" in reply.text
    assert page.call("type_text", text="x", require_focus="#a[").failed
    assert _held(page) == ["", "", ""]


def test_fields_that_hand_the_focus_on_are_no_failure(page):
    reply = page.call("type_text", text="1234", selector="#otp input", require_focus="#otp input")
    assert page.evaluate("boxes.map((box) => box.value).join('')") == "1234"
    assert not reply.failed and "of 4 keys, 1 to <input>, 3 to another <input>" in reply.text, reply.text


def test_a_field_drawn_again_on_each_key_is_the_same_field(page):
    reply = page.call("type_text", text=TEXT, selector="#again", require_focus="#again")
    assert page.evaluate("document.querySelector('#again').value") == TEXT
    assert not reply.failed and "matches" in reply.text and "moved" not in reply.text, reply.text


def test_a_page_that_stops_the_event_first_is_not_called_a_loss(page):
    """Its listener runs before ours, so nothing is counted: the field's own text is the answer."""
    page.evaluate("addEventListener('keydown', (e) => e.stopImmediatePropagation(), true); b.focus(); 0")
    reply = page.call("type_text", text=TEXT, require_focus="#b", humanize=True, mean_delay=0.02)
    assert _held(page)[1] == TEXT and not reply.failed and "matches" in reply.text, reply.text


def test_shift_backspace_and_other_scripts_are_counted_right(page):
    text = "Halo Dunia, café 中 A!"
    page.evaluate("steal = 'none'")
    reply = page.call("type_text", text=text, selector="#b", require_focus="#b",
                      typing_profile={"wpm": 300, "typo_rate": 0.1, "seed": 4})
    assert _held(page)[1] == text and not reply.failed and "matches" in reply.text, reply.text
