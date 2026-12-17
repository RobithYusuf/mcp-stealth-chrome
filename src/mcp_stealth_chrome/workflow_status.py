"""What a client can ask about a workflow_run: where it is, what it did, how it ended.

A client moves a long call to the background and then has no view of it, and cancelling it (MCP's
notifications/cancelled) never says where the run stopped. The engine (workflow.py) reports into a
RunStatus as it goes, and the workflow_status tool reads them. Free of browser imports: it holds
plain data, the tool adds what is held down at the moment it is asked.

Measured on stdio (not assumed): another tool call is answered while workflow_run is in flight
(server_status 0.28 s, get_url 0.06 s in the same run), so the status is a tool and needs no file.
A cancellation stops the run at the step in flight (the CancelledError ends that step's await), and
the client gets "Request cancelled" and nothing else: the steps done, the step cut off and what stays
held are known only here.
"""
from __future__ import annotations

import re
import secrets
import time
from collections import OrderedDict
from typing import Any, Optional

MAX_KEPT = 30          # runs remembered; a run still going is never dropped
LINE_CHARS = 200       # the last step's result line
RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")

STATES = ("running", "finished", "failed", "paused", "stopped", "cancelled", "errored")


class RunStatus:
    """One run. Written by the engine on its event loop, read by workflow_status on the same loop."""

    __slots__ = ("run_id", "session", "total", "start_at", "started_wall", "t0", "ended", "state",
                 "current", "executed", "ok", "failed", "ignored", "last", "stop_requested", "outcome",
                 "cut_off")

    def __init__(self, run_id: str, session: str, total: int, start_at: Any):
        self.run_id = run_id
        self.session = session
        self.total = total
        self.start_at = str(start_at)
        self.started_wall = time.time()
        self.t0 = time.monotonic()
        self.ended: Optional[float] = None
        self.state = "running"
        self.current: Optional[dict] = None     # the step in flight: path, tool, label, since
        self.executed = 0                       # tool steps that finished, whatever their result
        self.ok = 0
        self.failed = 0
        self.ignored = 0                        # failed but continue_on_error
        self.last: Optional[dict] = None
        self.stop_requested: Optional[str] = None   # the reason, once workflow_status(stop=True) asked
        self.outcome: dict = {}                 # what the run says of its end (failed_at, paused_at, ...)
        self.cut_off: Optional[dict] = None     # the step a cancellation interrupted

    # -- written by the engine, once per step: attribute stores and one short slice --------------
    def begin(self, path: str, tool: Any, label: Any) -> None:
        self.current = {"path": path, "tool": tool if isinstance(tool, str) else None,
                        "label": label or "", "since": time.monotonic()}

    def note(self, entry: dict) -> None:
        """A tool step's entry, as the engine records it."""
        self.current = None
        self.executed += 1
        if entry.get("ok"):
            self.ok += 1
        elif entry.get("ignored"):
            self.ignored += 1
        elif not entry.get("paused"):
            self.failed += 1
        text = entry.get("result") if entry.get("result") is not None else entry.get("error")
        text = "" if text is None else str(text)
        self.last = {"path": str(entry.get("index")), "tool": entry.get("tool"), "ok": bool(entry.get("ok")),
                     "ms": entry.get("ms"),
                     "result": text if len(text) <= LINE_CHARS else text[:LINE_CHARS] + f" ... [+{len(text) - LINE_CHARS} chars]"}

    def finish(self, state: str, **outcome: Any) -> None:
        if self.ended is not None:
            return
        self.ended = time.monotonic()
        self.state = state
        self.outcome = {k: v for k, v in outcome.items() if v is not None}
        if state == "cancelled":
            self.cut_off = self.current
        self.current = None

    # -- read -----------------------------------------------------------------------------
    def elapsed(self) -> float:
        return (self.ended if self.ended is not None else time.monotonic()) - self.t0

    def as_dict(self, detail: bool = True) -> dict:
        out: dict[str, Any] = {
            "run_id": self.run_id,
            "state": self.state,
            "elapsed_s": round(self.elapsed(), 1),
            "started": time.strftime("%H:%M:%S", time.localtime(self.started_wall)),
            "steps": {"executed": self.executed, "ok": self.ok, "failed": self.failed, "ignored": self.ignored,
                      "top_level_in_run": self.total, "started_at": self.start_at},
        }
        if self.current is not None:
            out["running_step"] = {"path": self.current["path"], "tool": self.current["tool"],
                                   "label": self.current["label"],
                                   "for_s": round(time.monotonic() - self.current["since"], 1)}
        if self.last is not None:
            out["last_step"] = self.last
        if self.stop_requested:
            out["stop_requested"] = self.stop_requested
        if self.cut_off is not None:
            out["cut_off_step"] = {"path": self.cut_off["path"], "tool": self.cut_off["tool"],
                                   "label": self.cut_off["label"]}
        if detail and self.outcome:
            out["outcome"] = self.outcome
        return out


_RUNS: "OrderedDict[str, RunStatus]" = OrderedDict()


def new_id() -> str:
    while True:
        run_id = "wf-" + secrets.token_hex(3)
        if run_id not in _RUNS:
            return run_id


def start(run_id: Optional[str], session: str, total: int, start_at: Any) -> RunStatus:
    """A new run's status. ValueError says why an id is refused; nothing is recorded then."""
    if run_id is None:
        run_id = new_id()
    elif not isinstance(run_id, str) or not RUN_ID.match(run_id):
        raise ValueError(f"run_id must be 1 to 40 letters, digits, dot, dash or underscore, starting with a "
                         f"letter or digit, got {run_id!r}")
    else:
        old = _RUNS.get(run_id)
        if old is not None and old.state == "running":
            raise ValueError(f"run_id {run_id!r} belongs to a run that is still going; choose another id or "
                             f"stop it first (workflow_status(run_id={run_id!r}, stop=True))")
        if old is not None and old.session != session:
            raise ValueError(f"run_id {run_id!r} is taken by a run of another session; choose another id")
    status = RunStatus(run_id, session, total, start_at)
    _RUNS.pop(run_id, None)
    _RUNS[run_id] = status
    while len(_RUNS) > MAX_KEPT:
        victim = next((k for k, v in _RUNS.items() if v.state != "running"), None)
        if victim is None:
            break
        _RUNS.pop(victim)
    return status


def get(session: str, run_id: str) -> Optional[RunStatus]:
    found = _RUNS.get(run_id)
    return found if found is not None and found.session == session else None


def runs_of(session: str) -> list[RunStatus]:
    """This session's runs, the ones still going first, then the newest."""
    mine = [r for r in _RUNS.values() if r.session == session]
    mine.reverse()
    return sorted(mine, key=lambda r: r.state != "running")


def forget_all() -> None:
    _RUNS.clear()
