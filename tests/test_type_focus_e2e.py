"""Text goes into the field that was named, or nowhere (real Chrome).

type_text and fill called focus() and never looked whether it took: a field that cannot hold the focus left it
where it was, so a password went into another field and type_text called it a match. Needs MCP_E2E=1.
"""
import os
import urllib.parse

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

PAGE = """<!doctype html><body><input id=other>
<fieldset disabled><input id=fieldset></fieldset><input id=hidden style="display:none">
<div inert><input id=inert></div><p id=para>text</p>
<div id=editor contenteditable><p id=line>old</p></div>
<div id=wrap><input id=inner></div>
<input id=c1><input id=c2 onfocus="c1.focus()">
<script>customElements.define('my-field', class extends HTMLElement { constructor() { super();
  this.attachShadow({mode: 'open', delegatesFocus: true}).innerHTML = '<input id=deep>'; } });</script>
<my-field id=custom></my-field></body>"""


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
    mcp.call("evaluate", expression="other.value = 'keepme'; other.focus(); 0")
    return mcp


@pytest.mark.parametrize("target,why", [("#fieldset", "disabled"), ("#hidden", "not rendered"),
                                        ("#inert", "inert"), ("#para", "does not take the focus")])
@pytest.mark.parametrize("tool", ["type_text", "fill", "fill_form"])
def test_a_field_that_cannot_take_the_focus_sends_its_text_nowhere(page, tool, target, why):
    if tool == "fill_form":
        reply = page.call(tool, fields=[{"selector": target, "value": "hunter2"}])
    else:
        reply = page.call(tool, selector=target, **{"value" if tool == "fill" else "text": "hunter2"})
    assert page.evaluate("other.value") == "keepme", reply.text
    assert "matches" not in reply.text and ("Error" in reply.text or "error" in reply.text), reply.text
    if tool == "type_text":
        assert why in reply.text and "Nothing was typed" in reply.text, reply.text


@pytest.mark.parametrize("target", ["#fieldset", "#inert"])
def test_a_trusted_paste_goes_nowhere_else(page, target):
    reply = page.call("paste_text", selector=target, text="hunter2", method="paste")
    assert page.evaluate("other.value") == "keepme", reply.text
    assert reply.failed, reply.text


def test_a_paste_into_a_field_its_fieldset_disables_is_refused(page):
    reply = page.call("paste_text", selector="#fieldset", text="hunter2")
    assert reply.failed and "disabled" in reply.text, reply.text


@pytest.mark.parametrize("target,read", [
    ("#other", "other.value"), ("#editor", "editor.innerText"), ("#line", "editor.innerText"),
    ("#c2", "c1.value"), ("#custom", "custom.shadowRoot.querySelector('input').value"),
])
def test_fields_that_take_or_pass_on_the_focus_still_get_the_text(page, target, read):
    reply = page.call("type_text", selector=target, text="abc")
    assert not reply.failed, reply.text
    assert "abc" in page.evaluate(read), reply.text


def test_a_wrapper_whose_input_has_the_focus(page):
    page.call("evaluate", expression="inner.focus(); 0")
    assert not page.call("type_text", selector="#wrap", text="abc").failed
    assert page.evaluate("inner.value") == "abc"
