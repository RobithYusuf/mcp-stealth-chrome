"""A field that searches a list, as on a real checkout (demo.pxp.io/dropin, 12 Dec 2026).

The country field there opens its list on a click, filters it as you type, and takes a value only
when an entry is clicked. After fill the field read "United Kingdom" while the page said "Please
select country", fill said only "filled", and click_role(role="option") clicked the field itself
because no element has that role. An agent spent 28 calls there and never paid.

Browser tests need MCP_E2E=1: headless, an ephemeral profile, loopback only.
"""
import http.server
import os
import threading
import urllib.parse

import pytest

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

_COUNTRIES = [("DE", "Germany"), ("GB", "United Kingdom"), ("FR", "France")]

_PICKER = (
    "<!doctype html><title>Picker</title><body style='margin:20px;font:14px sans-serif'>"
    "<h2>BILLING ADDRESS</h2><label for=c>Country</label>"
    "<div class=input-wrapper style='position:relative;width:260px'>"
    "<input id=c name=country-selection class=searchable-select-input autocomplete=off"
    " placeholder='Select country' style='width:250px;height:28px'>"
    "<div id=dd class=searchable-select-dropdown style='display:none;position:absolute;top:100%;left:0;"
    "width:250px;background:#fff;border:1px solid #888;z-index:5'>"
    + "".join(f"<div class=searchable-select-option data-value={code} style='cursor:pointer;padding:6px'>"
              f"<span><strong>{name}</strong></span></div>" for code, name in _COUNTRIES)
    + "</div></div><p id=err></p>"
    "<div><label for=city>City</label><input id=city style='width:200px'>"
    "<span style='cursor:pointer'>Use my location</span></div>"
    "<p style='cursor:pointer'>London</p>"
    "<script>const i=document.getElementById('c'),dd=document.getElementById('dd'),"
    "er=document.getElementById('err');window.chosen='';window.clicks=0;"
    "document.addEventListener('click',()=>window.clicks++,true);"
    "i.addEventListener('click',()=>dd.style.display='block');"
    "i.addEventListener('input',()=>{window.chosen='';for(const o of dd.children)"
    "o.style.display=o.textContent.toLowerCase().includes(i.value.toLowerCase())?'':'none';});"
    "dd.addEventListener('mousedown',e=>e.preventDefault());"
    "dd.addEventListener('click',e=>{const o=e.target.closest('.searchable-select-option');"
    "if(o){window.chosen=o.dataset.value;i.value=o.textContent;dd.style.display='none';}});"
    "i.addEventListener('blur',()=>{dd.style.display='none';"
    "er.textContent=window.chosen?'':'Please select country';});</script></body>"
)


class _Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def do_GET(self):
        found = urllib.parse.urlsplit(self.path).path == "/picker.html"
        data = _PICKER.encode() if found else b""
        self.send_response(200 if found else 404)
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
    reply = client.call("browser_launch", _timeout=90, url=f"{base}/picker.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _fresh(mcp, base):
    assert not mcp.call("navigate", url=f"{base}/picker.html").failed


def _js(mcp, expression):
    return mcp.call("evaluate", expression=expression).text


@e2e
def test_fill_on_a_closed_list_says_typing_may_not_choose(mcp, base):
    _fresh(mcp, base)
    reply = mcp.call("fill", selector="#c", value="United Kingdom")
    assert not reply.failed, reply.text
    assert "searches a list that has an entry 'United Kingdom'" in reply.text, reply.text
    assert "its list is closed: click the field to open it" in reply.text, reply.text
    assert "role=option?" in reply.text and "click(ref)" in reply.text, reply.text
    # What the note warns about: the page has not taken a value.
    assert _js(mcp, "window.chosen") in ("", "''", '""'), _js(mcp, "window.chosen")


@e2e
def test_fill_on_an_open_list_says_the_entry_is_shown(mcp, base):
    _fresh(mcp, base)
    assert not mcp.call("click", selector="#c").failed
    reply = mcp.call("fill", selector="#c", value="united kingdom")
    assert not reply.failed, reply.text
    assert "(shown now)" in reply.text, reply.text


@e2e
def test_fill_on_a_plain_field_adds_no_note(mcp, base):
    _fresh(mcp, base)
    reply = mcp.call("fill", selector="#city", value="London")
    assert reply.text == "filled", reply.text


@e2e
def test_click_role_never_clicks_an_element_of_another_role(mcp, base):
    _fresh(mcp, base)
    assert not mcp.call("click", selector="#c").failed
    before = _js(mcp, "window.clicks")
    reply = mcp.call("click_role", role="option", name="United Kingdom")
    assert reply.failed, reply.text
    assert "nothing was clicked" in reply.text and "does not have role option" in reply.text, reply.text
    assert "click_text('United Kingdom')" in reply.text and "role=option?" in reply.text, reply.text
    assert _js(mcp, "window.clicks") == before
    # The way the refusal points to works.
    snap = mcp.call("browser_snapshot", name_contains="Kingdom", diff_from_last=False).text
    row = next(x for x in snap.splitlines() if "role=option?" in x and "ref=" in x)
    ref = row.split("ref=")[1].split()[0]
    assert not mcp.call("click", ref=ref).failed
    assert "GB" in _js(mcp, "window.chosen")
