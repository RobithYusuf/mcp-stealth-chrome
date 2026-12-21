"""browser_snapshot(changes_only=True): only what differs from the earlier snapshot, with refs that work.

The unit tests run always. The browser tests need MCP_E2E=1: headless, an ephemeral profile, loopback only,
over a real MCP client.
"""
import functools
import http.server
import json
import os
import pathlib
import re
import threading

import pytest

from mcp_stealth_chrome import server
from mcp_stealth_chrome.refs import _ref_range
from mcp_stealth_chrome.snapshot import diff_elements, new_text_lines

from _protocol import SAFE_ARGS, Client

E2E = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")
FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def _el(ref, **extra):
    return {"ref": ref, "tag": "input", **extra}


def test_diff_names_states_the_row_does_not_print_and_ignores_where_it_sits():
    before = {"e0": _el("e0", _v="a", text="a"), "e1": _el("e1", at="1,1", frame="f1"),
              "e2": _el("e2", checked=True), "e3": _el("e3")}
    added, changed, gone = diff_elements(before, [
        _el("e0", _v="b", text="b"), _el("e1", at="9,9", frame="f2"), _el("e2"), _el("e4")])
    assert [el["ref"] for el in added] == ["e4"] and gone == ["e3"]
    assert [(el["ref"], note) for el, note in changed] == [
        ("e0", 'value: "a" -> "b"'), ("e2", "no longer checked")]


def test_new_text_puts_alerts_first_and_cuts_an_inserted_run_out_of_its_line():
    before = {"lines": ["Name Email Send Clear", "3 items"], "live": []}
    found = new_text_lines(before, ["Name Email Send Clear Enter an email", "3 items", "Saved", "Oops"],
                           ["Oops"], shown=[{"text": "Saved"}])
    assert found == [("alert/status", "Oops"), ("", "Enter an email")]


def test_a_ref_map_with_gaps_does_not_claim_a_contiguous_range():
    assert _ref_range({"e0": 1, "e1": 1}) == "e0..e1"
    assert _ref_range({"e0": 1, "e7": 1}) == "2 refs up to e7, with gaps"


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(FIXTURES)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def _client(tmp, masks=None):
    env = {"MCP_STEALTH_DATA_DIR": str(tmp / "data"), "MCP_STEALTH_SETTINGS": str(tmp / "settings.json"),
           "MCP_STEALTH_PROFILE_GC": "0"}
    if masks:
        (tmp / "settings.json").write_text(json.dumps({"page_masks": masks}))
        os.chmod(tmp / "settings.json", 0o600)
    client = Client(env=env)
    reply = client.call("browser_launch", _timeout=90, headless=True, persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    return client


@pytest.fixture(scope="module")
def mcp(tmp_path_factory):
    client = _client(tmp_path_factory.mktemp("changes"))
    yield client
    client.call("browser_close")
    client.close()


def _open(mcp, site, page):
    reply = mcp.call("navigate", url=f"{site}/{page}")
    assert not reply.failed, reply.text


def _snap(mcp, **kw):
    reply = mcp.call("browser_snapshot", **kw)
    assert not reply.failed, reply.text
    return reply.text


def _ref(text, needle):
    return next(re.search(r"ref=(e\d+)", line).group(1) for line in text.splitlines()
                if needle in line and "ref=" in line)


@E2E
def test_a_form_reports_values_errors_and_keeps_refs_that_work(mcp, site):
    _open(mcp, site, "changes_form.html")
    first = _snap(mcp, changes_only=True)
    assert first.startswith("Full list, not only changes: there is no earlier snapshot")
    email, pw, submit = _ref(first, 'label="Email"'), _ref(first, 'label="Password"'), _ref(first, 'type=submit')

    mcp.call("fill", ref=email, value="nope")
    mcp.call("fill", ref=pw, value="hunter2-secret")
    mcp.call("select_option", selector="#country", value="Japan")
    mcp.call("fill", selector="#about", value="hello there")
    mcp.call("click", ref=submit)
    changes = _snap(mcp, changes_only=True)
    assert f"~ ref={email} " in changes and 'invalid: "" -> "true"' in changes
    assert 'value: "" -> "14 characters (hidden)"' in changes and "hunter2" not in changes
    assert 'value: "Indonesia" -> "Japan"' in changes and 'value: "" -> "hello there"' in changes
    assert 'role=alert "The form has 1 error"' in changes
    assert 'Enter a valid email address"' in changes
    assert "unchanged." in changes and 'label="Phone"' not in changes
    # The kept ref still names its element, and the added alert's ref is a new number.
    assert not mcp.call("fill", ref=email, value="a@b.co").failed
    assert mcp.evaluate("document.getElementById('email').value").endswith("a@b.co")
    again = _snap(mcp, changes_only=True)
    assert f'~ ref={email} ' in again and "1 changed" in again
    nothing = _snap(mcp, changes_only=True)
    assert "Nothing changed among the elements a snapshot lists" in nothing
    assert "this does not mean the page did not change" in nothing
    # A default call after it numbers e0.. again, so it must list, not answer "details omitted".
    plain = _snap(mcp)
    assert "unchanged; details omitted" not in plain and "ref=e0 " in plain
    assert "Full list" not in plain


@E2E
def test_a_filtered_list_names_what_went_and_a_gone_ref_fails(mcp, site):
    _open(mcp, site, "changes_list.html")
    full = _snap(mcp, max_elements=0)
    archive, keep = _ref(full, '"Archive 5"'), _ref(full, '"Archive 19"')
    mcp.call("fill", selector="#q", value="Order 19")
    mcp.call("click", selector="#go")
    changes = _snap(mcp, changes_only=True, max_elements=0)
    assert "- gone: e3-" in changes and '"11 orders match"' in changes
    assert len(changes) < len(full) / 20, changes
    gone = mcp.call("click", ref=archive)
    assert gone.failed and "not in the latest snapshot" in gone.text and "with gaps" in gone.text
    assert not mcp.call("click", ref=keep).failed


@E2E
def test_a_modal_and_what_stops_a_comparison(mcp, site):
    _open(mcp, site, "changes_modal.html")
    full = _snap(mcp)
    mcp.call("click", selector="#del")
    mcp.call("click", selector="#adv")
    changes = _snap(mcp, changes_only=True)
    assert "+ ref=" in changes and "Delete project?" in changes and '"This cannot be undone."' in changes
    assert 'expanded: "false" -> "true"' in changes
    assert _ref(full, '"Rename Beta"') not in re.findall(r"ref=(e\d+)", changes)
    other = _snap(mcp, changes_only=True, role="button")
    assert other.startswith("Full list, not only changes: the earlier snapshots of this tab used other filters")
    mcp.call("reload")
    reloaded = _snap(mcp, changes_only=True)
    assert reloaded.startswith("Full list, not only changes: the page was navigated or reloaded")


@E2E
def test_page_masks_hide_new_text_and_masked_values(site, tmp_path):
    client = _client(tmp_path, masks=[{"site": "127.0.0.1", "selector": "#errors", "label": "errors"},
                                      {"site": "127.0.0.1", "selector": "#about", "label": "about"}])
    try:
        _open(client, site, "changes_form.html")
        _snap(client)
        client.call("evaluate", allow_on_masked_page=True,
                    expression="document.getElementById('about').value = 'TOPSECRET-77'")
        client.call("click", selector="button[type=submit]")
        changes = _snap(client, changes_only=True)
        assert "The form has 1 error" in changes
        assert "valid email" not in changes and "TOPSECRET" not in changes, changes
    finally:
        client.call("browser_close")
        client.close()


def test_a_long_url_is_said_whole_once_in_a_navigation_reply():
    url = "data:text/html," + "x" * 900
    reply = server._nav_result("Navigated", {"requested_url": url, "final_url": url, "status": 200,
                                             "ready_state": "complete", "redirect_chain": []})
    assert reply.count("x" * 900) == 1 and json.loads(reply[reply.index("{"):])["final_url"] == url
    assert "more chars; get_url gives it whole" in reply.splitlines()[0]
    short = server._nav_result("Navigated", {"requested_url": "https://a.test/", "final_url": "https://a.test/"})
    assert "more chars" not in short
