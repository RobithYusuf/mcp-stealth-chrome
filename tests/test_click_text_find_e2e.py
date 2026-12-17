"""click_text when nodriver's own text search cannot read one of its matches, on real Chrome (MCP_E2E=1).

A match inside a nested iframe has no parent node in nodriver's tree, and Tab.find raised
"'NoneType' object has no attribute 'text_all'" for the whole call. Headless, ephemeral profile, data: pages.
"""
import os
import urllib.parse

import pytest

from _protocol import SAFE_ARGS, Client

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")

NESTED = "<iframe srcdoc=\"<iframe srcdoc='<b>Start Game</b>'></iframe>\"></iframe>"
TWIN = ("<button id=real onclick=\"document.title='pressed'\">Start Game</button>" + NESTED)


@pytest.fixture(scope="module")
def mcp():
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url="about:blank", headless=True, persistent=False,
                        extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def _open(mcp, body):
    r = mcp.call("navigate", url="data:text/html," + urllib.parse.quote("<body>" + body + "</body>"))
    assert not r.failed, r.text
    mcp.call("wait_for", selector="body")


@e2e
def test_a_match_nodriver_cannot_read_is_a_clear_error_not_an_internal_one(mcp):
    _open(mcp, NESTED)
    reply = mcp.call("click_text", text="Start Game", verify=False)
    assert reply.failed
    assert "NoneType" not in reply.text.split("the page search failed on it:")[0], reply.text
    assert "NOT clicked, nothing was pressed" in reply.text and "went away or cannot be read" in reply.text, reply.text


@e2e
def test_a_reachable_twin_is_still_clicked_and_the_unreadable_match_is_named(mcp):
    _open(mcp, TWIN)
    reply = mcp.call("click_text", text="Start Game", verify=False)
    assert not reply.failed, reply.text
    assert "clicked" in reply.text and "could not read one of its matches" in reply.text, reply.text
    assert mcp.call("evaluate", expression="document.title").text.strip('"') == "pressed"
