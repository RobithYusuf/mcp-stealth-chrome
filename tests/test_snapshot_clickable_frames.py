"""Clickable elements with no role in the snapshot, and the frames of an ad-filled page.

Found on neal.fun/not-a-robot: the checkbox is a `div` with a click handler and no role or tabindex,
and the tiles of every image grid were missing from `browser_snapshot`, so the agent took a
screenshot and clicked coordinates. And on a page full of ads the first snapshot reported 10 errors
"No frame for given id found [-32602]" from ad frames that had gone, and 31 frames over the limit.

The unit tests run always. The browser tests need MCP_E2E=1: headless, an ephemeral profile, loopback
only. Ad hosts are served from this machine by Chrome's host-resolver-rules, so no request leaves it.
"""
import asyncio
import http.server
import json
import os
import re
import threading
import urllib.parse

import pytest

from mcp_stealth_chrome import refs
from mcp_stealth_chrome.snapshot import build_snapshot_js, format_snapshot, snapshot_options

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")


def _rows(text):
    return [line for line in text.splitlines() if re.match(r"[ *] ref=e\d+ ", line)]


# ── unit: which frames are ads ────────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "https://securepubads.g.doubleclick.net/gampad/ads?x=1",
    "https://tpc.googlesyndication.com/safeframe/1-0-40/html/container.html",
    "https://ads.pubmatic.com/AdServer/js/showad.js",
    "https://static.criteo.net/frame.html", "https://c.amazon-adsystem.com/aax2/apstag.html",
    "https://eus.rubiconproject.com/usync.html", "https://u.openx.net/w/1.0/pd",
    "https://trc.taboola.com/x", "https://widgets.outbrain.com/nanoWidget",
    "https://ib.adnxs.com/getuid", "https://pagead2.googleadservices.com/pagead/conversion",
])
def test_ad_hosts_are_ads(url):
    assert refs.ad_frame_host(url, "https://news.example/") != ""


@pytest.mark.parametrize("url", [
    "https://www.google.com/recaptcha/api2/anchor?k=1",
    "https://www.recaptcha.net/recaptcha/enterprise/anchor",
    "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html",
    "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile/if/ov2/av0/rcv",
    "https://js.stripe.com/v3/elements-inner-card.html",
    "https://hooks.stripe.com/3d_secure_2/authenticate",
    "https://acs.bank.example/3ds/challenge", "https://pay.example/checkout/frame",
    "about:blank", "", "data:text/html,hi", "https://news.example/widget.html",
    "https://unknown-adserver.example/frame",
])
def test_captcha_payment_first_party_and_unknown_frames_are_never_ads(url):
    assert refs.ad_frame_host(url, "https://news.example/") == ""


def test_a_protected_url_stays_a_frame_even_on_an_ad_host():
    for url in ("https://ads.doubleclick.net/3ds/challenge", "https://x.criteo.com/recaptcha.net/a",
                "https://secure.pubmatic.com/payment/frame", "https://x.openx.net/hcaptcha.com/frame"):
        assert refs.ad_frame_host(url, "https://news.example/") == "", url


def test_the_page_own_site_is_never_judged_an_ad():
    assert refs.ad_frame_host("https://www.taboola.com/frame", "https://www.taboola.com/home") == ""
    assert refs.ad_frame_host("https://evil-doubleclick.net/x", "https://news.example/") == ""
    assert refs.ad_frame_host("https://notdoubleclick.net/x", "https://news.example/") == ""


def test_the_gone_frame_messages():
    assert refs.frame_is_gone(RuntimeError("No frame for given id found [-32602]"))
    assert refs.frame_is_gone(LookupError("no CDP target for this frame"))
    assert not refs.frame_is_gone(RuntimeError("Timed out"))
    assert not refs.frame_is_gone(ValueError("snapshot script returned invalid JSON"))


# ── unit: what the report says ────────────────────────────────────────────

def _counts(**frames):
    return {"matched": 1, "measured": 1, "eligible": 1, "returned": 1, "omitted": 0,
            "container": {"requested": False}, "excluded": {},
            "frames": {"walked": [{"label": "main"}], "failed": [], "skipped": 0, "limit": 25, **frames}}


def _report(**frames):
    return format_snapshot([{"ref": "e0", "tag": "a", "text": "x"}], "https://a.test/", "T",
                           counts=_counts(**frames), options={"max_elements": 100})


def test_gone_frames_are_counted_once_and_are_not_a_failure():
    text = _report(gone=10)
    assert "Frames gone: 10 detached" in text, text
    assert "NOT measured" not in text and "-32602" not in text, text


def test_ad_frames_are_one_line_with_hosts_and_counts():
    text = _report(ads={"doubleclick.net": 12, "pubmatic.com": 3})
    line = next(x for x in text.splitlines() if x.startswith("Ad and tracker frames"))
    assert "15 not walked (doubleclick.net 12 · pubmatic.com 3)" in line, line
    assert "never on it" in line


def test_a_report_without_ads_or_gone_frames_says_nothing_about_them():
    text = _report()
    assert "Ad and tracker" not in text and "Frames gone" not in text


def test_clickable_rows_print_where_they_are_and_tiles_are_not_called_identical():
    tiles = [{"ref": f"e{i}", "tag": "div", "role": "clickable?", "at": f"{100 + 50 * i},60"}
             for i in range(3)]
    text = format_snapshot(tiles, "https://a.test/", "T", counts={
        **_counts(), "inferred_click": 3}, options={"max_elements": 100})
    assert "[div] role=clickable? at=100,60" in text and "at=200,60" in text, text
    assert "Identical rows" not in text, text
    assert "Inferred: 3 row(s) marked role=clickable?" in text, text


def test_the_clickable_scan_is_off_in_fast_mode():
    assert snapshot_options(mode="fast")["infer_clickable"] is False
    for mode in ("interactive_compact", "full", "viewport"):
        assert snapshot_options(mode=mode)["infer_clickable"] is True


# ── unit: the walk, with a stand-in tab ───────────────────────────────────

class _Frame:
    def __init__(self, id_, url, parent=None):
        self.id_, self.url, self.parent_id, self.loader_id = id_, url, parent, "L" + id_


class _Node:
    def __init__(self, frame, children=()):
        self.frame, self.child_frames = frame, list(children)


class _Tab:
    def __init__(self, tree):
        self.tree = tree

    async def send(self, _command):
        return self.tree


def test_walk_counts_gone_frames_and_ads_and_still_walks_the_rest(monkeypatch):
    root = _Frame("R", "https://news.example/")
    kids = [_Frame("A", "https://ads.doubleclick.net/x", "R"),
            _Frame("B", "https://news.example/widget", "R"),
            _Frame("C", "https://news.example/vanishes", "R"),
            _Frame("D", "https://js.stripe.com/v3/card", "R"),
            _Frame("E", "https://news.example/inside-ad", "A")]
    tab = _Tab(_Node(root, [_Node(k) for k in kids]))
    walked = []

    async def fake_walk(_root, _conn, frame, owners, options, walk, is_root):
        if str(frame.id_) == "C":
            raise RuntimeError("No frame for given id found [-32602]")
        walked.append(str(frame.id_))
        walk.frames.append({"label": "main" if is_root else f"f{len(walk.frames)}",
                            "url": frame.url, "matched": 1})
        return []

    monkeypatch.setattr(refs, "_walk_frame", fake_walk)
    monkeypatch.setattr(refs, "target_key", lambda _t: "t")
    monkeypatch.setattr(refs.cdp.page, "get_frame_tree", lambda: None)
    walk = asyncio.run(refs.collect_snapshot(tab, {"max_elements": 100, "include_frames": True}))
    assert walked == ["R", "B", "D"], walked
    assert walk.gone == 1 and walk.failed == [], (walk.gone, walk.failed)
    assert walk.ads == {"doubleclick.net": 1, "(inside an ad frame)": 1}, walk.ads


# ── real Chrome ───────────────────────────────────────────────────────────

def _pages(port):
    tiles = "".join(
        f"<div class=grid-item style='cursor:pointer;width:80px;height:80px;display:inline-block;"
        f"background:#ccc;margin:4px' data-i={i} onclick=\"document.title='tile {i}'\"></div>"
        for i in range(16))
    # Same grid, but the wrapper shows the pointer cursor too (it is inherited): still 16 rows.
    wrapped = "<div class=grid-inner style='cursor:pointer;width:400px'>" + tiles + "</div>"
    cards = "".join(
        f"<div class=card style='cursor:pointer;padding:6px;margin:4px;border:1px solid #888' "
        f"onclick=\"document.title='card {i}'\"><span>Card {i}</span><b>bold</b>"
        f"<i onclick='1'>inner onclick</i></div>" for i in range(5))
    many = "".join(f"<div class=row><span>row {i}</span><em>more</em></div>" for i in range(1500))
    pointers = "".join(
        f"<div class=c style='cursor:pointer;height:20px'>item {i}<span>a</span><span>b</span><span>c</span></div>"
        for i in range(600))
    return {
        "/robot.html": (
            "<!doctype html><title>Robot</title><body style='margin:20px;font:14px sans-serif'>"
            "<h1>Verify</h1><div id=cb style='cursor:pointer;width:30px;height:30px;border:2px solid #333'>"
            "</div><span>I'm not a robot</span>"
            "<script>document.getElementById('cb').addEventListener('click',()=>document.title='checked')"
            "</script></body>"),
        "/grid.html": "<!doctype html><title>Grid</title><body style='margin:20px'><h2>Stop signs</h2>"
                      "<div class=grid-inner style='width:400px'>" + tiles + "</div></body>",
        "/gridwrap.html": "<!doctype html><title>GridW</title><body style='margin:20px'>" + wrapped + "</body>",
        "/nested.html": "<!doctype html><title>Nested</title><body style='margin:20px'>" + cards + "</body>",
        "/mixed.html": ("<!doctype html><title>Mixed</title><body style='margin:20px'>"
                        "<button>Real button</button><a href='/x' style='cursor:pointer'>Real link</a>"
                        "<div role=button tabindex=0 style='cursor:pointer'>Role button</div>"
                        "<label style='cursor:pointer'>Plain label<input type=checkbox></label>"
                        "<div style='cursor:pointer;width:100px;height:30px'>Lone pointer</div>"
                        "<div onclick=1 style='width:100px;height:30px'>Lone onclick</div>"
                        "<div style='width:100px;height:30px'>Plain div</div>"
                        "<div style='cursor:pointer'><button>Inside</button> some text</div>"
                        "<button>Wrap <span style='cursor:pointer;display:inline-block;width:40px;height:20px' "
                        "onclick=1>inner of button</span></button>"
                        "<h3 style='cursor:pointer'>Pointer heading <span style='display:inline-block;width:40px;"
                        "height:20px;cursor:pointer'>inner of heading</span></h3>"
                        "<div style='cursor:pointer;width:1200px;height:2000px'>Huge pointer box</div></body>"),
        "/big.html": ("<!doctype html><title>Big</title><body style='margin:0'>"
                      "<button>Top</button>" + many + pointers + "</body>"),
        "/frames.html": (
            "<!doctype html><title>Frames</title><body>"
            "<iframe name=ad1 src='http://ads.doubleclick.net/ad.html' style='width:200px;height:40px'></iframe>"
            "<iframe name=ad2 src='http://tpc.googlesyndication.com/ad.html' style='width:200px;height:40px'></iframe>"
            "<iframe name=ad3 src='http://ads.pubmatic.com/ad.html' style='width:200px;height:40px'></iframe>"
            "<iframe name=cap src='http://www.google.com/recaptcha/api2/anchor' style='width:300px;height:78px'></iframe>"
            "<iframe name=pay src='http://ads.doubleclick.net/3ds/card.html' style='width:300px;height:40px'></iframe>"
            "<iframe name=own src='/own.html' style='width:200px;height:40px'></iframe></body>"),
        "/gone.html": ("<!doctype html><title>Gone</title><button>Top</button>"
                       + "".join(f"<iframe name=g{i} src='/own.html' style='width:150px;height:40px'></iframe>"
                                 for i in range(3))),
        "/ad.html": "<!doctype html><title>ad</title><a href='#'>Buy now</a>",
        "/recaptcha/api2/anchor": "<!doctype html><title>cap</title><div role=checkbox tabindex=0 "
                                  "aria-label='I am not a robot'>box</div>",
        "/3ds/card.html": "<!doctype html><title>pay</title><input aria-label='Card number'>",
        "/own.html": "<!doctype html><title>own</title><button>Own frame button</button>",
    }


class _Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_a):
        pass

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        page = _pages(self.server.server_port).get(path)
        data = (page or "").encode()
        self.send_response(200 if page is not None else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(site):
    from _protocol import Client
    client = Client()
    # Every name a frame uses below is served from this machine; everything else does not resolve.
    rules = (f"--host-resolver-rules=MAP ads.doubleclick.net 127.0.0.1:{site}, "
             f"MAP tpc.googlesyndication.com 127.0.0.1:{site}, MAP ads.pubmatic.com 127.0.0.1:{site}, "
             f"MAP www.google.com 127.0.0.1:{site}, "
             f"MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1")
    reply = client.call("browser_launch", _timeout=90, url=f"http://localhost:{site}/robot.html",
                        headless=True, persistent=False, extra_args=["--use-mock-keychain", rules])
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _snap(mcp, site, page, **kw):
    assert not mcp.call("navigate", url=f"http://localhost:{site}/{page}").failed
    reply = mcp.call("browser_snapshot", diff_from_last=False, max_elements=0, **kw)
    assert not reply.failed, reply.text
    return reply.text


def _ref(row):
    return re.search(r"ref=(e\d+)", row).group(1)


def _title(mcp):
    return mcp.call("evaluate", expression="document.title").text


@e2e
def test_a_div_checkbox_with_no_role_is_listed_and_click_ref_hits_it(mcp, site):
    text = _snap(mcp, site, "robot.html")
    rows = [r for r in _rows(text) if "role=clickable?" in r]
    assert len(rows) == 1 and "[div]" in rows[0] and " at=" in rows[0], text
    assert "Inferred: 1 row(s) marked role=clickable?" in text, text
    assert not mcp.call("click", ref=_ref(rows[0])).failed
    assert "checked" in _title(mcp)


@e2e
@pytest.mark.parametrize("page", ["grid.html", "gridwrap.html"])
def test_a_grid_of_sixteen_tiles_is_sixteen_rows_and_each_ref_hits_its_tile(mcp, site, page):
    text = _snap(mcp, site, page)
    rows = [r for r in _rows(text) if "role=clickable?" in r]
    assert len(rows) == 16, (len(rows), text)
    assert len({re.search(r"at=(\S+)", r).group(1) for r in rows}) == 16, rows
    assert "Identical rows" not in text, text
    for i in (0, 5, 15):
        assert not mcp.call("click", ref=_ref(rows[i])).failed
        assert _title(mcp) == f"tile {i}", (i, _title(mcp))


@e2e
def test_nested_pointer_children_do_not_duplicate_rows(mcp, site):
    text = _snap(mcp, site, "nested.html")
    rows = [r for r in _rows(text) if "role=clickable?" in r]
    assert len(rows) == 5, text
    assert "inner onclick" in rows[0] or "Card 0" in rows[0], rows[0]
    assert all(t not in text for t in ('"bold"', '"a"')), text


@e2e
def test_real_roles_stay_as_they_were_and_containers_are_not_listed(mcp, site):
    text = _snap(mcp, site, "mixed.html")
    clickable = [r for r in _rows(text) if "role=clickable?" in r]
    names = " | ".join(clickable)
    assert "Lone pointer" in names and "Lone onclick" in names, text
    assert not any(k in names for k in ("Real button", "Real link", "Role button", "Plain label",
                                         "Plain div", "Huge pointer box", "Inside",
                                         "inner of button", "inner of heading")), names
    assert len(clickable) == 2, clickable
    assert any("Real button" in r and "role=clickable?" not in r for r in _rows(text)), text


@e2e
def test_role_filter_clickable_keeps_only_the_guessed_rows(mcp, site):
    text = _snap(mcp, site, "mixed.html", role="clickable")
    rows = _rows(text)
    assert len(rows) == 2 and all("role=clickable?" in r for r in rows), text


@e2e
def test_a_page_with_thousands_of_nodes_is_cut_at_sixty_and_counted(mcp, site):
    text = _snap(mcp, site, "big.html")
    rows = [r for r in _rows(text) if "role=clickable?" in r]
    assert len(rows) == 60, len(rows)
    assert "more clickable? row(s) past the first 60" in text, text
    line = next(x for x in text.splitlines() if x.startswith("Counts:"))
    m = {k: int(v) for k, v in re.findall(r"(\w+) (\d+)", line)}
    assert m["returned"] == len(_rows(text)), line
    # The 600 pointer rows hold three pointer spans each: none of those is a row.
    assert not any('"a"' in r for r in rows)


@e2e
def test_cost_on_a_big_page(mcp, site):
    """Prints ms and bytes with and without the scan (read with -s); asserts only a loose ceiling."""
    assert not mcp.call("navigate", url=f"http://localhost:{site}/big.html").failed
    results = {}
    for flag in (False, True):
        js = build_snapshot_js({**snapshot_options(), "infer_clickable": flag}, budget=None)
        probe = ("(()=>{const best=[];let size=0,n=0;for(let k=0;k<5;k++){const t=performance.now();"
                 f"const r={js};best.push(performance.now()-t);size=r.json.length;n=r.els.length}}"
                 "best.sort((a,b)=>a-b);return JSON.stringify({ms:best[2],size,n,nodes:document.getElementsByTagName('*').length})})()")
        value = json.loads(mcp.call("evaluate", expression=probe).text)
        results[flag] = json.loads(value) if isinstance(value, str) else value
    print("\nCOST", json.dumps(results))
    assert results[True]["ms"] < 400, results


@e2e
def test_ad_frames_are_one_line_and_captcha_payment_and_own_frames_are_walked(mcp, site):
    text = _snap(mcp, site, "frames.html")
    line = next((x for x in text.splitlines() if x.startswith("Ad and tracker frames")), "")
    assert "3 not walked" in line, text
    assert all(h in line for h in ("doubleclick.net 1", "googlesyndication.com 1", "pubmatic.com 1")), line
    assert "Buy now" not in text, text
    assert "I am not a robot" in text and "Card number" in text and "Own frame button" in text, text
    assert "NOT measured" not in text and "-32602" not in text, text
    # The 3-D Secure frame sits on an ad-list host (doubleclick.net) and is walked all the same.
    frames_line = next(x for x in text.splitlines() if x.startswith("Frames:"))
    assert "4 measured" in frames_line and "/3ds/card.html" in frames_line, frames_line


@pytest.fixture(scope="module")
def loop():
    lp = asyncio.new_event_loop()
    asyncio.set_event_loop(lp)
    yield lp
    lp.close()


@e2e
def test_frames_removed_during_the_walk_are_gone_not_errors(site, loop, monkeypatch):
    """The page drops its iframes after they were listed and before they are read, as an ad
    refresh does: Chrome then answers "No frame for given id found [-32602]" for each."""
    from mcp_stealth_chrome.server import mcp as server_mcp

    def tool(name):
        return server_mcp._tool_manager._tools[name].fn

    loop.run_until_complete(tool("browser_launch")(headless=True, persistent=False))
    try:
        loop.run_until_complete(tool("navigate")(f"http://localhost:{site}/gone.html"))
        loop.run_until_complete(asyncio.sleep(0.6))
        real = refs._walk_frame
        removed = []

        async def removing(root, conn, frame, owners, options, walk, is_root):
            if not is_root and not removed:
                removed.append(1)
                await root.evaluate("document.querySelectorAll('iframe').forEach(f => f.remove())")
            return await real(root, conn, frame, owners, options, walk, is_root)

        monkeypatch.setattr(refs, "_walk_frame", removing)
        text = loop.run_until_complete(tool("browser_snapshot")(diff_from_last=False))
    finally:
        loop.run_until_complete(tool("browser_close")())
    assert removed, text
    assert re.search(r"Frames gone: [123] detached", text), text
    assert "NOT measured" not in text and "-32602" not in text and "No frame for given id" not in text, text
