"""cookie_export and cookie_import on real Chrome: Cookie-Editor format, scopes, round trips.

Needs MCP_E2E=1. Local fixture server only, headless, an ephemeral profile, data under tmp_path.
Hosts: localhost, and *.test names mapped to 127.0.0.1 by the resolver (nothing leaves the machine).
"""

import functools
import http.server
import json
import os
import pathlib
import threading
import time

import pytest

from _protocol import Client

pytestmark = pytest.mark.skipif(os.environ.get("MCP_E2E") != "1", reason="real Chrome: set MCP_E2E=1")

RESOLVER = "--host-resolver-rules=MAP *.test 127.0.0.1, MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"
ARGS = ["--use-mock-keychain", RESOLVER]

# Values never seen in a tool reply.
SET = {
    "localhost": ["lh_host=SENTINEL_L1; Path=/; SameSite=Lax",
                  "lh_keep=SENTINEL_L2; Path=/; Max-Age=3600; HttpOnly; SameSite=Strict"],
    "app.cookie.test": ["dom=SENTINEL_D1; Domain=cookie.test; Path=/; Max-Age=7200; SameSite=Strict",
                        "app_only=SENTINEL_A1; Path=/app; HttpOnly",
                        "app_root=SENTINEL_A2; Path=/; Max-Age=5000; SameSite=Lax"],
    "auth.cookie.test": ["auth=SENTINEL_Z1; Path=/; Max-Age=3600; HttpOnly; SameSite=Lax"],
    "notcookie.test": ["other=SENTINEL_O1; Path=/"],
    "cookie.test.evil.test": ["evil=SENTINEL_E1; Path=/"],
}


class _Server(http.server.BaseHTTPRequestHandler):
    seen: list = []

    def log_message(self, *_a):
        pass

    def do_GET(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        _Server.seen.append({"host": host, "path": self.path, "cookie": self.headers.get("Cookie")})
        self.send_response(200)
        if self.path.startswith("/set"):
            for line in SET.get(host, []):
                self.send_header("Set-Cookie", line)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>c</title><p>ok</p>")


@pytest.fixture(scope="module")
def port():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(tmp_path_factory):
    root = tmp_path_factory.mktemp("cookie-data")
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(root)})
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def launch(mcp, url):
    reply = mcp.call("browser_launch", _timeout=90, url=url, headless=True, persistent=False, extra_args=ARGS)
    assert not reply.failed, reply.text


def seed(mcp, port):
    for host in SET:
        r = mcp.call("navigate", url=f"http://{host}:{port}/set")
        assert not r.failed, r.text


def export(mcp, **kw):
    reply = mcp.call("cookie_export", **kw)
    assert not reply.failed, reply.text
    assert "SENTINEL" not in reply.text, reply.text
    return pathlib.Path(reply.text.splitlines()[0].strip()), reply.text


def norm(rows, *, drop=()):
    out = set()
    for r in rows:
        rec = {
            "name": r["name"], "domain": r["domain"], "hostOnly": r["hostOnly"], "path": r["path"],
            "httpOnly": r["httpOnly"], "secure": r["secure"], "sameSite": r.get("sameSite"),
            "session": r["session"], "value": r["value"],
            "exp": round(r["expirationDate"] / 10) if "expirationDate" in r else None,
        }
        for k in drop:
            rec.pop(k, None)
        out.add(tuple(sorted(rec.items())))
    return out


def diff(after, before):
    a = {r["name"]: r for r in after}
    b = {r["name"]: r for r in before}
    out = []
    for name in sorted(set(a) | set(b)):
        ra, rb = a.get(name, {}), b.get(name, {})
        changed = {k: (rb.get(k), ra.get(k)) for k in set(ra) | set(rb)
                   if k != "value" and rb.get(k) != ra.get(k)}
        if changed:
            out.append(f"{name}: " + ", ".join(f"{k} {v[0]!r} -> {v[1]!r}" for k, v in sorted(changed.items())))
    return "\n".join(out)


@pytest.fixture(scope="module")
def seeded(mcp, port):
    launch(mcp, f"http://localhost:{port}/")
    seed(mcp, port)
    return port


def test_cookie_editor_shape(mcp, seeded):
    path, _ = export(mcp, scope="all")
    text = path.read_text()
    rows = json.loads(text)
    assert text.startswith("[\n    {"), "Cookie-Editor indents with 4 spaces"
    by = {r["name"]: r for r in rows}
    assert set(by) == {"lh_host", "lh_keep", "dom", "app_only", "app_root", "auth", "other", "evil"}
    for r in rows:
        assert r["storeId"] is None
        keys = [k for k in r if k not in ("value_masked", "value_length")]
        order = ["domain", "expirationDate", "hostOnly", "httpOnly", "name", "partitionKey", "path",
                 "sameSite", "secure", "session", "storeId", "value"]
        assert keys == [k for k in order if k in r], keys
    assert "expirationDate" not in by["lh_host"] and by["lh_host"]["session"] is True
    assert by["lh_keep"]["session"] is False and by["lh_keep"]["expirationDate"] > time.time()
    assert by["dom"]["domain"] == ".cookie.test" and by["dom"]["hostOnly"] is False
    assert by["app_only"]["hostOnly"] is True and by["app_only"]["path"] == "/app"
    assert by["dom"]["sameSite"] == "strict" and by["lh_host"]["sameSite"] == "lax"
    assert by["other"]["sameSite"] is None, "unset SameSite is written as null, like Cookie-Editor"


def test_scope_site_includes_subdomains_and_nothing_else(mcp, seeded):
    path, _ = export(mcp, url="cookie.test")
    names = {r["name"] for r in json.loads(path.read_text())}
    assert names == {"dom", "app_only", "app_root", "auth"}, names
    path, _ = export(mcp, url="app.cookie.test")
    names = {r["name"] for r in json.loads(path.read_text())}
    assert names == {"dom", "app_only", "app_root"}, names
    path, _ = export(mcp, url="cookie.test, localhost")
    names = {r["name"] for r in json.loads(path.read_text())}
    assert names == {"dom", "app_only", "app_root", "auth", "lh_host", "lh_keep"}, names


def test_scope_page_and_header_match_what_chrome_sends(mcp, seeded):
    port = seeded
    for page_path, expected in (("/app/x", {"dom", "app_only", "app_root"}), ("/appx", {"dom", "app_root"})):
        _Server.seen.clear()
        assert not mcp.call("navigate", url=f"http://app.cookie.test:{port}{page_path}").failed
        sent = [s for s in _Server.seen if s["path"] == page_path][-1]["cookie"] or ""
        sent_names = {p.split("=", 1)[0].strip() for p in sent.split(";") if p.strip()}
        assert sent_names == expected, sent
        path, _ = export(mcp)  # scope page is the default with no url
        assert {r["name"] for r in json.loads(path.read_text())} == expected
        hpath, _ = export(mcp, url=f"http://app.cookie.test:{port}{page_path}", format="header")
        header = hpath.read_text().strip()
        assert "; " not in header, "Cookie-Editor joins with ';' and no space"
        assert set(header.split(";")) == {p.strip() for p in sent.split(";")}, (header, sent)


def test_reveal_false_writes_no_values(mcp, seeded):
    path, reply = export(mcp, scope="all", reveal_values=False)
    assert "SENTINEL" not in path.read_text()
    assert "cannot be imported" in reply


@pytest.mark.parametrize("fmt", ["cookie-editor", "playwright", "netscape"])
def test_round_trip_into_a_new_browser(mcp, port, fmt):
    launch(mcp, f"http://localhost:{port}/")
    seed(mcp, port)
    before_path, _ = export(mcp, scope="all")
    before = json.loads(before_path.read_text())
    src, _ = export(mcp, scope="all", format=fmt)
    assert not mcp.call("browser_close", _timeout=40).failed
    launch(mcp, f"http://localhost:{port}/")
    empty, _ = export(mcp, scope="all")
    assert json.loads(empty.read_text()) == [], "a fresh ephemeral profile starts empty"
    reply = mcp.call("cookie_import", file_path=str(src)) if fmt != "netscape" else \
        mcp.call("cookie_import", raw_text=src.read_text())
    assert not reply.failed, reply.text
    assert "SENTINEL" not in reply.text
    after_path, _ = export(mcp, scope="all")
    after = json.loads(after_path.read_text())
    if fmt == "netscape":
        # Netscape has no SameSite and gives a session cookie now+1 day (as Cookie-Editor does).
        drop = ("sameSite", "session", "exp")
        assert norm(after, drop=drop) == norm(before, drop=drop)
        assert all(r["session"] is False for r in after)
    elif fmt == "playwright":
        drop = ("exp",)
        assert norm(after, drop=drop) == norm(before, drop=drop), diff(after, before)
    else:
        assert norm(after) == norm(before), diff(after, before)
    # Chrome really sends them where they belong after the import.
    _Server.seen.clear()
    assert not mcp.call("navigate", url=f"http://app.cookie.test:{port}/app/y").failed
    sent = [s for s in _Server.seen if s["path"] == "/app/y"][-1]["cookie"] or ""
    assert {p.split("=", 1)[0].strip() for p in sent.split(";")} == {"dom", "app_only", "app_root"}, sent


def test_host_only_import_lands_on_its_own_host_not_the_active_tab(mcp, port):
    launch(mcp, f"http://localhost:{port}/")
    assert not mcp.call("navigate", url=f"http://notcookie.test:{port}/").failed
    text = json.dumps([{
        "domain": "app.cookie.test", "expirationDate": time.time() + 3600, "hostOnly": True,
        "httpOnly": False, "name": "ho", "path": "/", "sameSite": None, "secure": False,
        "session": False, "storeId": None, "value": "SENTINEL_HO",
    }], indent=4)
    reply = mcp.call("cookie_import", raw_text=text)
    assert not reply.failed, reply.text
    path, _ = export(mcp, scope="all")
    rows = [r for r in json.loads(path.read_text()) if r["name"] == "ho"]
    assert len(rows) == 1 and rows[0]["domain"] == "app.cookie.test" and rows[0]["hostOnly"] is True, (rows, reply.text)


def test_imports_cookie_editor_json_as_it_writes_it(mcp, port):
    """The shape Cookie-Editor's JsonFormat.format writes (chrome.cookies.Cookie, storeId null,
    sameSite null for unspecified), including a session cookie without expirationDate."""
    launch(mcp, f"http://localhost:{port}/")
    exp = int(time.time()) + 86400
    text = json.dumps([
        {"domain": ".cookie.test", "expirationDate": exp + 0.5, "hostOnly": False, "httpOnly": True,
         "name": "ce_dom", "path": "/", "sameSite": "strict", "secure": False, "session": False,
         "storeId": None, "value": "SENTINEL_C1"},
        {"domain": "auth.cookie.test", "hostOnly": True, "httpOnly": False, "name": "ce_sess",
         "path": "/", "sameSite": "lax", "secure": False, "session": True, "storeId": None,
         "value": "SENTINEL_C2"},
    ], indent=4)
    reply = mcp.call("cookie_import", raw_text=text)
    assert not reply.failed, reply.text
    path, _ = export(mcp, scope="all")
    by = {r["name"]: r for r in json.loads(path.read_text())}
    assert by["ce_dom"]["domain"] == ".cookie.test" and by["ce_dom"]["httpOnly"] is True
    assert abs(by["ce_dom"]["expirationDate"] - (exp + 0.5)) < 2
    assert by["ce_sess"]["session"] is True and "expirationDate" not in by["ce_sess"]
    assert by["ce_sess"]["hostOnly"] is True and by["ce_sess"]["domain"] == "auth.cookie.test"
    assert by["ce_sess"]["sameSite"] == "lax"


def test_a_cookie_chrome_refuses_is_reported_not_counted(mcp, port):
    launch(mcp, f"http://localhost:{port}/")
    text = json.dumps([
        {"name": "ok1", "value": "SENTINEL_K1", "domain": "app.cookie.test", "path": "/", "hostOnly": True},
        {"name": "bad1", "value": "SENTINEL_K2", "domain": "app.cookie.test", "path": "/", "hostOnly": True,
         "secure": False, "sameSite": "no_restriction"},
    ])
    reply = mcp.call("cookie_import", raw_text=text)
    assert not reply.failed, reply.text
    assert "imported 1 of 2" in reply.text and "refused 1 (bad1)" in reply.text, reply.text
    reply = mcp.call("cookie_import", raw_text=json.dumps([text and json.loads(text)[1]]))
    assert reply.failed and "imported 0 of 1" in reply.text, reply.text
