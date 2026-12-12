"""Browser.close reaches Chrome on both nodriver designs.

Up to 0.48 a Browser holds its websocket in `.connection`. From 0.50 the Browser is a Connection
itself and `.connection` stays None, so asking only `.connection` never sent Browser.close on 0.50:
a launched Chrome was ended by stop()'s SIGTERM before writing its cookie store (0 rows), and a
reattached keep_alive Chrome was signalled directly ("CDP stop did not end the process").
"""
import asyncio
import sys
import types

import pytest

from mcp_stealth_chrome import server


class _Sent(list):
    async def send(self, call):
        self.append(next(call)["method"])
        return None


def _browser_048(closed=False):
    connection = _Sent()
    connection.closed = closed
    return types.SimpleNamespace(connection=connection), connection


class _Browser050(_Sent):
    """nodriver 0.50: the Browser is a Connection; .connection is an attribute left at None."""

    def __init__(self, close_code=None, socket=True):
        super().__init__()
        self.connection = None
        self.socket = types.SimpleNamespace(close_code=close_code) if socket else None


def test_browser_close_is_sent_on_nodriver_050():
    browser = _Browser050()
    assert asyncio.run(server._request_browser_close(browser)) is True
    assert browser == ["Browser.close"]


def test_browser_close_is_sent_on_nodriver_050_before_any_socket_was_opened():
    # send() opens the socket itself on 0.50.
    browser = _Browser050(socket=False)
    assert asyncio.run(server._request_browser_close(browser)) is True
    assert browser == ["Browser.close"]


def test_browser_close_is_sent_on_nodriver_048():
    browser, connection = _browser_048()
    assert asyncio.run(server._request_browser_close(browser)) is True
    assert connection == ["Browser.close"]


def test_a_dropped_socket_is_not_asked():
    browser = _Browser050(close_code=1006)
    assert asyncio.run(server._request_browser_close(browser)) is False
    assert browser == []
    old, connection = _browser_048(closed=True)
    assert asyncio.run(server._request_browser_close(old)) is False
    assert connection == []


def test_a_reply_lost_as_chrome_closes_its_socket_counts_as_asked():
    class Dropping(_Browser050):
        async def send(self, call):
            self.append(next(call)["method"])
            self.socket.close_code = 1006
            raise ConnectionError("Connection closed")

    browser = Dropping()
    assert asyncio.run(server._request_browser_close(browser)) is True


def test_a_failed_send_on_a_live_socket_is_not_asked():
    class Refusing(_Browser050):
        async def send(self, call):
            raise RuntimeError("refused")

    assert asyncio.run(server._request_browser_close(Refusing())) is False


@pytest.mark.parametrize("lifetime,survives", [(0.6, False), (float("inf"), True)])
def test_failed_start_waits_for_an_exiting_process(monkeypatch, lifetime, survives):
    # An exiting child can still occupy its PID after its command line is unreadable.
    # Advance virtual time only while the reaper yields. No real process is probed or signalled.
    elapsed = 0.0

    async def sleep(delay):
        nonlocal elapsed
        elapsed += delay
        assert elapsed < 10, "the reaper did not bound its wait"

    class Exiting:
        config = object()
        _process_pid = 12345

        def stop(self):
            pass

    child = Exiting()
    monkeypatch.setattr(server.nodriver.core.util, "get_registered_instances", lambda: {child})
    monkeypatch.setattr(server.quit_watch, "pid_start", lambda *_: None)
    monkeypatch.setattr(server, "_identify", lambda *_: "unknown")
    monkeypatch.setattr(server, "_process_exists", lambda pid: elapsed < lifetime)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    report = asyncio.run(server._reap_failed_start(child.config))
    assert report["still_alive"] == ([child._process_pid] if survives else [])
    assert report["verified"] is not survives
    assert not report["killed"]


def test_an_exit_during_signal_verification_is_not_reported_alive(monkeypatch):
    class Browser:
        _process_pid = 12345
        config = types.SimpleNamespace(user_data_dir="/test-profile")

        def stop(self):
            pass

    alive = True
    signalled = False

    def signal_verified(*_args):
        nonlocal alive, signalled
        if signalled:
            alive = False  # gone between the liveness check and signal verification
            return False
        signalled = True
        return True

    async def no_wait(_):
        pass

    monkeypatch.setattr(server, "_identify", lambda *_: "same")
    monkeypatch.setattr(server.quit_watch, "pid_start", lambda *_: None)
    monkeypatch.setattr(server, "_descendant_pids", lambda *_: [])
    monkeypatch.setattr(server, "_process_exists", lambda pid: alive)
    monkeypatch.setattr(server, "_signal_verified", signal_verified)
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    report = asyncio.run(server._ensure_browser_dead(Browser()))
    assert report["verified"] and not report["still_alive"], report


@pytest.mark.skipif(sys.platform == "win32", reason=(
    "server._ensure_browser_dead signals a helper on Windows by its command line alone (no start "
    "times there), so it is never 'unsignalled' as this POSIX case needs; "
    "test_a_helper_naming_the_profile_is_signalled_on_windows covers that side"))
@pytest.mark.parametrize("ends_after", [10, None])
def test_an_unsignalled_helper_is_given_time_to_end_before_it_is_called_a_survivor(monkeypatch, ends_after):
    """A helper found mid-exit cannot be identified, so it is not signalled; checked at once it
    was reported still running though `ps` no longer listed it a moment later (slow_start E2E,
    2 runs in 6). One that really stays is still reported."""
    class Browser:
        _process_pid = 12345
        config = types.SimpleNamespace(user_data_dir="/test-profile")

        def stop(self):
            pass

    helper_checks = 0
    main_alive = True

    def exists(pid):
        nonlocal helper_checks
        if pid == 12345:
            return main_alive
        helper_checks += 1
        return ends_after is None or helper_checks <= ends_after

    def signal_verified(target, *_args):
        nonlocal main_alive
        main_alive = False
        return True

    async def no_wait(_):
        pass

    monkeypatch.setattr(server, "_identify", lambda *_: "same")
    monkeypatch.setattr(server.quit_watch, "pid_start", lambda *_: None)
    monkeypatch.setattr(server, "_descendant_pids", lambda *_: [222])
    monkeypatch.setattr(server._keep_alive._watcher, "process_starts", lambda *_: {})
    monkeypatch.setattr(server, "_process_exists", exists)
    monkeypatch.setattr(server, "_signal_verified", signal_verified)
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    report = asyncio.run(server._ensure_browser_dead(Browser()))
    assert report["killed"] == [12345], report
    if ends_after is None:
        assert report["still_alive"] == [222] and not report["verified"], report
    else:
        assert not report["still_alive"] and report["verified"], report


def test_a_helper_naming_the_profile_is_signalled_on_windows(monkeypatch):
    """Windows has no process start time, so a helper is identified by a command line that names the
    browser's profile (server._ensure_browser_dead): it is signalled, not left as 'unidentified'."""
    monkeypatch.setattr(sys, "platform", "win32")

    class Browser:
        _process_pid = 12345
        config = types.SimpleNamespace(user_data_dir="/test-profile")

        def stop(self):
            pass

    dead: set[int] = set()
    asked = []

    def signal_verified(target, _sig, _start, matches):
        asked.append((target, matches("chrome.exe --user-data-dir=/test-profile --type=gpu"),
                      matches("chrome.exe --user-data-dir=/other-profile")))
        dead.add(target)
        return True

    async def no_wait(_):
        pass

    monkeypatch.setattr(server, "_identify", lambda *_: "same")
    monkeypatch.setattr(server.quit_watch, "pid_start", lambda *_: None)
    monkeypatch.setattr(server, "_descendant_pids", lambda *_: [222])
    monkeypatch.setattr(server._keep_alive._watcher, "process_starts", lambda *_: {})
    monkeypatch.setattr(server, "_process_exists", lambda pid: pid not in dead)
    monkeypatch.setattr(server, "_signal_verified", signal_verified)
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    report = asyncio.run(server._ensure_browser_dead(Browser()))
    assert report["killed"] == [12345, 222] and not report["still_alive"] and report["verified"], report
    # The helper is signalled only on a command line naming this browser's profile.
    assert (222, True, False) in asked, asked
