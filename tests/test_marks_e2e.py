"""screenshot(marks=True): numbers on the clickable elements in view, each number a ref. Needs MCP_E2E=1."""
import asyncio
import base64
import json
import os
import re

import cv2
import pytest

from mcp_stealth_chrome import server as srv

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs MCP_E2E=1 (real Chrome)")

FRAME = "<body style='margin:0'><button id=inner onclick=\"parent.postMessage('inner','*')\">Inside</button>"
PAGE = f"""<!doctype html><meta charset=utf8><style>body{{margin:0;height:3000px;font:16px sans-serif}}
button,a,input,.tile{{position:absolute}}.tile{{width:60px;height:60px;background:#ccc;cursor:pointer}}</style>
<button id=save style="left:40px;top:60px;width:120px;height:40px">Save</button>
<a id=link href="#x" style="left:240px;top:60px">Read more</a>
<input id=mail placeholder="Mail" style="left:40px;top:140px;width:200px;height:30px">
<div class=tile id=t1 style="left:40px;top:220px"></div><div class=tile id=t2 style="left:120px;top:220px"></div>
<button id=under style="left:500px;top:60px;width:100px;height:40px">Under</button>
<div style="position:absolute;left:480px;top:40px;width:160px;height:90px;background:#333"></div>
<iframe id=fr style="position:absolute;left:300px;top:200px;width:200px;height:100px;border:0" srcdoc="{FRAME.replace('"', '&quot;')}"></iframe>
<button id=far style="left:40px;top:1800px;width:120px;height:40px">Far</button>
<p style="position:absolute;left:40px;top:320px">Only text</p>
<script>window.l=[]; addEventListener('click', e => l.push(e.target.id)); addEventListener('message', e => l.push(e.data));
t1.onclick = t2.onclick = () => 1</script>"""


@pytest.fixture(scope="module")
def loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


def run(loop, name, *args, **kw):
    out = loop.run_until_complete(asyncio.wait_for(srv.mcp._tool_manager.get_tool(name).fn(*args, **kw), 60))
    return out if isinstance(out, str) else "\n".join(getattr(c, "text", "") for c in out.content)


@pytest.fixture(scope="module")
def folder(loop, tmp_path_factory):
    from mcp_stealth_chrome.tools import page as page_tools
    folder, before = tmp_path_factory.mktemp("marks"), page_tools.SCREENSHOT_DIR
    page_tools.SCREENSHOT_DIR = folder
    out = run(loop, "browser_launch", headless=True, persistent=False, url="about:blank")
    assert not out.startswith("Error"), out
    yield folder
    run(loop, "browser_close")
    page_tools.SCREENSHOT_DIR = before


@pytest.fixture
def page(loop, folder):
    run(loop, "navigate", "data:text/html;base64," + base64.b64encode(PAGE.encode()).decode())
    return folder


def rows(out):
    return {what: f"e{n}" for n, what in re.findall(r"^ *(\d+): (.*)$", out, re.M)}


def ref_of(out, part):
    found = [ref for what, ref in rows(out).items() if part in what]
    assert len(found) == 1, (part, out)
    return found[0]


def clicks(loop):
    return json.loads(run(loop, "evaluate", "JSON.stringify(l.splice(0))"))


def test_a_number_is_a_ref_that_clicks_its_element(loop, page):
    out = run(loop, "screenshot", filename="m.png", marks=True)
    assert "marks: 6 numbered" in out and "1 covered by something else" in out, out
    assert "Under" not in str(rows(out)) and "Far" not in str(rows(out)) and "Only text" not in out, out
    for part, clicked in (("Save", "save"), ("Mail", "mail"), ("Inside", "inner")):
        said = run(loop, "click", ref=ref_of(out, part))
        assert clicks(loop) == [clicked], (part, said)


def test_the_boxes_are_drawn_where_the_elements_are_at_every_scale(loop, page):
    run(loop, "screenshot", filename="plain.png")
    run(loop, "screenshot", filename="m.png", marks=True)
    plain, img = cv2.imread(str(page / "plain.png")), cv2.imread(str(page / "m.png"))
    changed = (plain != img).any(axis=2)
    assert img.shape == plain.shape and changed[60:100, 40].all() and changed[60, 60:150].all()      # Save's box
    assert not changed[70:90, 60:140].any() and changed[200:222, 300:360].any()                      # its text; Inside
    out = run(loop, "screenshot", filename="r.png", marks=True, region={"x": 20, "y": 40, "width": 200, "height": 80}, scale=2)
    img = cv2.imread(str(page / "r.png"))
    assert img.shape[:2] == (160, 400) and len(rows(out)) == 1, out
    assert len({tuple(c) for c in img[60:100, 40]}) == 1 and tuple(img[80, 40]) != tuple(img[80, 20])


def test_earlier_refs_still_work_and_numbers_stay(loop, page):
    snap = run(loop, "browser_snapshot")
    far = re.search(r"(e\d+)\b[^\n]*Far", snap).group(1)
    save = re.search(r"(e\d+)\b[^\n]*Save", snap).group(1)
    first = run(loop, "screenshot", marks=True)
    assert ref_of(first, "Save") == save, (snap, first)
    assert rows(run(loop, "screenshot", marks=True)) == rows(first)
    run(loop, "click", ref=far)
    assert clicks(loop) == ["far"]
    again = run(loop, "screenshot", marks=True)      # scrolled down: other elements, new numbers for new ones only
    assert ref_of(again, "Far") == far and "Save" not in str(rows(again)), again


def test_marks_after_a_navigation_do_not_name_the_old_page(loop, page):
    first = run(loop, "screenshot", marks=True)
    run(loop, "navigate", "data:text/html,<button onclick='document.title=`new`' style='margin:50px'>New</button>")
    out = run(loop, "screenshot", marks=True)
    ref = ref_of(out, "New")
    assert ref not in rows(first).values()
    run(loop, "click", ref=ref)
    assert run(loop, "evaluate", "document.title") == "new"
    assert run(loop, "click", ref=ref_of(first, "Save")).startswith("Error")


def test_the_baseline_of_changed_is_the_page_without_marks(loop, page):
    run(loop, "screenshot", marks=True)
    out = run(loop, "screenshot", region="changed")
    assert "nothing changed" in out.lower() or "no change" in out.lower(), out


def test_what_marks_cannot_do_is_refused(loop, page):
    for kw in ({"full_page": True}, {"region": "changed"}):
        assert run(loop, "screenshot", marks=True, **kw).startswith("Error: marks numbers what is in view")


def test_a_region_low_on_a_dense_page_is_numbered_too(loop, folder):
    many = "".join(f"<a href='#{i}' style='display:inline-block;width:90px;height:20px'>n{i}</a>" for i in range(300))
    run(loop, "navigate", "data:text/html,<body style='margin:0;width:900px;font-size:10px;line-height:20px'>" + many.replace("#", "%23"))
    out = run(loop, "screenshot", marks=True)
    assert "marks: 60 numbered" in out and "240 past the first 60" in out, out
    out = run(loop, "screenshot", marks=True, region={"x": 0, "y": 400, "width": 900, "height": 60})
    assert "n299" not in out and "past the first" not in out and len(rows(out)) >= 30, out


@pytest.mark.parametrize("tile", ["button", "div"])        # a real button, and a guess from the pointer cursor
@pytest.mark.parametrize("count,size,scroll,not_numbered", [(140, 60, 0, 80), (900, 60, 1500, None), (900, 30, 0, None)])
def test_no_number_sits_on_another_tile_of_a_large_grid(loop, folder, tile, count, size, scroll, not_numbered):
    from mcp_stealth_chrome import marks
    tiles = f"<{tile} class=t></{tile}>" * count
    run(loop, "navigate", "data:text/html,<style>.t{float:left;width:%dpx;height:%dpx;margin:0;cursor:pointer}</style>"
                          "<body style='margin:0;width:840px'>%s" % (size, size, tiles))
    if scroll:
        run(loop, "evaluate", f"window['scr' + 'ollTo'](0, {scroll}); 1")
    spots, put = {}, cv2.putText

    def spy(img, text, at, *rest):
        spots[f"e{text}"] = at
        return put(img, text, at, *rest)
    seen, draw = [], marks.draw
    cv2.putText, marks.draw = spy, lambda img, m, *rest: seen.append(m) or draw(img, m, *rest)
    try:
        out = run(loop, "screenshot", marks=True)
    finally:
        cv2.putText, marks.draw = put, draw
    in_view = json.loads(run(loop, "evaluate", "JSON.stringify([...document.querySelectorAll('.t')].filter(e => {"
                             " const r = e.getBoundingClientRect(); return r.bottom >= 0 && r.top <= innerHeight })"
                             ".map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom] }))"))
    assert "marks: 60 numbered" in out, out
    said = int(re.search(r"(\d+) past the first 60", out).group(1)) + 60
    assert abs(said - len(in_view)) <= 28 and (not_numbered is None or said == 60 + not_numbered), (said, len(in_view))
    wrong = []
    for ref, _el, own in seen[0].rows:      # in its own tile, or beside the grid on nothing
        x, y = spots[ref]
        wrong += [ref for box in in_view if max(abs(a - b) for a, b in zip(box, own)) > 1
                  and box[0] < x < box[2] and box[1] < y < box[3]]
    assert not wrong, wrong


HEARD = """<!doctype html><style>div,section{position:absolute;width:90px;height:40px;background:%23ddd}</style>
<div id=md style="left:0;top:0">md</div><div id=pd style="left:100px;top:0">pd</div><div id=cl style="left:200px;top:0">tap</div>
<div id=drag draggable=true style="left:0;top:60px;width:200px;height:60px">card <button id=menu>menu</button></div>
<section id=list style="left:0;top:140px;width:300px;height:60px"><div id=row style="left:5px;top:5px">row</div></section>
<div id=plain style="left:300px;top:0">plain</div><div id=hover style="left:400px;top:0">hover</div>
<x-box id=host></x-box><div id=low style="left:0;top:3000px">low</div>
<script>let on=(i,t)=>document.getElementById(i).addEventListener(t,()=>{document.title=i});
on('md','mousedown');on('pd','pointerdown');on('cl','click');on('list','click');on('row','click');on('low','click');on('hover','mouseover');
document.addEventListener('click',()=>1);
let r=host.attachShadow({mode:'open'});r.innerHTML="<div id=sh style='position:absolute;left:0;top:220px;width:90px;height:40px'>shadow</div>";
r.getElementById('sh').addEventListener('mousedown',()=>{document.title='sh'});</script>"""


def test_what_only_a_listener_or_draggable_shows_is_numbered(loop, folder):
    run(loop, "navigate", "data:text/html," + HEARD.replace("\n", ""))
    out = run(loop, "screenshot", marks=True)
    for name in ("md", "pd", "tap", "row", "shadow", "card"):
        assert ref_of(out, name), (name, out)
    listed = "\n".join(line for line in out.splitlines() if re.match(r"\d+: ", line))
    assert re.search(r'(?m)^\d+: "menu"', listed) or re.search(r'(?m)^\d+: \[button\] "menu"', listed), out
    assert "plain" not in listed and "hover" not in listed and "low" not in listed, out
    assert "marks: 7 numbered" in out and "draggable" in out, out       # the list around `row` has no number of its own
    assert "not numbered" not in out, out
    for name, title in (("md", "md"), ("shadow", "sh")):
        run(loop, "click", ref=ref_of(out, name))
        assert run(loop, "evaluate", "document.title") == title


def test_a_listener_that_is_gone_takes_its_number_along(loop, folder):
    run(loop, "navigate", "data:text/html,<div id=a style='width:90px;height:40px'>gone</div>"
                          "<script>window.f=()=>1;a.addEventListener('click',f)</script>")
    assert "marks: 1 numbered" in run(loop, "screenshot", marks=True)
    run(loop, "evaluate", "a.removeEventListener('click', f); 1")
    assert "no clickable element" in run(loop, "screenshot", marks=True)


def test_more_listeners_than_can_be_read_are_said(loop, folder, monkeypatch):
    from mcp_stealth_chrome import refs
    monkeypatch.setattr(refs, "MAX_LISTENERS", 2)
    run(loop, "navigate", "data:text/html," + HEARD.replace("\n", ""))
    assert "could not be read whole" in run(loop, "screenshot", marks=True)
