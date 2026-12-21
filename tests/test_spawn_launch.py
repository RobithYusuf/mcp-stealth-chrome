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
            ("_apply_storage_state", noop),
            ("_commit_navigation", answer(None)), ("_observe_navigation", answer({})),
            ("_load_extensions", answer("")), ("_arm_document_watch", answer((None, lambda: None))),
            ("_first_live_tab", answer(env.tab)), ("_watch_fedcm", noop)):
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


def _fail_at(monkeypatch, step):
    async def broken(*_a, **_kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(server, {"storage_state": "_apply_storage_state", "first_page": "_first_live_tab"}[step],
                        broken)


@pytest.mark.parametrize("step", ["storage_state", "first_page"])
@pytest.mark.parametrize("report,says", [({"stopped": True, "verified": True}, None),
                                         ({"still_alive": [4242], "stopped": True}, "PID(s) [4242] still running")])
def test_a_failed_spawn_ends_its_browser_and_says_when_it_could_not(spawn, monkeypatch, step, report, says):
    ended = []

    async def dead(browser, profile):
        ended.append(browser)
        return report

    monkeypatch.setattr(server, "_ensure_browser_dead", dead)
    _fail_at(monkeypatch, step)
    ok, text = asyncio.run(spawn.run(storage_state_path="state.json"))
    assert not ok and ended == [spawn.browser] and "boom" in text, text
    if says:
        assert "The browser could not be ended" in text and says in text, text
    else:
        assert "could not" not in text, text


@pytest.mark.parametrize("step", ["start", "storage_state", "first_page"])
def test_a_failed_privacy_spawn_names_a_profile_it_could_not_remove(spawn, monkeypatch, tmp_path, step):
    left = tmp_path / "privacy-w"

    async def stays(_path):
        return False

    async def dead(*_a):
        return {"stopped": True, "verified": True}

    async def no_start(_config):
        raise RuntimeError("boom")

    monkeypatch.setattr(server, "_new_privacy_profile", lambda _iid: left)
    monkeypatch.setattr(server, "_remove_privacy_profile", stays)
    monkeypatch.setattr(server, "_ensure_browser_dead", dead)
    if step == "start":
        monkeypatch.setattr(server, "_start_chrome", no_start)
    else:
        _fail_at(monkeypatch, step)
    ok, text = asyncio.run(spawn.run(privacy=True, storage_state_path="state.json"))
    assert not ok and f"The privacy profile could not be removed: {left}" in text, text


def test_a_start_failure_with_a_surviving_chrome_says_so(spawn, monkeypatch):
    async def no_start(_config):
        error = RuntimeError("boom")
        error.reap_report = {"still_alive": [4242]}
        raise error

    monkeypatch.setattr(server, "_start_chrome", no_start)
    ok, text = asyncio.run(spawn.run())
    assert not ok and "PID(s) [4242] survived and are orphaned" in text, text


def test_a_spawned_browsers_tabs_are_watched_for_fedcm(spawn, monkeypatch):
    watched, restored = [], SimpleNamespace(target=SimpleNamespace(target_id="R"))

    async def watch(tab):
        watched.append(tab)

    async def reopen(_iid, _browser, main, *_a):
        return [main, restored], 0, {}, "restored"

    monkeypatch.setattr(server, "_watch_fedcm", watch)
    monkeypatch.setattr(server, "_reopen_saved_tabs", reopen)
    monkeypatch.setattr(server, "_target_key", lambda t: str(id(t)))
    ok, text = asyncio.run(spawn.run(restore_tabs=True))
    assert ok, text
    assert spawn.tab in watched and restored in watched


def test_browser_launch_opens_the_last_used_sub_profile_of_its_own_profile(spawn, monkeypatch, tmp_path):
    """Without --profile-directory Chrome shows its profile picker, a window with no tab."""
    folder = tmp_path / "data" / "profile"
    (folder / "Profile 2").mkdir(parents=True)
    (folder / "Local State").write_text('{"profile": {"last_used": "Profile 2"}}')
    seen = []

    async def stop_here(config):
        seen.append(list(config.browser_args))
        raise RuntimeError("STOP")

    monkeypatch.setattr(server, "_start_chrome", stop_here)
    monkeypatch.setattr(server, "_resolve_launch_profile", lambda *_a, **_kw: (folder, {}))
    monkeypatch.setattr(server, "_kept_candidates", lambda *_a: [])
    monkeypatch.setattr(server.launch_lock._keep_alive, "record_dir", lambda: tmp_path / "locks")
    (tmp_path / "locks").mkdir()
    fn = server.mcp._tool_manager._tools["browser_launch"].fn
    try:
        text = asyncio.run(fn(headless=True, auto_verify=False))
    finally:
        server.BrowserState.reset()
    assert seen and "--profile-directory=Profile 2" in seen[0], text
