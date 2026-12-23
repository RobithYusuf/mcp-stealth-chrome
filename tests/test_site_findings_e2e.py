"""Findings from practice sites, on small pages: a held Shift, a menu that ignores the first move, fields that are
no text, buttons that open a file picker. MCP_E2E=1."""
import asyncio
import json
import os

import pytest

from mcp_stealth_chrome import server as srv
from mcp_stealth_chrome.state import BrowserState

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs MCP_E2E=1 (real Chrome)")


@pytest.fixture(scope="module")
def loop():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    run(loop, "browser_launch", url="about:blank", headless=True, persistent=False)
    yield loop
    run(loop, "browser_close")
    loop.close()


def run(loop, name, *args, **kw):
    out = loop.run_until_complete(asyncio.wait_for(srv.mcp._tool_manager.get_tool(name).fn(*args, **kw), 60))
    return out if isinstance(out, str) else "\n".join(getattr(c, "text", "") for c in out.content)


def page(loop, html):
    run(loop, "navigate", "data:text/html,<!doctype html>" + html.replace("%", "%25").replace("#", "%23"))


def js(loop, expression):
    return run(loop, "evaluate", expression=expression)


# ── A null that would be typed as the word None ──


def test_a_null_variable_fails_the_step_and_is_named(loop):
    page(loop, "<textarea id=t>hi</textarea><input id=i value=old>")
    read = {"tool": "get_attribute", "args": {"selector": "#t", "name": "value"}, "save_as": "txt"}
    for value in ("${txt}", "say ${txt}"):
        out = run(loop, "workflow_run", steps=[
            read, {"tool": "fill", "args": {"selector": "#i", "value": value}}])
        assert out.startswith("Error") and "${txt} is null" in out and '"failed": 1' in out, out
        assert js(loop, "i.value") == "old"
    out = run(loop, "batch_actions", actions=[{"type": "fill", "selector": "#i", "value": None}])
    assert "1 failed" in out and "null" in out and js(loop, "i.value") == "old", out
    out = run(loop, "fill_form", fields=[{"selector": "#i", "value": None}])
    assert out.startswith("Error") and js(loop, "i.value") == "old", out


# ── smart_fill ──


def test_smart_fill_ticks_and_never_writes_a_checkbox_value(loop):
    page(loop, "<label><input type=checkbox id=c value=accepted>I accept</label><label><input type=radio name=s id=r "
               "value=air>By air</label>")
    for value, ticked in ((True, "true"), ("true", "true"), (True, "true"), (False, "false"), ("off", "false"),
                          ("accepted", "true")):
        out = json.loads(run(loop, "smart_fill", fields={"I accept": value}).split("\nError")[0])
        assert "false" not in json.dumps(out), (value, out)
        assert js(loop, "c.checked + ',' + c.value") == ticked + ",accepted", value
    assert "pass true or false" in run(loop, "smart_fill", fields={"I accept": "maybe"})
    run(loop, "smart_fill", fields={"By air": True})
    assert js(loop, "r.checked + ',' + r.value") == "true,air"
    assert "cannot be unticked" in run(loop, "smart_fill", fields={"By air": False})


# ── Clicks ──


def test_a_held_modifier_reaches_every_kind_of_click(loop):
    page(loop, "<button id=b style='position:fixed;left:20px;top:20px;width:90px;height:40px'>Go</button>"
               "<script>window.L=[];b.onclick=e=>L.push(e.shiftKey)</script>")
    run(loop, "key_down", "Shift")
    try:
        for tool, kw in (("click", {"selector": "#b"}), ("click", {"selector": "#b", "humanize": True}),
                         ("click_text", {"text": "Go"}), ("mouse_click_xy", {"x": 50, "y": 40})):
            run(loop, tool, **kw)
    finally:
        run(loop, "key_up", "Shift")
    run(loop, "click", selector="#b")
    assert js(loop, "JSON.stringify(L)") == "[true,true,true,true,false]"


MENU = """<style>li{height:30px;list-style:none}ul{margin:0;padding:0;position:absolute;left:20px;top:20px;width:200px}
</style><ul id=m><li>one<li>two<li>three</ul><p id=o style='position:absolute;top:200px'>-</p><script>
let fresh = true, last = null, active = m.children[0];
m.addEventListener('mousemove', e => { const p = e.clientX + ',' + e.clientY; if (p === last) return; last = p;
  if (fresh) { fresh = false; return; } active = e.target.closest('li'); });
m.addEventListener('click', () => o.textContent = active.textContent.trim());</script>"""


def test_a_menu_that_ignores_the_first_move_gets_a_second(loop):
    for tool, kw in (("click", {"selector": "#m li:nth-child(3)"}), ("click_text", {"text": "three"})):
        page(loop, MENU)
        run(loop, tool, **kw)
        assert js(loop, "o.textContent") == "three", tool


def test_click_text_goes_by_what_is_read_not_by_a_class(loop):
    page(loop, "<div class=login_logo onclick=\"o.textContent='logo'\">Swag Labs</div><p id=o>-</p>"
               "<input type=submit value=Login onclick=\"o.textContent='button'\">")
    run(loop, "click_text", "Login")
    assert js(loop, "o.textContent") == "button"
    assert run(loop, "click_text", "login_logo").startswith("Error")
    page(loop, "<button title='Close box' onclick=\"o.textContent='closed'\">x</button><p id=o>-</p>")
    run(loop, "click_text", "Close box")     # an icon button's title is still found
    assert js(loop, "o.textContent") == "closed"


def test_a_no_break_space_is_a_space(loop):
    page(loop, "<button onclick=\"o.textContent='yes'\">My&nbsp;Button</button><p id=o>-</p>")
    for exact in (True, False):
        js(loop, "o.textContent = '-'")
        run(loop, "click_text", "My Button", exact=exact)
        assert js(loop, "o.textContent") == "yes", exact


def test_an_item_scrolled_out_of_its_box_is_scrolled_to_not_pressed_through(loop):
    page(loop, "<select><option>other<option>far item</select><div style='height:60px;width:200px;overflow:auto'><ul>"
         + "<li>row</li>" * 8 + "<li onclick=\"o.textContent='item'\">far item</li></ul></div>"
         "<div style='height:300px' onclick=\"o.textContent='below'\">.</div><p id=o>-</p>")
    out = run(loop, "click_text", "far item")
    assert js(loop, "o.textContent") == "item", out


# ── What is reported ──


def test_a_multiple_select_reports_what_is_selected(loop):
    page(loop, "<select id=s multiple><option value=a>A<option value=b>B<option value=c>C</select>")
    run(loop, "select_option", selector="#s", value="a")
    out = run(loop, "select_option", selector="#s", value="c")
    assert not out.startswith("Error") and "['a', 'c']" in out, out
    page(loop, "<select id=s multiple onchange=\"s.options[1].selected=false\"><option>A<option>B</select>")
    assert "changed it back" in run(loop, "select_option", selector="#s", label="B")


def test_the_text_of_a_field_is_what_it_shows(loop):
    page(loop, "<textarea id=t>first</textarea><input id=i value=typed><input id=p type=password value=hunter22>"
               "<select id=s><option>A<option selected>B</select><button id=b>Go</button><input id=c type=checkbox value=x>")
    js(loop, "t.value = 'line one\\nline two'")
    assert [run(loop, "get_text", selector=q) for q in ("#t", "#i", "#s", "#b", "#c")] == [
        "line one\nline two", "typed", "B", "Go", ""]
    hidden = run(loop, "get_text", selector="#p")
    assert "8 characters" in hidden and "hunter22" not in hidden


def test_an_element_left_of_the_page_is_not_visible(loop):
    page(loop, "<p id=off style='position:absolute;left:-9999px'>gone text</p><div id=box style='width:100px;overflow:"
               "auto'><div style='width:9000px'><b id=in>here</b></div></div>")
    for kw in ({"selector": "#off"}, {"text": "gone text"}):
        assert run(loop, "assert_element_visible", timeout=0.5, **kw).startswith("Error"), kw
    assert "outside the page" in run(loop, "assert_element_visible", selector="#off", timeout=0.5)
    js(loop, "box.scrollLeft = 5000")       # scrolling back reaches it
    assert "visible" in run(loop, "assert_element_visible", selector="#in", timeout=0.5)


def test_batch_says_where_it_cuts(loop):
    page(loop, f"<p id=long>{'word ' * 200}</p><p id=short>{'word ' * 60}</p>")
    out = run(loop, "batch_actions", actions=[{"type": "get_text", "selector": "#long"},
                                              {"type": "get_text", "selector": "#short"}])
    first, second = out.splitlines()[1:3]
    assert "more characters]" in first and "[cut" not in second and second.count("word") == 60, out


# ── A button that opens the file picker ──

PICK = """<button id=u>Avatar</button><button id=n>Menu</button><button id=fs>Open</button><p id=o>-</p><script>
u.onclick = () => { const i = document.createElement('input'); i.type = 'file';
  i.onchange = async () => { o.textContent = i.files[0].name + ':' + await i.files[0].text(); i.value = ''; };
  setTimeout(() => i.click(), 300); };
fs.onclick = () => window.showOpenFilePicker && showOpenFilePicker().catch(e => o.textContent = e.name);
</script>"""


def test_a_button_that_opens_a_picker_gets_the_file(loop, tmp_path):
    payload = tmp_path / "face.txt"
    payload.write_text("payload")
    page(loop, PICK)
    out = run(loop, "upload_file", str(payload), selector="#u")
    assert not out.startswith("Error") and "file picker" in out and js(loop, "o.textContent") == "face.txt:payload", out
    out = run(loop, "upload_file", str(payload), selector="#n")
    assert out.startswith("Error") and "no file picker opened" in out and "No file was given" in out, out
    page(loop, "<label id=l>Add<input type=file id=f hidden></label>")
    out = run(loop, "upload_file", str(payload), selector="#l")
    assert not out.startswith("Error") and js(loop, "f.files[0].name") == "face.txt", out


def test_the_picker_is_given_back_to_the_person(loop, tmp_path, monkeypatch):
    """Left intercepted, the person's own click on an upload button would open nothing."""
    payload = tmp_path / "a.txt"
    payload.write_text("x")
    page(loop, PICK)
    tab, sent = BrowserState.active_tab(), []
    from nodriver.cdp import page as cdp_page
    real = cdp_page.set_intercept_file_chooser_dialog
    monkeypatch.setattr(cdp_page, "set_intercept_file_chooser_dialog",
                        lambda enabled, *a, **kw: sent.append(enabled) or real(enabled, *a, **kw))
    for selector in ("#u", "#n"):
        run(loop, "upload_file", str(payload), selector=selector)
    assert not tab.handlers.get(cdp_page.FileChooserOpened)
    assert sent == [True, False, True, False]


def test_the_newer_picker_is_named_as_out_of_reach(loop, tmp_path):
    payload = tmp_path / "a.txt"
    payload.write_text("x")
    page(loop, PICK)
    if js(loop, "typeof showOpenFilePicker") != "function":
        pytest.skip("showOpenFilePicker is not offered on this page (no secure context)")
    out = run(loop, "upload_file", str(payload), selector="#fs")
    assert out.startswith("Error") and "No file was given" in out, out
