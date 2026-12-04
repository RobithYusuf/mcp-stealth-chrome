"""FedCM account chooser over the real MCP protocol and headless Chrome."""
import json
import os
import pathlib
import tempfile
import time

import pytest

from _protocol import SAFE_ARGS, Client
from fixtures.fedcm_fixture import Fixture
pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")


@pytest.fixture(scope="module")
def fedcm():
    fixture = Fixture().start()
    data = pathlib.Path(tempfile.mkdtemp(prefix="fedcm-test-"))
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(data)})
    launch = client.call("browser_launch", url=fixture.rp_url, headless=True, persistent=False,
                         extra_args=SAFE_ARGS + ["--enable-features=FedCm"], _timeout=90)
    assert not launch.failed, launch.text
    yield client, fixture
    client.call("close_all_instances", _timeout=40)
    client.close()
    fixture.close()


def _wait_dialog(client, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = client.call("fedcm_dialog")
        if "AccountChooser" in result.text:
            return result
        time.sleep(.1)
    pytest.fail("FedCM chooser did not open")


def _request(client):
    result = client.evaluate("window.result=null; requestIdentity(); 'started'")
    assert result == "started"


def test_list_none_and_open(fedcm):
    client, fixture = fedcm
    assert "No FedCM dialog" in client.call("fedcm_dialog").text
    _request(client)
    shown = _wait_dialog(client)
    payload = json.loads(shown.text)
    assert payload["type"] == "AccountChooser"
    assert payload["accounts"][0]["email"] == "fake.one@example.test"


def test_select_delivers_token(fedcm):
    client, fixture = fedcm
    _request(client)
    _wait_dialog(client)
    selected = client.call("fedcm_dialog", action="select", account=0, _timeout=20)
    assert "account chosen" in selected.text
    deadline = time.monotonic() + 5
    result = None
    while time.monotonic() < deadline:
        result = json.loads(client.evaluate("JSON.stringify(window.result)"))
        if result and result.get("ok"):
            break
        time.sleep(.1)
    assert result and result["ok"] is True
    assert result["type"] == "identity"
    assert any("account_id=fake-1" in request for request in fixture.rp.cfg["assertion_requests"])
    assert "fake-token" not in selected.text


def test_dismiss_rejects_and_no_cooldown_reopens(fedcm):
    client, fixture = fedcm
    _request(client)
    _wait_dialog(client)
    dismissed = client.call("fedcm_dialog", action="dismiss")
    assert "trigger_cooldown=False" in dismissed.text
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = json.loads(client.evaluate("JSON.stringify(window.result)"))
        if result:
            break
        time.sleep(.1)
    assert result and result["ok"] is False
    assert result["name"] == "NetworkError"
    _request(client)
    _wait_dialog(client)


def test_tab_new_and_iframe_and_note(fedcm):
    client, fixture = fedcm
    opened = client.call("tab_new", url=fixture.rp_url, new_window=False, _timeout=60)
    assert not opened.failed, opened.text
    assert "No FedCM dialog" in client.call("fedcm_dialog").text
    _request(client)
    _wait_dialog(client)
    note = client.call("get_text")
    assert "[fedcm:" in note.text and "\n[fedcm:" in note.text

    client.call("fedcm_dialog", action="dismiss")
    client.call("navigate", url=fixture.rp_iframe_url, _timeout=60)
    started = client.evaluate("window.result=null; document.querySelector('#idp-frame').contentWindow.requestIdentity(); 'started'")
    assert started == "started"
    _wait_dialog(client)
    selected = client.call("fedcm_dialog", action="select", account="fake.one@example.test", _timeout=20)
    assert "account chosen" in selected.text
    deadline = time.monotonic() + 5
    frame_text = ""
    while time.monotonic() < deadline:
        frame_text = client.evaluate("JSON.stringify(document.querySelector('#idp-frame').contentWindow.result)")
        if "fake-token" in frame_text:
            break
        time.sleep(.1)
    assert "fake-token" in frame_text
def test_click_reports_measured_outcomes_with_fedcm_note(fedcm):
    client, fixture = fedcm
    client.call("navigate", url=fixture.rp_url, _timeout=60)
    _request(client)
    _wait_dialog(client)
    changed = client.call("click_text", text="change", _timeout=20)
    assert "page changed" in changed.text and "NO page change detected" not in changed.text
    assert changed.text.count("[fedcm:") == 1
    client.call("navigate", url=fixture.rp_url, _timeout=60)
    _request(client)
    _wait_dialog(client)
    noop = client.call("click_text", text="noop", _timeout=20)
    assert "NO page change detected" in noop.text
    assert noop.text.count("[fedcm:") == 1

def test_click_verify_false_with_and_without_chooser(fedcm):
    client, fixture = fedcm
    client.call("navigate", url=fixture.rp_url, _timeout=60)
    plain = client.call("click_text", text="request identity", verify=False, _timeout=20)
    assert "clicked — method=" in plain.text and "could NOT be verified" not in plain.text
    client.call("navigate", url=fixture.rp_url, _timeout=60)
    _request(client)
    _wait_dialog(client)
    chooser = client.call("click_text", text="request identity", verify=False, _timeout=20)
    assert "clicked — method=" in chooser.text and "could NOT be verified" not in chooser.text
