"""Clicks on things that are not where the pointer can reach them: scrolled out of a box, redrawn, or hidden by the
person's page mask. Real Chrome, a page served from this process."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")
LOG = "<script>window.log=[];addEventListener('click',e=>log.push(e.target.id||e.target.tagName),true)</script>"
BOX = LOG + """<body style="margin:0"><div id=box style="height:100px;overflow:auto"><div style="height:600px"></div>
<button id=deep>Deep one</button><div style="height:600px"></div></div>
<div style="height:80px;overflow:hidden;position:relative"><button id=cut style="position:absolute;top:300px">Cut off</button></div>
<label style="display:block;overflow:hidden;height:30px">Agree <input id=agree type=checkbox></label></body>"""
SECRET = "Balance of account is 987654321012 rupiah for Jonathan Kowalski-Brandt"
MASKED = LOG + f"""<body><p>{'public words here. ' * 3}</p><div id=secret><p>{SECRET}</p>
<a href="/acct/ACCT-99887766">statement link</a><button id=pay>Kowalski pay</button></div>
<p>tail public</p><button id=open>Open</button></body>"""
ROWS = LOG + """<body><div id=list></div><script>const draw=()=>{list.innerHTML=[1,2,3].map(i=>
`<button id=r${i}>Row ${i}</button>`).join('')};draw();setInterval(draw,150)</script></body>"""
MOVER = """<body style="margin:0"><button id=b style="position:absolute;top:200px;width:90px;height:40px">Go</button>
<script>window.n=0;window.miss=0;b.addEventListener('click',e=>{n++;e.stopPropagation()});
document.addEventListener('click',()=>miss++);const S=+location.search.slice(1),t0=performance.now();
(function f(t){b.style.left=(100+400*(0.5+0.5*Math.sin((t-t0)/1000*S/200)))+'px';requestAnimationFrame(f)})(t0)
</script></body>"""
PAGES = {"/box": BOX, "/masked": MASKED, "/rows": ROWS, "/mover": MOVER}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = ("<!doctype html><meta charset=utf-8>" + PAGES.get(self.path.split("?")[0], "")).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@pytest.fixture(scope="module")
def base():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    settings = tmp_path_factory.mktemp("settings") / "settings.json"
    one = Client(env={"MCP_STEALTH_SETTINGS": str(settings)})
    assert not one.call("browser_launch", _timeout=90, url="about:blank", headless=True, persistent=False,
                        extra_args=SAFE_ARGS).failed
    yield one
    one.call("close_all_instances", _timeout=40)
    one.close()


def _log(client):
    return json.loads(client.evaluate("JSON.stringify(log.splice(0))"))


@pytest.mark.parametrize("tool, args", [
    ("click", {"selector": "#deep"}), ("click_text", {"text": "Deep one"}),
    ("click_role", {"role": "button", "name": "Deep one"})])
def test_a_target_scrolled_out_of_its_box_is_scrolled_to_and_clicked(client, base, tool, args):
    client.call("navigate", url=base + "/box")
    said = client.call(tool, **args)
    assert not said.failed and "clicked" in said.text and _log(client) == ["deep"], said.text


def test_hover_scrolls_inside_the_box_too(client, base):
    client.call("navigate", url=base + "/box")
    assert "scrolled into view" in client.call("hover", selector="#deep").text
    assert client.evaluate("String(deep.matches(':hover'))") == "true"


def test_a_target_its_box_never_shows_is_not_clicked(client, base):
    client.call("navigate", url=base + "/box")
    client.evaluate("document.querySelector('#cut').parentElement.style.overflow='clip'")
    said = client.call("click", selector="#cut")
    assert said.failed and "outside the visible part of <div>" in said.text and _log(client) == [], said.text
    assert "outside the visible part" in client.call("assert_clickable", selector="#cut").text


def test_a_checkbox_in_a_label_that_clips_is_still_clicked(client, base):
    client.call("navigate", url=base + "/box")
    assert not client.call("click", selector="#agree").failed
    assert client.evaluate("String(agree.checked)") == "true"


def test_a_list_that_keeps_redrawing_can_be_clicked(client, base):
    client.call("navigate", url=base + "/rows")
    said = [client.call("click_text", text="Row 2") for _ in range(8)]
    assert not any("zero size" in reply.text for reply in said), [r.text for r in said]
    assert sum(not reply.failed for reply in said) >= 7, [r.text for r in said if r.failed]


@pytest.mark.parametrize("speed", [150, 300, 1500])
def test_a_human_like_click_on_a_moving_button_hits_it_or_says_it_missed(client, base, speed):
    """9 of 10 at 300 px/s missed and said "clicked; page changed": the page animates, so it always changes."""
    client.call("navigate", url=f"{base}/mover?{speed}")
    hits = 0
    for _ in range(6):
        before = json.loads(client.evaluate("JSON.stringify([n, miss])"))
        reply = client.call("click", selector="#b", humanize=True)
        after = json.loads(client.evaluate("JSON.stringify([n, miss])"))
        hit = after[0] > before[0]
        hits += hit
        assert reply.failed is (not hit), (before, after, reply.text)
        assert "was moving" in reply.text if hit else "MISSED" in reply.text, reply.text
    assert speed > 300 or hits >= 4, f"{hits} of 6 hit at {speed} px/s"


def test_a_masked_part_leaks_through_no_cut_text_link_or_click(client, base):
    assert not client.call("page_mask", action="add", site="127.0.0.1", selector="#secret", label="secret").failed
    client.call("navigate", url=base + "/masked")
    needles = ("987654", "654321012", "kowalski", "jonathan", "brandt", "99887766", "balance of")
    replies = [client.call("search_page", text="public", context_chars=n) for n in (10, 25, 40, 60, 120)]
    replies += [client.call("search_page", text="tail", context_chars=n) for n in (20, 50, 90)]
    replies += [client.call("scrape_page", max_chars=n) for n in (100, 110, 120, 130)]
    replies += [client.call("get_html", selector="body"), client.call("get_html", selector="body", outer=True),
                client.call("get_html")]
    for reply in replies:
        assert not [n for n in needles if n in reply.text.lower()], reply.text
    assert "tail public" in replies[-1].text and "[masked: secret]" in replies[-1].text
    masked = client.call("click_text", text="Kowalski")
    absent = client.call("click_text", text="Zebrawood")
    assert masked.failed and masked.text.split("\n")[0].replace("Kowalski", "X") == \
        absent.text.split("\n")[0].replace("Zebrawood", "X"), (masked.text, absent.text)
    assert client.call("click_role", role="button", name="Kowalski").failed
    assert not client.call("click_text", text="Open").failed
