"""spawn_browser's launch does what browser_launch's does around the started browser.

Fakes only: no Chrome starts, and every folder is under tmp_path."""
import asyncio
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import cookie_migration, downloads, server, state
from mcp_stealth_chrome.tools import instances


class _Browser:
    def __init__(self):
        self.stopped = False
        self.config = None

    def stop(self):
        self.stopped = True


@pytest.fixture
def spawn(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "PROFILE_DIR", tmp_path / "data" / "profile")
    monkeypatch.setattr(server, "PROFILES_ROOT", tmp_path / "data" / "profiles")
    monkeypatch.setattr(server, "ensure_dirs", lambda: None)
    monkeypatch.setattr(server, "find_chrome_binary", lambda: str(tmp_path / "chrome"))
    monkeypatch.setattr(state, "_PROFILE_AFFINITY", None)
    env = SimpleNamespace(browser=_Browser(), tab=SimpleNamespace(), config=None)

    async def start(config):
        env.config = config
        return env.browser

    async def move(*_a):
        return server._CookieMove(cookie_migration.Plan("none"))

    async def noop(*_a, **_kw):
        return None

    def answer(value):
        async def run(*_a, **_kw):
            return value
        return run

    for name, fake in (
            ("_start_chrome", start), ("_prepare_cookie_move", move), ("_apply_fingerprint_to_tab", noop),
            ("_wait_load_complete", noop), ("_record_tabs_at_launch", noop), ("_give_focus_back", noop),
            ("_commit_navigation", answer(None)), ("_observe_navigation", answer({})),
            ("_load_extensions", answer("")), ("_arm_document_watch", answer((None, lambda: None))),
            ("_first_live_tab", answer(env.tab))):
        monkeypatch.setattr(server, name, fake)
    monkeypatch.setattr(server, "_mark_allow_origins", lambda *_a: None)
    monkeypatch.setattr(server, "_browser_process_pid", lambda _b: None)
    monkeypatch.setattr(server, "_keep_alive_decision", lambda *_a: (False, ""))
    monkeypatch.setattr(server, "_allow_origins_note", lambda _b: "")
    monkeypatch.setattr(server.presence, "attach", answer(""))
    monkeypatch.setattr(server.worker_identity, "attach", answer(""))
    monkeypatch.setattr(downloads, "attach", answer(""))

    def run(**kw):
        args = dict(instance_id="w", url="about:blank", headless=True, proxy=None, user_agent=None,
                    window_width=800, window_height=600, persistent=False, lang="en-US", extra_args=None,
                    storage_state_path=None, idle_timeout=0)
        args.update(kw)
        return instances._launch_browser_instance(**args)

    env.run = run
    yield env
    server.BrowserState.instances.pop("w", None)


def test_a_spawned_browser_has_its_downloads_tracked(spawn, monkeypatch):
    seen = []

    async def attach(browser, instance_id, headless):
        seen.append((browser, instance_id, headless))
        return " [downloads: sentinel]"

    monkeypatch.setattr(downloads, "attach", attach)
    ok, text = asyncio.run(spawn.run())
    assert ok and "[downloads: sentinel]" in text, text
    assert seen == [(spawn.browser, "w", True)]


@pytest.mark.parametrize("persons,opened_by,attached", [(False, None, True), (True, None, False),
                                                       (False, "launcher", False)])
def test_a_reattached_spawn_tracks_downloads_as_browser_launch_does(
        spawn, monkeypatch, tmp_path, persons, opened_by, attached):
    browser, seen = _Browser(), []

    async def reattach(*_a, **_kw):
        return browser, [SimpleNamespace(target=SimpleNamespace(target_id="T"))], 0, {}, "reattached", ""

    async def attach(*a):
        seen.append(a)
        return " [downloads: sentinel]"

    async def nothing(*_a, **_kw):
        return ""

    monkeypatch.setattr(server, "_reattach_kept", reattach)
    monkeypatch.setattr(server, "_persons_browser", lambda _b: persons)
    monkeypatch.setattr(server, "_ensure_idle_reaper_running", lambda: None)
    monkeypatch.setattr(server.worker_identity, "ensure", nothing)
    monkeypatch.setattr(downloads, "attach", attach)
    verdict = {"record": {"headless": True, "opened_by": opened_by}}
    ok, text = asyncio.run(instances._spawn_by_reattach(
        "w", tmp_path / "kept", verdict, url="about:blank", keep_alive=None, ignored=[], idle_timeout=0,
        desc=""))
    assert ok
    assert bool(seen) is attached
    assert ("[downloads: sentinel]" if attached else "[downloads: tracking unavailable") in text, text


@pytest.mark.parametrize("step", ["_load_extensions", "_first_live_tab", "presence", "_reopen_saved_tabs"])
def test_a_spawn_cancelled_after_chrome_started_leaves_no_browser(spawn, monkeypatch, step):
    async def cancelled(*_a, **_kw):
        raise asyncio.CancelledError

    if step == "presence":
        monkeypatch.setattr(server.presence, "attach", cancelled)
    else:
        monkeypatch.setattr(server, step, cancelled)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(spawn.run(restore_tabs=True))
    assert spawn.browser.stopped, "nothing registered it, so nothing else would ever end it"
    assert "w" not in server.BrowserState.instances
