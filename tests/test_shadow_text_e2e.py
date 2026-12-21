"""Text and links drawn inside open shadow roots, and addresses that open no page. Real Chrome, local pages."""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")
APP = """<title>App</title><my-app><p>slotted words</p></my-app><script>
customElements.define('my-inner', class extends HTMLElement { connectedCallback() {
  this.attachShadow({mode: 'open'}).innerHTML = '<p>Inner deep 700</p><a href="/inner">inner link</a>'; }});
customElements.define('my-app', class extends HTMLElement { connectedCallback() {
  this.attachShadow({mode: 'open'}).innerHTML = '<style>p{color:red}</style><h1>Balance 500</h1><slot></slot>'
    + '<a href="/pay">Pay now</a><p style="display:none">never shown</p><my-inner style="display:contents"></my-inner>'; }});
</script>"""
PLAIN = "<p>one</p><p>two <b>three</b></p><p style='display:none'>hidden</p><ul><li>a<li>b</ul>"


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        self.send_response(204 if path == "/none" else 200)
        body = b""
        if path == "/file":
            body = b"x" * 100
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", "attachment; filename=f.bin")
        elif path != "/none":
            body = ("<!doctype html><meta charset=utf-8>" + (APP if path == "/app" else PLAIN)).encode()
            self.send_header("Content-Type", "text/html")
        if path != "/none":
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


def test_every_reader_sees_text_inside_open_shadow_roots(client, base):
    client.call("navigate", url=base + "/app")
    for tool, args in (("get_text", {}), ("get_text", {"selector": "my-app"}), ("scrape_page", {})):
        text = client.call(tool, **args).text
        assert "Balance 500" in text and "Inner deep 700" in text and "Pay now" in text, (tool, text)
        assert "never shown" not in text and "color:red" not in text and text.count("slotted words") == 1, (tool, text)
    assert json.loads(client.call("search_page", text="deep 700").text)["total"] == 1
    assert not client.call("wait_for", text="Inner deep", timeout=2).failed
    assert not client.call("assert_text_present", text="Balance 500", timeout=1).failed
    assert not client.call("wait_for_change", text="Balance 500", timeout=2).failed
    assert [row["text"] for row in json.loads(client.call("get_links").text)] == ["Pay now", "inner link"]
    assert "nothing is rendered yet" not in client.call("describe_page").text


def test_a_page_without_shadow_roots_reads_as_before(client, base):
    client.call("navigate", url=base + "/plain")
    assert client.call("get_text").text == client.evaluate("document.body.innerText")


def test_an_address_that_is_a_download_says_so_and_keeps_the_page(client, base):
    client.call("navigate", url=base + "/plain")
    said = client.call("navigate", url=base + "/file")
    assert not said.failed and said.text.startswith("No new page") and "'f.bin'" in said.text, said.text
    assert client.evaluate("location.pathname") == "/plain"


def test_an_answer_with_no_content_says_so(client, base):
    client.call("navigate", url=base + "/plain")
    said = client.call("navigate", url=base + "/none")
    assert not said.failed and "answered 204" in said.text, said.text


def test_an_address_that_does_not_answer_is_still_an_error(client):
    said = client.call("navigate", url="http://127.0.0.1:9/")
    assert said.failed and "navigate: the page did not load" in said.text, said.text


def test_links_and_text_in_a_masked_component_stay_hidden(client, base):
    assert not client.call("page_mask", action="add", site="127.0.0.1", selector="my-app", label="app").failed
    client.call("navigate", url=base + "/app")
    for tool in ("get_links", "get_text", "scrape_page"):
        text = client.call(tool).text
        assert "/pay" not in text and "Pay now" not in text and "700" not in text and "Balance" not in text, (tool, text)
