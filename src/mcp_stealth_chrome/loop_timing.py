"""How long each step of a repeat_until took, round by round, and whether it slowed down.

A loop that follows a page in real time (a rhythm game) got slower from 20 to 489 ms a step while another
program loaded the computer, and nothing in the result said so: the loop only missed more notes.
"""
from __future__ import annotations

from statistics import median
from typing import Any

MAX_STEPS = 10              # inner steps named in a report
MIN_ROUNDS = 12             # fewer rounds than this are not compared
SLOWER = 2.0                # the last quarter's median against the first quarter's
SLOWER_MS = 20.0            # and at least this much


class LoopTiming:
    """The steps of one repeat_until body. `add` is called with each tool step that ran."""

    def __init__(self) -> None:
        self.steps: dict[str, tuple[str, list[float]]] = {}
        self.gaps: list[float] = []

    def add(self, where: str, tool: str, ms: float, gap_ms: float | None) -> None:
        self.steps.setdefault(where, (tool, []))[1].append(ms)
        if gap_ms is not None:
            self.gaps.append(gap_ms)

    def report(self) -> dict[str, Any]:
        """{} for a loop of one round, which has nothing to compare."""
        if not any(len(times) > 1 for _tool, times in self.steps.values()):
            return {}
        rows, slowed = [], []
        for where, (tool, times) in self.steps.items():
            rows.append({"step": where, "tool": tool, "median_ms": round(median(times), 1),
                         "longest_ms": round(max(times), 1)})
            if len(times) < MIN_ROUNDS:
                continue
            quarter = len(times) // 4
            first, last = median(times[:quarter]), median(times[-quarter:])
            if last >= first * SLOWER and last - first >= SLOWER_MS:
                slowed.append(f"step {where} ({tool}) took {first:.0f} ms in the first {quarter} rounds and "
                              f"{last:.0f} ms in the last {quarter} (medians)")
        out: dict[str, Any] = {"step_ms": rows[:MAX_STEPS]}
        if len(rows) > MAX_STEPS:
            out["step_ms_not_shown"] = len(rows) - MAX_STEPS
        if self.gaps:
            out["between_steps_ms"] = {"median": round(median(self.gaps), 1), "longest": round(max(self.gaps), 1)}
        if slowed:
            out["slowed"] = "; ".join(slowed[:MAX_STEPS])
        return out
