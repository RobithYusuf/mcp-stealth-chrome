"""app_state on real Chrome: a React 18 production build, Vue 3 (production and development builds),
Vue 2, a page with no framework. Over a real MCP client, headless, loopback only, local pages.

Needs MCP_E2E=1. The libraries are the vendored MIT builds in tests/fixtures/vendor.
"""
import http.server
import json
import os
import pathlib
import threading

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

FIX = pathlib.Path(__file__).parent / "fixtures"


class _H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        name = self.path.split("?")[0].lstrip("/")
        path = (FIX / name).resolve()
        if FIX.resolve() not in path.parents or not path.is_file():
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/javascript" if name.endswith(".js") else "text/html")
        self.end_headers()
        self.wfile.write(path.read_bytes())


@pytest.fixture(scope="module")
def base():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(scope="module")
def mcp(base):
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url=base + "/app_plain.html", headless=True,
                        persistent=False, extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _open(mcp, base, page):
    reply = mcp.call("navigate", url=base + "/" + page)
    assert not reply.failed, reply.text
    mcp.call("wait_for", selector="#wrap, #game, #p", timeout=10000)


def _state(mcp, **args):
    reply = mcp.call("app_state", **args)
    assert not reply.failed, reply.text
    return json.loads(reply.text)


def _large(report, path):
    return next((i for i in report["large"] if i["path"] == path), None)


# ── React ──────────────────────────────────────────────────────────────────


def test_react_overview_lists_the_hook_that_holds_the_words(mcp, base):
    _open(mcp, base, "app_react.html")
    report = _state(mcp, selector="#w")
    assert report["found"] and report["frameworks"][0]["name"] == "react"
    words = _large(report, "react:0.hooks[0]")
    assert words and words["kind"] == "array" and words["size"] == 300, report["large"]
    assert words["preview"].startswith('["word0","word1","word2"'), words
    rows = _large(report, "react:0.props.rows")
    assert rows and rows["size"] == 30
    assert any("minified" in n for n in report["notes"]), report["notes"]
    comp0 = report["components"][0]
    assert comp0["anchor"] == "react:0" and comp0["kind"] == "function"
    assert comp0["keys"]["hooks"][:3] == ["state", "state", "state"] and "effect" in comp0["keys"]["hooks"]
    assert any(c["kind"] == "provider" for c in report["components"])


def test_react_path_reads_the_whole_list_and_reports_a_cut(mcp, base):
    _open(mcp, base, "app_react.html")
    whole = _state(mcp, selector="#w", path="react:0.hooks[0]", limit=1000, max_chars=100000)
    assert whole["type"] == "array" and len(whole["value"]) == 300 and whole["value"][299] == "word299"
    assert whole["truncated_total"] == 0 and not whole["cut_by_max_chars"]
    cut = _state(mcp, selector="#w", path="react:0.hooks[0]", limit=10)
    assert len(cut["value"]) == 10
    assert cut["truncated"][0]["kind"] == "array" and cut["truncated"][0]["length"] == 300
    small = _state(mcp, selector="#w", path="react:0.hooks[0]", limit=1000, max_chars=300)
    assert small["cut_by_max_chars"] is True


def test_react_follows_the_live_state(mcp, base):
    _open(mcp, base, "app_react.html")
    assert _state(mcp, selector="#w", path="react:0.hooks[2]")["value"] == 0
    mcp.call("click", selector="#next")
    assert _state(mcp, selector="#w", path="react:0.hooks[2]")["value"] == 1


def test_react_hides_credentials_by_key_name_and_reveal_shows_them(mcp, base):
    _open(mcp, base, "app_react.html")
    hidden = _state(mcp, selector="#w", path="react:0.hooks[1]")
    assert hidden["value"]["token"].startswith("*** (") and hidden["value"]["user"] == "ann"
    assert "jwt-secret-value-123" not in json.dumps(hidden)
    assert "hidden" in hidden
    pw = _state(mcp, selector="#w", path="react:0.props.password")
    assert pw["value"].startswith("*** (")
    store = _state(mcp, selector="#w", path="react:1.value.session")
    assert store["value"]["accessToken"].startswith("*** (") and store["value"]["user"] == "bob"
    shown = _state(mcp, selector="#w", path="react:0.hooks[1]", reveal_values=True)
    assert shown["value"]["token"] == "jwt-secret-value-123"
    body = _state(mcp, selector="#w", path="react:1.value.session", reveal_values="body")
    assert body["value"]["accessToken"].startswith("*** (") and "reveal_note" in body
    # a secret-named parent hides everything below it in the overview too
    mcp.evaluate("window.__x = 1")
    overview = _state(mcp, selector="#w")
    assert "jwt-secret-value-123" not in json.dumps(overview) and "abc-access-token" not in json.dumps(overview)
    assert "pw-from-props" not in json.dumps(overview)
    # a long list under a secret-named key is listed, its preview hidden
    tokens = _large(overview, "react:0.props.tokens")
    assert tokens and tokens["size"] == 12 and "tok-secret" not in tokens["preview"] and "hidden" in tokens, tokens
    assert "tok-secret" not in json.dumps(overview)
    shown = _state(mcp, selector="#w", reveal_values=True)
    assert "tok-secret-0" in _large(shown, "react:0.props.tokens")["preview"]


def test_react_never_calls_a_getter(mcp, base):
    _open(mcp, base, "app_react.html")
    report = _state(mcp, selector="#w", path="react:0.hooks[3]")
    assert report["value"]["boom"] == "[getter, not called]" and report["value"]["plain"] == 7
    assert mcp.evaluate("String(window.boomCalled)") == "undefined"


def test_react_container_lists_components_from_the_root_down(mcp, base):
    _open(mcp, base, "app_react.html")
    report = _state(mcp, selector="#root")
    assert any("from the root downwards" in n for n in report["notes"]), report["notes"]
    assert any(c["kind"] == "function" for c in report["components"])
    assert _large(report, "react:%d.hooks[0]" % next(i for i, c in enumerate(report["components"]) if c["kind"] == "function"))


def test_react_bad_paths_say_what_is_wrong(mcp, base):
    _open(mcp, base, "app_react.html")
    for path, words in (("react:0.nope", "no key"), ("react:0.hooks[2].x", "nothing at"), ("react:99.props", "no such component"),
                        ("react:0", "names a component"), ("react:0.hooks[0", "cannot read")):
        reply = mcp.call("app_state", selector="#w", path=path)
        assert reply.failed and words in reply.text, (path, reply.text)
    assert mcp.call("app_state", path="elsewhere").failed
    assert mcp.call("app_state", depth=0).failed
    assert mcp.call("app_state", reveal_values="BODY").failed


# ── Vue 3 ──────────────────────────────────────────────────────────────────


def test_vue3_production_is_read_through_the_vnode_tree(mcp, base):
    _open(mcp, base, "app_vue3.html")
    assert mcp.evaluate("String(document.querySelector('#vw').__vueParentComponent)") == "undefined"
    report = _state(mcp, selector="#vw")
    assert report["frameworks"][0]["name"] == "vue3"
    assert any("vnode tree" in n for n in report["notes"]), report["notes"]
    words = _large(report, "vue3:0.setup.words")
    assert words and words["size"] == 300, report["large"]
    assert _large(report, "vue3:0.setup.rows")["size"] == 25
    read = _state(mcp, selector="#vw", path="vue3:0.setup.words", limit=1000, max_chars=100000)
    assert len(read["value"]) == 300 and read["value"][0] == "w0"
    # a computed ref is never evaluated
    doubled = _state(mcp, selector="#vw", path="vue3:0.setup.doubled")
    assert doubled["value"] == "[computed, not evaluated]"
    assert mcp.evaluate("String(window.computedRuns)") == "0"
    auth = _state(mcp, selector="#vw", path="vue3:0.setup.auth")
    # `auth` is itself a secret name: everything under it is hidden, the user too
    assert auth["value"] == {"token": "*** (13 chars)", "user": "*** (2 chars)"}
    assert "vue-jwt-value" not in json.dumps(report)


def test_vue3_child_component_props_and_the_walk_up(mcp, base):
    _open(mcp, base, "app_vue3.html")
    report = _state(mcp, selector="#list")
    assert report["components"][0]["keys"]["props"] == ["rows"]
    assert _large(report, "vue3:0.props.rows")["size"] == 25
    assert len(report["components"]) >= 2, report["components"]
    parent = _state(mcp, selector="#list", path="vue3:1.setup.words", limit=3)
    assert parent["value"] == ["w0", "w1", "w2"] and parent["truncated"][0]["length"] == 300


def test_vue3_container_lists_from_the_root(mcp, base):
    _open(mcp, base, "app_vue3.html")
    report = _state(mcp, selector="#app")
    assert any("root downwards" in n for n in report["notes"]), report["notes"]
    assert _large(report, "vue3:0.setup.words")


def test_vue3_development_build_uses_the_parent_component(mcp, base):
    _open(mcp, base, "app_vue3.html?dev")
    assert mcp.evaluate("String(typeof document.querySelector('#vw').__vueParentComponent)") == "object"
    report = _state(mcp, selector="#vw")
    assert any("__vueParentComponent" in n for n in report["notes"]), report["notes"]
    assert _large(report, "vue3:0.setup.words")["size"] == 300
    assert _state(mcp, selector="#vw", path="vue3:0.setup.doubled")["value"] == "[computed, not evaluated]"
    assert mcp.evaluate("String(window.computedRuns)") == "0"


# ── Vue 2 ──────────────────────────────────────────────────────────────────


def test_vue2_data_props_and_secrets(mcp, base):
    _open(mcp, base, "app_vue2.html")
    report = _state(mcp, selector="#list")
    assert report["frameworks"][0]["name"] == "vue2"
    assert _large(report, "vue2:0.props.rows")["size"] == 40
    parent = _state(mcp, selector="#list")
    assert any(c["anchor"] == "vue2:1" for c in parent["components"])
    words = _state(mcp, selector="#list", path="vue2:1.data.words", limit=1000)
    assert len(words["value"]) == 120
    session = _state(mcp, selector="#list", path="vue2:1.data.session")
    assert session["value"]["apiKey"].startswith("*** (") and session["value"]["name"] == "di"
    assert _state(mcp, selector="#list", path="vue2:1.data.session", reveal_values=True)["value"]["apiKey"] == "vue2-key-value"


# ── nothing found ──────────────────────────────────────────────────────────


def test_no_framework_is_said_plainly_and_other_frameworks_are_named(mcp, base):
    _open(mcp, base, "app_plain.html")
    report = _state(mcp, selector="#p")
    assert report["found"] is False and "not proof" in report["reason"]
    whole = _state(mcp)
    assert whole["found"] is False
    assert "svelte" in json.dumps(whole["other_frameworks_seen"])
    assert "does not read" in whole["reason"]
