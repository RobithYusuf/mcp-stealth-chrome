"""A snapshot that tells identical rows apart and lists what a custom widget shows.

Found on a real checkout (demo.pxp.io/dropin): two `Pay 390 USD` buttons and two `Card CVC`
fields in different frames printed as the same row, the ARIA widget roles were not in the
selector list at all, and the options of a custom country list (plain divs with a pointer
cursor) were never listed.

The unit tests run always. The browser tests need MCP_E2E=1: headless, an ephemeral profile,
loopback only, the card frames served from another origin as a payment page's frames are.
"""
import http.server
import os
import re
import threading
import urllib.parse

import pytest

from mcp_stealth_chrome.snapshot import format_snapshot


def _rows(text: str) -> list[str]:
    return [line for line in text.splitlines() if re.match(r"[ *] ref=e\d+ ", line)]


def _render(elements, **kw):
    return format_snapshot(elements, "https://pay.test/", "Pay", **kw)


# ── unit: what format_snapshot prints ─────────────────────────────────────

def _pay(ref, **extra):
    return {"ref": ref, "tag": "button", "type": "submit", "text": "Pay 390 USD", **extra}


def test_twin_rows_get_their_place_and_ordinary_rows_get_nothing():
    rows = _rows(_render([
        _pay("e0", _ch="CARD ON FILE"), _pay("e1", _ch="BILLING ADDRESS"),
        {"ref": "e2", "tag": "a", "text": "Help", "_ch": "BILLING ADDRESS"},
    ]))
    assert rows[0].endswith('"Pay 390 USD" in="CARD ON FILE"'), rows
    assert rows[1].endswith('"Pay 390 USD" in="BILLING ADDRESS"'), rows
    assert "in=" not in rows[2], rows


def test_a_page_without_twins_prints_exactly_what_it_printed_before():
    plain = _render([{"ref": "e0", "tag": "button", "text": "Go"},
                     {"ref": "e1", "tag": "button", "text": "Stop"}])
    withwhere = _render([{"ref": "e0", "tag": "button", "text": "Go", "_ch": "A", "_ca": "B"},
                         {"ref": "e1", "tag": "button", "text": "Stop", "_ch": "A", "_ca": "B"}])
    assert plain == withwhere and "in=" not in plain


def test_the_first_kind_of_place_that_separates_all_the_twins_is_used():
    # The form is named alike on both, so the heading before each is what differs.
    rows = _rows(_render([_pay("e0", _ca="Checkout", _ch="Saved"),
                          _pay("e1", _ca="Checkout", _ch="New")]))
    assert 'in="Saved"' in rows[0] and 'in="New"' in rows[1], rows


def test_twins_that_differ_only_by_placeholder_still_get_their_place():
    cvc = {"tag": "input", "type": "password", "aria": "Card CVC"}
    rows = _rows(_render([
        {**cvc, "ref": "e0", "frame": "f3", "placeholder": "1234", "_fch": "NEW CARD ENTRY"},
        {**cvc, "ref": "e1", "frame": "f5", "placeholder": "123", "_fch": "CARD ON FILE"},
    ]))
    assert 'in="NEW CARD ENTRY"' in rows[0] and 'in="CARD ON FILE"' in rows[1], rows


def test_rows_told_apart_by_their_placeholder_are_not_called_identical():
    # PXP's billing inputs: no label, the same section, only the placeholder differs (13 Dec 2026).
    field = {"tag": "input", "_fch": "BILLING ADDRESS"}
    text = _render([{**field, "ref": "e0", "placeholder": "Postcode"},
                    {**field, "ref": "e1", "placeholder": "Example Street, City"}])
    assert "Identical rows" not in text, text
    assert "in=" not in text


def test_twins_in_two_frames_take_the_place_of_their_iframe():
    cvc = {"tag": "input", "type": "password", "aria": "Card CVC"}
    rows = _rows(_render([
        {**cvc, "ref": "e0", "frame": "f1", "_fch": "CARD ON FILE"},
        {**cvc, "ref": "e1", "frame": "f2", "_fch": "NEW CARD ENTRY"},
    ]))
    assert rows[0].endswith('aria="Card CVC" in="CARD ON FILE"'), rows
    assert rows[1].endswith('in="NEW CARD ENTRY"'), rows


def test_twins_with_the_same_place_get_no_invented_difference_and_are_named():
    text = _render([_pay("e0", _ch="Pay"), _pay("e1", _ch="Pay"), _pay("e2", _ch="Pay")])
    assert "in=" not in text
    assert "Identical rows: e0, e1, e2 print the same and sit in the same section" in text


def test_twins_told_apart_only_by_their_frame_are_not_called_identical():
    cvc = {"tag": "input", "aria": "Card CVC"}
    text = _render([{**cvc, "ref": "e0", "frame": "f1"}, {**cvc, "ref": "e1", "frame": "f2"}])
    assert "Identical rows" not in text and "in=" not in text


def test_a_twin_without_a_place_keeps_a_bare_row():
    rows = _rows(_render([_pay("e0", _ch="Saved"), _pay("e1", _ch="New"), _pay("e2")]))
    assert 'in="Saved"' in rows[0] and 'in="New"' in rows[1] and "in=" not in rows[2], rows


def test_inferred_options_are_counted_and_explained():
    counts = {"matched": 3, "measured": 3, "eligible": 3, "returned": 3, "omitted": 0,
              "inferred": 3, "excluded": {"inferred_cap": 7},
              "container": {"requested": False}, "frames": {"walked": [{"label": "main"}]}}
    text = _render([{"ref": "e0", "tag": "div", "role": "option?", "text": "United Kingdom"}],
                   counts=counts, options={"max_elements": 100})
    assert '[div] role=option? "United Kingdom"' in text
    assert "Inferred: 3 row(s) marked role=option?" in text
    assert "7 more row(s) of the open list past the first 60" in text


# ── real Chrome ───────────────────────────────────────────────────────────

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

COUNTRIES = ["Germany", "United Kingdom", "United States", "Uruguay"]


def _pages() -> dict:
    options = "".join(
        f'<div class="searchable-select-option" style="cursor:pointer;padding:6px">{c}</div>'
        for c in COUNTRIES)
    return {
        "/cvc.html": ("<!doctype html><title>cvc</title><body style='margin:0'>"
                      "<input type=password aria-label='Card CVC' style='width:200px;height:30px'>"),
        "/plain.html": ("<!doctype html><title>Plain</title><h1>Shop</h1><button>Go</button>"
                        "<a href='/x'>More</a><input aria-label='Search'>"),
        "/twins.html": ("<!doctype html><title>Twins</title><body style='margin:0'>"
                        "<h2>CARD ON FILE</h2><button type=submit>Pay 390 USD</button>"
                        "<h2>NEW CARD ENTRY</h2><input aria-label='Name'>"
                        "<h3>BILLING ADDRESS</h3><button type=submit>Pay 390 USD</button></body>"),
        "/same.html": ("<!doctype html><title>Same</title><h2>Pay</h2>"
                       "<button>Pay 390 USD</button><button>Pay 390 USD</button>"),
        "/frames.html": ("<!doctype html><title>Frames</title><body style='margin:0'>"
                         "<h2>CARD ON FILE</h2>"
                         "<iframe style='width:260px;height:40px;border:0' src='{cross}/cvc.html'></iframe>"
                         "<h2>NEW CARD ENTRY</h2>"
                         "<iframe style='width:260px;height:40px;border:0' src='{cross}/cvc.html'></iframe>"
                         "</body>"),
        "/aria.html": ("<!doctype html><title>Aria</title><body>"
                       "<ul role=listbox aria-label=Fruit>"
                       "<li role=option tabindex=-1 id=apple onclick=\"document.title='picked Apple'\">Apple</li>"
                       "<li role=option tabindex=-1 aria-selected=true>Pear</li></ul>"
                       "<div role=switch tabindex=0 aria-checked=false>Dark mode</div>"
                       "<div role=slider tabindex=0 aria-label=Volume aria-valuenow=3 style='display:inline-block;width:60px;height:20px'></div>"
                       "<div role=searchbox tabindex=0 aria-label=Find style='display:inline-block;width:60px;height:20px'></div>"
                       "<div role=spinbutton tabindex=0 aria-label=Qty style='display:inline-block;width:60px;height:20px'></div>"
                       "<div role=treeitem tabindex=0>Folder</div>"
                       "<div role=menuitemcheckbox tabindex=0>Bold</div>"
                       "<div role=menuitemradio tabindex=0>Left</div>"
                       "<div role=combobox tabindex=0 aria-label=Pick style='display:inline-block;width:60px;height:20px'></div></body>"),
        "/select.html": ("<!doctype html><title>Select</title><body style='margin:20px;font:14px sans-serif'>"
                         "<h2>BILLING ADDRESS</h2><label for=c>Country</label>"
                         "<div style='position:relative;width:260px'>"
                         "<input id=c name=country-selection class=searchable-select-input autocomplete=off"
                         " style='width:250px;height:28px'>"
                         "<div id=dd style='display:none;position:absolute;top:100%;left:0;width:250px;"
                         "background:#fff;border:1px solid #888;z-index:5'>" + options + "</div></div>"
                         "<script>const i=document.getElementById('c'),d=document.getElementById('dd');"
                         "i.addEventListener('focus',()=>d.style.display='block');"
                         "i.addEventListener('click',()=>d.style.display='block');"
                         "d.addEventListener('click',e=>{if(e.target.classList.contains('searchable-select-option'))"
                         "{i.value=e.target.textContent;d.style.display='none';}});</script></body>"),
        "/big.html": ("<!doctype html><title>Big</title><body style='margin:20px'>"
                      "<input id=c aria-label=City autofocus style='width:200px;height:28px'>"
                      "<div style='position:absolute;top:60px;left:20px;width:200px;background:#fff'>"
                      + "".join(f"<div style='cursor:pointer;height:20px'>City {n}</div>" for n in range(70))
                      + "</div></body>"),
        # Pointer cards everywhere, a focused field, a positioned panel far from it: no open list.
        "/cards.html": ("<!doctype html><title>Cards</title><body style='margin:20px;font:14px sans-serif'>"
                        "<input id=q aria-label=Search autofocus style='width:200px;height:28px'>"
                        "<div style='margin-top:20px'>"
                        "<div style='cursor:pointer;padding:8px' onclick=1>Plan Basic</div>"
                        "<div style='cursor:pointer;padding:8px' onclick=1>Plan Pro</div></div>"
                        "<div style='position:absolute;top:500px;left:20px;width:200px'>"
                        "<div style='cursor:pointer;padding:8px' onclick=1>Offer one</div>"
                        "<div style='cursor:pointer;padding:8px' onclick=1>Offer two</div></div></body>"),
    }


class _Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        page = _pages().get(path)
        if page is not None:
            page = page.replace("{cross}", f"http://127.0.0.1:{self.server.server_port}")
        data = (page or "").encode()
        self.send_response(200 if page is not None else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://localhost:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(base):
    from _protocol import SAFE_ARGS, Client
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=f"{base}/plain.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _snap(mcp, base, page, **kw):
    assert not mcp.call("navigate", url=f"{base}/{page}").failed
    reply = mcp.call("browser_snapshot", diff_from_last=False, **kw)
    assert not reply.failed, reply.text
    return reply.text


def _counts_agree(text: str):
    line = next(x for x in text.splitlines() if x.startswith("Counts:"))
    returned = int(re.search(r"returned (\d+)", line).group(1))
    assert returned == len(_rows(text)), (line, text)


@e2e
def test_identical_buttons_under_different_headings_say_where_they_are(mcp, base):
    text = _snap(mcp, base, "twins.html")
    pays = [r for r in _rows(text) if "Pay 390 USD" in r]
    assert len(pays) == 2, text
    assert pays[0].endswith('in="CARD ON FILE"') and pays[1].endswith('in="BILLING ADDRESS"'), pays
    # Only the twins carry it.
    assert sum("in=" in r for r in _rows(text)) == 2, text
    _counts_agree(text)


@e2e
def test_twins_under_one_heading_are_not_given_an_invented_difference(mcp, base):
    text = _snap(mcp, base, "same.html")
    assert "in=" not in text and "Identical rows: e" in text, text


@e2e
def test_identical_fields_in_two_frames_take_the_place_of_their_iframe(mcp, base):
    assert not mcp.call("navigate", url=f"{base}/frames.html").failed
    assert not mcp.call("wait_for", frame_url="cvc.html", timeout=10).failed
    text = mcp.call("browser_snapshot", diff_from_last=False).text
    fields = [r for r in _rows(text) if "Card CVC" in r]
    assert len(fields) == 2, text
    assert 'in="CARD ON FILE"' in fields[0] and 'in="NEW CARD ENTRY"' in fields[1], fields
    _counts_agree(text)


@e2e
def test_aria_widget_roles_are_listed_with_refs(mcp, base):
    text = _snap(mcp, base, "aria.html")
    for role in ("option", "listbox", "switch", "slider", "searchbox", "spinbutton",
                 "treeitem", "menuitemcheckbox", "menuitemradio", "combobox"):
        assert re.search(rf"role={role}(\s|$)", text), (role, text)
    assert "option?" not in text, text
    apple = next(r for r in _rows(text) if '"Apple"' in r)
    ref = re.search(r"ref=(e\d+)", apple).group(1)
    assert not mcp.call("click", ref=ref).failed
    assert "picked Apple" in mcp.call("evaluate", expression="document.title").text
    _counts_agree(text)


@e2e
def test_the_options_of_an_open_custom_list_get_refs_and_clicking_one_selects_it(mcp, base):
    before = _snap(mcp, base, "select.html")
    assert "option?" not in before and "Inferred:" not in before, before
    field = next(r for r in _rows(before) if 'label="Country"' in r)
    assert not mcp.call("click", ref=re.search(r"ref=(e\d+)", field).group(1)).failed
    text = mcp.call("browser_snapshot", diff_from_last=False).text
    rows = [r for r in _rows(text) if "role=option?" in r]
    assert [re.search(r'"([^"]+)"', r).group(1) for r in rows] == COUNTRIES, text
    assert all("ref=e" in r and "[div]" in r for r in rows), rows
    assert "Inferred: 4 row(s) marked role=option?" in text, text
    _counts_agree(text)
    uk = next(r for r in rows if "United Kingdom" in r)
    clicked = mcp.call("click", ref=re.search(r"ref=(e\d+)", uk).group(1))
    assert not clicked.failed, clicked.text
    assert "United Kingdom" in mcp.call("evaluate", expression="document.getElementById('c').value").text
    # The list is closed again: nothing is guessed any more.
    assert "option?" not in mcp.call("browser_snapshot", diff_from_last=False).text


@e2e
def test_a_long_open_list_is_cut_at_sixty_rows_and_the_rest_is_counted(mcp, base):
    text = _snap(mcp, base, "big.html")
    rows = [r for r in _rows(text) if "role=option?" in r]
    assert len(rows) == 60, len(rows)
    assert "Inferred: 60 row(s)" in text and "10 more row(s) of the open list past the first 60" in text, text
    line = next(x for x in text.splitlines() if x.startswith("Counts:"))
    assert "measured 71" in line and "eligible 61" in line and "returned 61" in line, line
    _counts_agree(text)


@e2e
def test_a_page_of_pointer_cards_with_no_open_list_gets_no_guessed_options(mcp, base):
    # No field with the focus has a list beside it, so nothing is guessed to be an option. The cards
    # are still elements a person clicks: they are listed as role=clickable?, a different guess.
    text = _snap(mcp, base, "cards.html")
    assert "option?" not in text, text
    rows = [r for r in _rows(text) if "role=clickable?" in r]
    assert [re.search(r'"([^"]+)"', r).group(1) for r in rows] == [
        "Plan Basic", "Plan Pro", "Offer one", "Offer two"], text
    _counts_agree(text)


@e2e
def test_an_ordinary_page_is_unchanged(mcp, base):
    text = _snap(mcp, base, "plain.html")
    assert "in=" not in text and "option?" not in text and "Identical rows" not in text, text
    _counts_agree(text)
