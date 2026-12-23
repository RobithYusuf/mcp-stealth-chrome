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


# jQuery UI's: it holds back what the pointer is over when it opens, and chooses that at the first move, wherever it is.
RESTING = """<style>li{height:30px;list-style:none}ul{margin:0;padding:0;position:absolute;left:20px;top:20px;width:200px}
</style><ul id=m hidden><li>one<li>two<li>three</ul><p id=o style='position:absolute;top:200px'>-</p><script>
let rest = null, held = null, active = null;
addEventListener('mousemove', e => { rest = [e.clientX, e.clientY]; if (held) { active = held; held = null; } });
function open_() { m.hidden = false; held = document.elementFromPoint(...rest).closest('li'); }
m.addEventListener('mouseover', e => { if (!held) active = e.target.closest('li'); });
m.addEventListener('click', () => o.textContent = active.textContent.trim());</script>"""


def test_a_menu_that_ignores_the_first_move_gets_a_second(loop):
    calls = (("click", {"selector": "#m li:nth-child(3)"}), ("click_text", {"text": "three"}),
             ("mouse_click_xy", {"x": 60, "y": 95}))
    for tool, kw in calls:
        page(loop, MENU)
        run(loop, tool, **kw)
        assert js(loop, "o.textContent") == "three", tool
    for tool, kw in calls:                  # the pointer rests on the first item as the list opens under it
        page(loop, RESTING)
        run(loop, "mouse_move", x=60, y=35)
        js(loop, "open_()")
        assert js(loop, "held.textContent") == "one"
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


# ── A press or key the page never gets: a window of the browser itself takes it ──


def ignore_input(loop, on):
    """What a window of the browser does to the page: the input is acknowledged and never arrives."""
    from nodriver.cdp import input_ as cdp_input
    loop.run_until_complete(BrowserState.active_tab().send(cdp_input.set_ignore_input_events(ignore=on)))


def test_input_that_reached_no_page_is_an_error_that_says_so(loop):
    page(loop, "<button id=b>Press me</button><input id=i><p id=out></p><script>b.onclick = () => out.textContent += 'x'</script>")
    calls = [("click", {"selector": "#b"}), ("click", {"selector": "#b", "humanize": True}),
             ("click_text", {"text": "Press me"}), ("mouse_click_xy", {"x": 30, "y": 18}),
             ("fill", {"selector": "#i", "value": "abc"}), ("press_key", {"key": "a"})]
    ignore_input(loop, True)
    try:
        for tool, args in calls:
            out = run(loop, tool, **args)
            assert out.startswith("Error") and "outside the page takes the input" in out, (tool, args, out)
    finally:
        ignore_input(loop, False)
    for tool, args in calls:
        out = run(loop, tool, **args)
        assert "outside the page" not in out and not out.startswith("Error"), (tool, args, out)


def test_input_the_page_heard_and_ignored_is_not_called_lost(loop):
    """No reaction is not 'did not arrive', also where nothing can be known: a frame under the point, a shadow root."""
    page(loop, "<button id=b onmousedown='event.stopImmediatePropagation()'>Dead</button><br>"
               "<iframe id=f srcdoc='<button>Dead too</button>'></iframe><div id=h></div>"
               "<script>h.attachShadow({mode: 'open'}).innerHTML = '<button>Dead three</button>';"
               "for (const t of ['pointerdown','mousedown','click','keydown']) addEventListener(t, (e) => "
               "{ e.stopImmediatePropagation(); e.preventDefault(); }, true)</script>")
    box = json.loads(js(loop, "JSON.stringify([f.getBoundingClientRect().left + 40, f.getBoundingClientRect().top + 22])"))
    for tool, args in [("click", {"selector": "#b"}), ("mouse_click_xy", {"x": box[0], "y": box[1]}),
                       ("press_key", {"key": "x"})]:
        out = run(loop, tool, **args)
        assert "outside the page" not in out and not out.startswith("Error"), (tool, out)
    # Taken by a part of the page the browser draws itself: a player's own buttons, an open colour picker.
    page(loop, "<video id=v controls style='width:200px;height:80px;display:block'></video><input type=color id=c>")
    for tool, args in [("mouse_click_xy", {"x": 60, "y": 60}), ("click", {"selector": "#v"}),
                       ("click", {"selector": "#c"}), ("press_key", {"key": "ArrowDown"})]:
        out = run(loop, tool, **args)
        assert "outside the page" not in out and not out.startswith("Error"), (tool, out)


# ── What a click is judged by ──


def test_a_field_or_an_open_shadow_root_that_changed_is_a_change(loop):
    page(loop, "<input id=q value=1><button id=plus onclick='q.value = +q.value + 1'>+</button><div id=h></div><script>"
               "const r = h.attachShadow({mode: 'open'}); r.innerHTML = '<button id=star>star</button><i></i>';"
               "r.getElementById('star').onclick = () => r.querySelector('i').className = 'lit'</script>")
    out = run(loop, "click", selector="#plus")
    assert "a form field changed" in out and "NO page change" not in out, out
    out = run(loop, "click_text", text="star")
    assert "page changed" in out and "NO page change" not in out, out


def test_a_change_right_after_the_load_is_said_to_be_possibly_the_pages_own(loop):
    late = "<button id=b>Dead</button><p id=p></p><script>onload = () => setTimeout(() => p.textContent = 'late', {ms})</script>"
    before, after = ({"url": "u", "hash": 1, "nodes": 3, "since_load": ms} for ms in (40, 90))
    assert "may be the page's own doing" in srv._click_change(before, {**after, "hash": 2})
    assert "own doing" not in srv._click_change({**before, "since_load": 5000}, {**after, "hash": 2})
    page(loop, late.replace("{ms}", "1"))
    loop.run_until_complete(asyncio.sleep(1.3))
    assert "NO page change" in run(loop, "click", selector="#b")


def test_press_key_names_the_tab_it_opened(loop):
    page(loop, "<a id=a href='about:blank?new' target=_blank>open</a>")
    js(loop, "a.focus()")
    count = len(BrowserState.browser.tabs)
    out = run(loop, "press_key", key="Enter")
    assert "new tab" in out and "NO page change" not in out, out
    run(loop, "tab_close", index=count)
    run(loop, "tab_select", index=count - 1)


# ── Reading: cards, a select's choice, rows that print alike ──


def test_snapshot_names_the_card_the_choice_and_the_new_rows(loop):
    card = "<div class=card><button>Add</button><h3>{}</h3></div>"
    page(loop, "<h2>Shop</h2>" + "".join(card.format(n) for n in ("Pliers", "Hammer", "Saw"))
         + "<select id=s><option>Small<option>Large</select><ul id=l><li><button></button></ul>")
    out = run(loop, "browser_snapshot")
    for name in ("Pliers", "Hammer", "Saw"):
        assert f'in="{name}"' in out, out
    assert 'chosen="Small"' in out, out
    js(loop, "l.innerHTML += '<li><button></button>'.repeat(4)")
    out = run(loop, "browser_snapshot")
    assert "4 changed" in out, out


# ── A list or panel that scrolls by itself ──


def test_scroll_moves_the_list_named_and_not_the_window(loop):
    rows = "".join(f"<div class=r id=r{i} style='height:40px'>{i}</div>" for i in range(50))
    page(loop, f"<div style='height:300px'></div><div id=box style='height:200px;width:200px;overflow:auto'>{rows}</div>"
               "<p id=plain>text</p><div style='height:3000px'></div>")
    for kw in ({"selector": "#box"}, {"selector": "#r2"}, {"selector": "#box", "humanize": False}):
        js(loop, "box.scrollTop = 0")
        out = run(loop, "scroll", direction="down", amount=300, **kw)
        assert "scrollTop 0→300" in out and "still below" in out, (kw, out)
        assert js(loop, "scrollY") == "0"
    assert "at its end" in run(loop, "scroll", direction="bottom", selector="#box")
    assert "already at that end" in run(loop, "scroll", direction="down", selector="#box")
    out = run(loop, "scroll", direction="down", selector="#plain")
    assert out.startswith("Error") and "Nothing was scrolled" in out, out
    js(loop, "document.body.insertAdjacentHTML('beforeend', '<div id=veil style=\"position:fixed;inset:0;z-index:9\"></div>')")
    out = run(loop, "scroll", direction="up", selector="#box")
    assert out.startswith("Error") and "veil" in out, out


# ── Numbers on narrow buttons and on rows a library drags ──


def test_marks_number_a_narrow_button_and_a_sortable_row(loop):
    page(loop, "<style>span{display:inline-block;cursor:pointer;height:22px}</style><span id=minus style='width:6.6px'>-</span> "
               "<span style='width:30px'>+</span><ul><li class=ui-sortable-handle style='width:90px'>One</ul>"
               "<span id=speck style='width:3px;height:3px'></span>")
    out = run(loop, "screenshot", marks=True)
    assert "3 numbered" in out, out


# ── Both spellings of a time limit, a script's click ──


def call(loop, name, **args):
    """Through the boundary a client uses, where argument names are checked."""
    out = loop.run_until_complete(asyncio.wait_for(srv.mcp.call_tool(name, args), 60))
    content = out[0] if isinstance(out, tuple) else getattr(out, "content", out)
    return "\n".join(getattr(c, "text", "") for c in content)


def test_a_script_that_presses_is_told_of_click_once_there_is_no_value(loop):
    page(loop, "<button id=b onclick='n++'>x</button><script>var n = 0</script>")
    out = call(loop, "evaluate", expression="b.click()")
    assert "click(selector=" in out and out.startswith(("null", "undefined")), out
    assert call(loop, "evaluate", expression="b.click(); n") == "2"          # a value stays as it is
    out = call(loop, "workflow_run", steps=[{"tool": "evaluate", "args": {"expression": "b.click()"}, "save_as": "v"}])
    assert "click(selector=" not in out, out


def test_both_spellings_of_a_time_limit_are_taken(loop):
    page(loop, "<p>x</p>")
    out = call(loop, "wait_for_function", expression="false", timeout=1)
    assert "1000" in out or "1.0" in out or "1 s" in out, out
    assert "does not take" not in call(loop, "wait_for", selector="p", timeout_ms=500)
    out = call(loop, "workflow_run", steps=[{"tool": "wait_for", "args": {"selector": "p", "timeout_ms": 500}}])
    assert "does not take" not in out and not out.startswith("Error"), out


# ── Lists that scroll one way or smoothly, boxes drawn by a label, short scrolls ──


@pytest.mark.parametrize("style", ["overflow-x:hidden;overflow-y:auto", "overflow-y:auto;scroll-behavior:smooth",
                                   "overflow-y:auto"])
def test_click_text_reaches_an_item_further_down_a_list(loop, style):
    page(loop, f"<div id=L style='margin-top:300px;height:150px;width:120px;{style}'></div><p id=r>none</p><script>"
               "for (let y = 1900; y < 2027; y++) { const d = document.createElement('div'); d.style.height = '36px';"
               "d.textContent = y; d.onclick = () => r.textContent = 'picked ' + y; L.append(d) }</script>")
    for exact in (True, False):
        out = run(loop, "click_text", text="1997", exact=exact)
        assert js(loop, "r.textContent") == "picked 1997", out
        js(loop, "r.textContent = 'none'; L.scrollTo({top: 0, behavior: 'instant'})")


def rows(loop, **kw):
    """The listed elements only: the reply's URL line holds the whole test page."""
    return [part for part in run(loop, "browser_snapshot", **kw).splitlines() if part.startswith("* ref=")]


BOX = "<style>.b{display:inline-block;width:20px;height:20px;border:1px solid}</style>"


@pytest.mark.parametrize("row, name", [
    ("<div><label><input type=checkbox id=c style='display:none'><span class=b></span></label><span>Ponies</span></div>",
     'beside="Ponies"'),
    ("<label><input type=checkbox id=c style='display:none'><span class=b></span>Ponies</label>", '"Ponies"'),
    ("<div><input type=checkbox id=c style='position:absolute;opacity:0;width:0;height:0'><label for=c class=b></label>"
     "Ponies</div>", 'beside="Ponies"')])
def test_a_box_drawn_by_its_label_is_listed_and_numbered(loop, row, name):
    page(loop, BOX + "<h1>Interests</h1>" + row)
    line = next(part for part in rows(loop) if "type=checkbox" in part)
    assert "[label]" in line and name in line and "checked" not in line, line
    ref = line.split("ref=")[1].split()[0]
    assert "1 numbered" in run(loop, "screenshot", marks=True)
    run(loop, "click", ref=ref)
    assert js(loop, "c.checked") == "true"
    found = rows(loop, role="checkbox")
    assert len(found) == 1 and "type=checkbox" in found[0] and found[0].rstrip().endswith("checked"), found


def test_a_label_of_a_visible_field_is_still_folded_and_a_mask_hides_the_text_beside_a_box(loop):
    page(loop, "<label>Ponies <input type=checkbox></label><label for=n>Name</label><input id=n>")
    assert "[label]" not in str(rows(loop))
    page(loop, BOX + "<div><label><input type=checkbox style='display:none'><span class=b></span></label>"
                     "<span class=secret>Hush</span></div>")
    assert "Hush" in str(rows(loop))
    try:
        run(loop, "page_mask", action="add", selector=".secret")
        assert "Hush" not in str(rows(loop, changes_only=False))
    finally:
        run(loop, "page_mask", action="clear")


def test_a_list_that_stopped_short_says_how_far_of_what_was_asked(loop):
    page(loop, "<div id=L style='height:200px;width:200px;overflow-y:auto'><div style='height:4000px'>x</div></div><script>"
               "L.onscroll = () => { if (L.scrollTop > 300) L.style.pointerEvents = 'none' }</script>")
    out = run(loop, "scroll", selector="#L", amount=3000)
    assert "ONLY" in out and "of the 3000 px asked" in out, out
    assert "ONLY" not in run(loop, "scroll", selector="#L", direction="bottom")


def test_another_scroller_under_the_pointer_is_no_growth(loop):
    page(loop, "<body style='margin:0;height:3000px'><div style='height:900px;overflow-y:hidden'></div>"
               "<div style='height:900px;overflow-y:auto'><div style='height:2000px'>x</div></div>"
               "<div style='height:900px;overflow-y:auto'><div style='height:9000px'>x</div></div>")
    for _ in range(2):
        out = run(loop, "scroll", amount=900, humanize=False)
        assert "scrollY" in out and "grew" not in out, out


# ── Options ──

ITEMS = "".join(f"<option>Item{i}</option>" for i in range(1, 60))
CHOSEN = "[...s.selectedOptions].map(o => o.text) + ''"


@pytest.mark.parametrize("select", ["<select id=s multiple size=6>%s</select>", "<select id=s size=4>%s</select>",
                                    "<select id=s size=4><optgroup label=G>%s</optgroup></select>"])
@pytest.mark.parametrize("exact", [True, False])
def test_click_text_picks_an_option_of_a_list_box(loop, select, exact):
    page(loop, select.replace("%s", ITEMS))
    for item in ("Item2", "Item33"):
        out = run(loop, "click_text", text=item, exact=exact)
        assert out.startswith("click_text") and js(loop, CHOSEN) == item, out


def test_a_list_is_not_pressed_for_an_item_that_is_scrolled_out_of_it(loop):
    page(loop, "<p style='display:none'>Item33</p><ul id=L style='height:150px;overflow-y:auto'></ul><p id=r>none</p>"
               "<script>for (let i = 1; i < 60; i++) { const d = document.createElement('li'); d.textContent = 'Item' + i;"
               "d.onclick = () => r.textContent = 'picked ' + i; L.append(d) }</script>")
    out = run(loop, "click_text", text="Item33")
    assert js(loop, "r.textContent") == "picked 33", out


def test_a_clicked_option_is_reported_as_selected(loop):
    page(loop, f"<select id=s size=4>{ITEMS}</select>")
    out = run(loop, "click", selector="option:nth-child(34)")
    assert "the option is now selected" in out and "another control" not in out and js(loop, CHOSEN) == "Item34", out
    assert "the option was already selected" in run(loop, "click", selector="option:nth-child(34)")


def test_an_option_of_a_closed_dropdown_points_to_select_option(loop):
    page(loop, f"<select id=s>{ITEMS}</select>")
    for out in (run(loop, "click_text", text="Item33"), run(loop, "click", selector="option:nth-child(33)")):
        assert out.startswith("Error") and "select_option" in out and "js_fallback" not in out, out
    assert js(loop, CHOSEN) == "Item1"


# ── What a click or a drag says it changed ──


def test_a_field_a_click_wrote_and_focused_is_named(loop):
    page(loop, "<input id=n value=0><button id=p onclick='n.value = +n.value + 1; n.focus()'>up</button>"
               "<button id=q onclick='n.focus()'>go</button>")
    out = run(loop, "click", selector="#p")
    assert "the value or state of a form field changed" in out and js(loop, "n.value") == "1", out
    js(loop, "document.activeElement.blur()")
    out = run(loop, "click", selector="#q")
    assert "focus moved to <input>" in out and "form field changed" not in out, out


def test_an_item_that_snapped_back_is_no_change_of_the_page(loop):
    page(loop, "<ul id=u style='margin:0;padding:0'>" + "".join(
        f"<li style='height:30px;width:120px;margin:2px'>i{i}</li>" for i in range(4)) + "</ul><script>let d = null, y0;"
        "u.onmousedown = e => { d = e.target; y0 = e.clientY; e.preventDefault() };"
        "onmousemove = e => { if (d) { d.style.position = 'relative'; d.style.top = (e.clientY - y0) + 'px' } };"
        "onmouseup = () => { if (d) { d.style.position = ''; d.style.top = ''; if (window.keep) u.append(d); d = null } }</script>")
    out = run(loop, "drag_and_drop", start_x=60, start_y=15, end_x=60, end_y=80)
    assert "nodes" not in out and ("only element attributes" in out or "NO page change" in out), out
    js(loop, "window.keep = 1")
    out = run(loop, "drag_and_drop", start_x=60, start_y=15, end_x=60, end_y=80)
    assert "page changed (nodes" in out, out


def test_a_container_with_listener_only_controls_says_where_to_find_them(loop):
    page(loop, "<div id=a>Food <span id=p>+</span></div><div id=b><button>x</button></div><script>"
               "p.addEventListener('click', () => 1)</script>")
    assert "marks=True" in run(loop, "browser_snapshot", container_selector="#a")
    assert "marks=True" not in run(loop, "browser_snapshot", container_selector="#b")
    assert "marks=True" not in run(loop, "browser_snapshot", container_selector="#none")
