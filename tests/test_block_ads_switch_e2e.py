"""block_ads switched on and off in a running browser, on real Chrome. Needs MCP_E2E=1.

Uses the fixture of test_block_ads_e2e: one local server plays every host and its log is the
ground truth of what left the browser; the filter lists are served by it into a temporary folder.

    MCP_E2E=1 uv run pytest tests/test_block_ads_switch_e2e.py -v
"""
import asyncio
import importlib.util
import json
import os

import pytest
from _protocol import SAFE_ARGS, Client
from test_block_ads_e2e import (  # noqa: F401  (fixture is a pytest fixture)
    ALLOWED, BLOCKED, _args, _blocker_report, _wait_for, fixture, tool,
)

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")
needs_engine = pytest.mark.skipif(
    importlib.util.find_spec("adblock") is None,
    reason="needs the adblock extra: uv sync --extra adblock")

# google-analytics.com is on Chrome's HSTS preload list: its https upgrade fails against the plain
# fixture, so those two requests never reach it with or without a blocker (measured).
AD_REACHES_THE_SERVER = {entry for entry in BLOCKED if "google-analytics" not in entry[0]}
SWITCH = dict(headless=True, persistent=False, auto_verify=False)


def _pid_and_tab():
    from mcp_stealth_chrome import server
    from mcp_stealth_chrome.helpers import target_key
    return (server._browser_process_pid(server.BrowserState.browser),
            target_key(server.BrowserState.active_tab()), len(server.BrowserState.tabs))


async def _reload_and_settle(fx, wanted):
    fx.clear()
    await tool("reload")()
    await _wait_for(fx, wanted)
    return fx.seen()


async def _popup(fx, port):
    """A window.open popup that loads a page with one ad request and one plain image."""
    fx.clear()
    await tool("evaluate")(f"window.open('http://widget.test:{port}/second.html') && 1")
    await _wait_for(fx, {("widget.test", "/second.png")})
    seen = fx.seen()
    alive = await tool("evaluate")("1 + 1")
    return seen, alive


@needs_engine
def test_blocking_switches_on_and_off_in_one_running_browser(fixture, monkeypatch):
    from mcp_stealth_chrome import adblock
    releases = []
    real_release = adblock._release_every_target

    def spy(ws_url, budget):
        releases.append(ws_url)
        return real_release(ws_url, budget)

    monkeypatch.setattr(adblock, "_release_every_target", spy)
    p = fixture.port
    url = f"http://news.test:{p}/"

    async def scenario():
        out = {}
        out["launch"] = await tool("browser_launch")(url=url, extra_args=_args(False), **SWITCH)
        assert not out["launch"].startswith("Error"), out["launch"]
        try:
            await _wait_for(fixture, ALLOWED | AD_REACHES_THE_SERVER)
            out["before"] = fixture.seen()
            out["id0"] = _pid_and_tab()
            # on, in the running browser
            out["on"] = await tool("browser_launch")(block_ads=True, **SWITCH)
            out["id1"] = _pid_and_tab()
            out["status_on"] = json.loads(await tool("server_status")())["block_ads"]
            out["after_on"] = await _reload_and_settle(fixture, ALLOWED)
            out["popup_on"], out["alive_on"] = await _popup(fixture, p)
            # already on: a second True changes nothing; None leaves it
            out["again"] = await tool("browser_launch")(block_ads=True, **SWITCH)
            out["none"] = await tool("browser_launch")(**SWITCH)
            out["still_on"] = _blocker_report()["active"]
            # off, in the running browser
            out["releases_before_off"] = len(releases)
            out["off"] = await tool("browser_launch")(block_ads=False, **SWITCH)
            out["releases_after_off"] = len(releases)
            out["id2"] = _pid_and_tab()
            out["status_off"] = json.loads(await tool("server_status")())["block_ads"]
            out["after_off"] = await _reload_and_settle(fixture, ALLOWED | AD_REACHES_THE_SERVER)
            out["popup_off"], out["alive_off"] = await _popup(fixture, p)
            out["off_again"] = await tool("browser_launch")(block_ads=False, **SWITCH)
            out["tab_text"] = await tool("get_text")()
            return out
        finally:
            await tool("browser_close")()

    out = asyncio.run(scenario())
    assert AD_REACHES_THE_SERVER <= out["before"], out["before"]  # the ad requests went out before the switch
    assert "block_ads is ON for this browser from now" in out["on"], out["on"]
    assert "block_ads: on" in out["on"] and "rules" in out["on"], out["on"]  # coverage, as a launch says
    assert "keep what they loaded until reloaded" in out["on"] and "1 tab(s)" in out["on"], out["on"]
    assert out["id0"][:2] == out["id1"][:2] == out["id2"][:2], out  # same browser process, same tab
    assert out["status_on"]["browsers"] and out["status_on"]["browsers"][0]["active"], out["status_on"]
    assert out["after_on"] == ALLOWED, {"leaked": out["after_on"] - ALLOWED,
                                        "missing": ALLOWED - out["after_on"]}
    assert ("widget.test", "/second.png") in out["popup_on"], out["popup_on"]
    assert not any("googlesyndication" in h for h, _ in out["popup_on"]), out["popup_on"]
    assert "2" in out["alive_on"], out["alive_on"]
    assert "already ON" in out["again"], out["again"]
    assert "block_ads" not in out["none"], out["none"]
    assert out["still_on"] is True
    assert "block_ads is OFF for this browser from now" in out["off"], out["off"]
    assert not out["status_off"]["browsers"], out["status_off"]
    assert any("turned off by block_ads=False" in (e.get("ended") or "")
               for e in out["status_off"].get("ended", [])), out["status_off"]
    assert (ALLOWED | AD_REACHES_THE_SERVER) <= out["after_off"], {"blocked still": AD_REACHES_THE_SERVER - out["after_off"]}
    assert ("pagead2.googlesyndication.com", "/pagead/js/second.js") in out["popup_off"], out["popup_off"]
    assert ("widget.test", "/second.png") in out["popup_off"], out["popup_off"]
    assert "2" in out["alive_off"], out["alive_off"]
    # the end ran the release every end runs (a fresh connection starting any held target), once
    assert out["releases_after_off"] - out["releases_before_off"] == 1, releases
    assert "not on in this browser" in out["off_again"], out["off_again"]
    assert "stopped" not in out["off"].lower().replace("is off", ""), out["off"]
    assert "Text the reader came for." in out["tab_text"]


@needs_engine
def test_a_popup_opened_while_blocking_switches_off_still_loads(fixture):
    p = fixture.port

    async def scenario():
        launched = await tool("browser_launch")(url=f"http://news.test:{p}/", block_ads=True,
                                                extra_args=_args(False), **SWITCH)
        assert "block_ads: on" in launched, launched
        try:
            await _wait_for(fixture, ALLOWED)
            fixture.clear()
            # the popup opens 20 ms into the switch
            await tool("evaluate")(
                f"setTimeout(() => window.open('http://widget.test:{p}/second.html'), 20); 1")
            off = await tool("browser_launch")(block_ads=False, **SWITCH)
            await _wait_for(fixture, {("widget.test", "/second.png")}, 10)
            alive = await tool("evaluate")("1 + 1")
            tabs = await tool("tab_list")()
            return off, fixture.seen(), alive, tabs
        finally:
            await tool("browser_close")()

    off, seen, alive, tabs = asyncio.run(scenario())
    assert "block_ads is OFF" in off, off
    assert ("widget.test", "/second.png") in seen, seen
    assert "2" in alive, alive


@needs_engine
@pytest.mark.parametrize("start_with_blocker", [False, True], ids=["off-then-on", "on-then-off"])
def test_intercept_start_keeps_working_across_both_switches(fixture, start_with_blocker):
    """One Fetch owner per request on either side of a switch: every request is logged exactly
    once per load, ad requests read 'passed' without the blocker and 'blocked by block_ads' with
    it, and intercept_start stays active through both switches."""
    p = fixture.port
    url = f"http://news.test:{p}/"

    def per_load(log, path_start):
        return [e for e in log["requests"] if path_start in e["url"]]

    async def scenario():
        out = {}
        out["launch"] = await tool("browser_launch")(
            url=url, extra_args=_args(False), block_ads=True if start_with_blocker else None, **SWITCH)
        assert not out["launch"].startswith("Error"), out["launch"]
        try:
            await _wait_for(fixture, ALLOWED if start_with_blocker else ALLOWED | AD_REACHES_THE_SERVER)
            out["start"] = await tool("intercept_start")(url_pattern="*", action="observe",
                                                         max_events=2000)
            assert not out["start"].startswith("Error"), out["start"]
            steps = [("on", True), ("off", False)] if not start_with_blocker else [
                ("off", False), ("on", True)]
            for label, flag in steps:
                await tool("intercept_log")(clear=True)
                out[f"switch_{label}"] = await tool("browser_launch")(block_ads=flag, **SWITCH)
                await tool("intercept_log")(clear=True)
                await _reload_and_settle(fixture, ALLOWED)
                out[f"log_{label}"] = json.loads(await tool("intercept_log")(limit=2000))
                out[f"flags_{label}"] = await tool("evaluate")("1 + 1")
            out["stop"] = await tool("intercept_stop")()
            out["final"] = json.loads(await tool("intercept_log")())
            return out
        finally:
            await tool("browser_close")()

    out = asyncio.run(scenario())
    for label, blocked in (("on", True), ("off", False)):
        log = out[f"log_{label}"]
        assert log["active"] is True, (label, log)
        assert "2" in out[f"flags_{label}"]
        reqs = log["requests"]
        urls = [r["url"] for r in reqs]
        assert len(urls) == len(set(urls)), ("a request was logged twice", label, urls)
        ads = [r for r in reqs if "googlesyndication.com" in r["url"] or "doubleclick.net" in r["url"]]
        assert ads, (label, urls)
        want = "blocked by block_ads" if blocked else "passed"
        assert {r["outcome"] for r in ads} == {want}, (label, ads)
        assert any(r["url"].endswith("/logo.png") and r["outcome"] == "passed" for r in reqs), (label, urls)
    assert out["final"]["active"] is False and "stopped" in (out["final"]["stop_reason"] or ""), out["final"]


def test_block_ads_arrives_as_none_false_or_true_over_a_real_client():
    """Optional[bool] over a real client: listed as a boolean (_app.without_null_choice), and null
    and false arrive as sent. On a new launch None and False both mean no blocking; on a running browser False with
    no blocker says there was nothing to turn off, and None says nothing."""
    client = Client()
    try:
        listed = asyncio.run_coroutine_threadsafe(client.session.list_tools(), client._loop).result(30)
        for name in ("browser_launch", "spawn_browser"):
            schema = next(t for t in listed.tools if t.name == name).inputSchema["properties"]["block_ads"]
            kinds = {branch.get("type") for branch in schema.get("anyOf", [schema])}
            assert kinds == {"boolean"} and schema.get("default") is None, (name, schema)
        args = dict(headless=True, persistent=False, auto_verify=False, extra_args=SAFE_ARGS,
                    _timeout=90)
        first = client.call("browser_launch", block_ads=False, **args)
        assert not first.failed and "block_ads" not in first.text, first.text
        none = client.call("browser_launch", block_ads=None, **args)
        assert not none.failed and "block_ads" not in none.text, none.text
        off = client.call("browser_launch", block_ads=False, **args)
        assert "not on in this browser" in off.text, off.text
        status = client.call("server_status").json()
        assert "block_ads" in status
    finally:
        client.call("close_all_instances", _timeout=40)
        client.close()


@needs_engine
@pytest.mark.parametrize("isolate", [False, True], ids=["one-process", "site-per-process"])
def test_switching_off_with_iframes_open_reports_each_target_on_its_own(fixture, isolate):
    """A tab with two iframes (one a cross-site process target): the release gives each target its own short
    bound, so a target that never answers does not take the others' time, and the note says blocking is off."""
    p = fixture.port

    async def scenario():
        launched = await tool("browser_launch")(url=f"http://news.test:{p}/", block_ads=True,
                                                extra_args=_args(isolate), **SWITCH)
        assert "block_ads: on" in launched, launched
        try:
            await _wait_for(fixture, ALLOWED)
            off = await tool("browser_launch")(block_ads=False, **SWITCH)
            status = json.loads(await tool("server_status")())["block_ads"]
            alive = await tool("evaluate")("document.querySelectorAll('iframe').length")
            return off, status, alive
        finally:
            await tool("browser_close")()

    off, status, alive = asyncio.run(scenario())
    print("OFF NOTE:", off)
    assert "block_ads is OFF for this browser from now" in off, off
    assert "could not release" not in off, off
    assert "2" in alive, alive
