"""A pause of the whole process (a C call holding the GIL) is not a stalled component.

The first `import cv2` from freshly installed files held every Python thread for 3.7 s, and the worker
identity watchdog took that for a dead connection and turned the identity off (record_start right after
an update, 13 Dec 2026). These hold the GIL in this thread the same way and check what each watchdog says.
"""

import contextlib
import sys
import time

import pytest

from mcp_stealth_chrome import adblock, body_saver, process_pause, worker_identity


@pytest.fixture(autouse=True)
def no_earlier_pause(monkeypatch):
    """A pause from the test before would restart every silence measured here."""
    monkeypatch.setattr(process_pause, "_pause_end", 0.0)


@contextlib.contextmanager
def gil_held(seconds: float):
    """Keep every other Python thread from running for `seconds`, as a long C call does."""
    old = sys.getswitchinterval()
    sys.setswitchinterval(seconds + 5)
    try:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            pass
        yield
    finally:
        sys.setswitchinterval(old)


def _ticking():
    process_pause.ensure_started()
    time.sleep(0.3)  # the ticker has run


def test_a_pause_of_the_whole_process_does_not_count_as_silence():
    _ticking()
    since = time.monotonic()
    with gil_held(1.5):
        # this thread got the GIL back first: the ticker has not seen the pause end yet
        assert process_pause.quiet_for(since) < 0.5
    time.sleep(0.3)
    assert process_pause.quiet_for(since) < 1.0   # counted from the pause's end, which the ticker noted


def test_a_silence_while_the_process_ran_still_counts():
    _ticking()
    assert 3.9 < process_pause.quiet_for(time.monotonic() - 4.0) < 4.5


def test_without_the_ticker_the_plain_elapsed_time_is_returned(monkeypatch):
    monkeypatch.setattr(process_pause, "_thread", None)
    assert 3.9 < process_pause.quiet_for(time.monotonic() - 4.0) < 4.5


def test_the_worker_identity_watchdog_does_not_blame_its_connection_for_a_process_pause():
    _ticking()
    runner = worker_identity._Runner()
    time.sleep(0.3)
    with gil_held(3.5):
        assert runner.problem() is None
    time.sleep(0.5)
    assert runner.problem() is None and runner.usable()


def test_the_adblock_and_body_saver_watchdogs_do_not_either():
    _ticking()
    runners = [adblock._Runner(), body_saver._Runner()]
    time.sleep(0.3)
    with gil_held(3.5):
        assert [r.problem() for r in runners] == [None, None]


def test_a_heartbeat_that_really_stopped_is_still_reported():
    _ticking()
    import threading

    class Stuck:  # a runner whose thread lives and whose loop runs, but whose beat stopped 4 s ago
        thread = threading.current_thread()
        loop = type("L", (), {"is_running": lambda self: True})()
        lock = threading.Lock()
        beat = time.monotonic() - 4.0

    assert "stopped answering for 4." in worker_identity._Runner.problem(Stuck())
    assert "stopped answering for 4." in body_saver._Runner.problem(Stuck())
