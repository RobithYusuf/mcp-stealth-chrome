"""Declarative step engine behind workflow_run: variables, if, foreach, resume.

No expression language and no eval. A condition is a small dict of named operators
and a reference is a dotted path, so a workflow can only do what its allowlisted
tools can do. Kept free of browser and MCP imports so it is testable by itself.
"""
from __future__ import annotations

import asyncio
import json
import math
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from .antibot import PAUSE_PREFIX, PAUSED, details as pause_details
from .loop_timing import LoopTiming

BRANCHES_VAR = "__branches__"
MAX_EXECUTED_STEPS = 2000
MAX_FOREACH_ITEMS = 1000
# repeat_until: rounds and seconds when the step names none, and the most it may name. 100 rounds
# covers a game-sized loop; 60 s is a long wait inside one tool call. The caps: 1000 rounds equals
# MAX_FOREACH_ITEMS (the executed-step cap of 2000 stops a loop of two or more steps sooner), and
# 600 s: a song-length loop (neal.fun's Din Don Dan runs about 2.5 minutes) must fit one loop, though
# the whole workflow is one MCP call that a client may abandon after its own limit (the loop's
# progress is in workflow_status). A loop with neither set still stops at the defaults.
REPEAT_DEFAULT_ITERATIONS = 100
REPEAT_MAX_ITERATIONS = 1000
REPEAT_DEFAULT_SECONDS = 60.0
REPEAT_MAX_SECONDS = 600.0
# Tools that skip their page check inside a repeat_until body unless the step names verify.
LOOP_UNVERIFIED_TOOLS = ("press_key", "wait_and_click")
CHECKED_HINT_CALLS = 5  # checked calls in one run before the result points at their cost
CHECKED_HINT_MS = 2000
UNVERIFIED_IN_LOOP = "; not verified: inside repeat_until (verify=True checks it)"
MAX_REPORTED_ENTRIES = 200
# Failed or ignored steps past MAX_REPORTED_ENTRIES that a shorter report still shows, as many as
# failed_paths lists: past the cap their entries are otherwise gone.
MAX_LATE_FAILURES = 100
RESULT_PREVIEW = 500
# The most min_gap_ms a run may ask for between two tool steps.
MIN_GAP_MAX_MS = 5000
# failures mode, run without a failure: the save_as values it still returns, each at most
# SAVED_VAR_CHARS characters of JSON, all together at most SAVED_TOTAL_CHARS.
SAVED_ONCE_CHARS = 200  # a saved value at least this long is named, not repeated (_name_saved)
SAVED_VAR_CHARS = 2000
SAVED_TOTAL_CHARS = 10000
# How far back from RESULT_PREVIEW a cut looks for a line break or ", " to end on.
PREVIEW_BREAK_WINDOW = 80
CUT_MARK = " ... [+{left} chars; the whole result is retained in vars or a private export file when the step has save_as]"
VAR_LARGE_THRESHOLD = 200_000
VAR_INLINE_LIMIT = 1_000_000
# A finished run's report keeps at most this many characters of vars: a client refuses a result of 0.4 MB,
# and gs[] from a loop was 0.4 to 3.4 MB. Past it the largest values are exported or cut, named, never silently.
REPORT_MAX_CHARS = 300_000

# How much of a run the report shows. "full" is the report as it always was; the others are
# made from it by _shorten and show nothing it does not, except a last step past the entry cap.
# What a step that succeeded can say that no shorter report may drop: scroll_track.drift's sentence, the
# animation a refused button answers with (server._animation_note), a drag begun beside the canvas, a picture that
# moved the page.
CAUTION_MARKS = ("the page SCROLLED since", "an animation started on", "BEGAN OUTSIDE the page's canvas",
                 "the capture MOVED the page")
MAX_CAUTIONS = 10
# An action the page did not react to is an ok step with nothing done: a drag that did not land, a dead button. Its
# own list, counted per tool, so that a loop of keys never pushes out one of the sentences above.
NO_CHANGE_MARKS = ("NO page change detected", "NO meaningful page change detected")
MAX_NO_CHANGE = 6
# A loop that presses one animated button 200 times says the same sentence 200 times: the first ones are enough.
MAX_SAME_CAUTION = 3
OUTPUT_MODES = ("summary", "failures", "full")
# Steps whose result is what the caller came for. A summary keeps their result without save_as:
# "navigate, then read" is usually written without one, and dropping the read would lose it unsaid.
READERS = ("get_text", "get_attribute", "get_url", "get_links", "get_html", "query_selector_all",
           "extract_table", "extract_structured", "browser_snapshot", "describe_page", "search_page",
           "detect_content_pattern", "evaluate", "site_search")
# The README's "Reading the page" inventory is the other side of the workflow surface
# contract. Keep it here so a new reader cannot be documented without deciding whether a
# workflow step can run it. Every entry is currently safe to allow; an intentionally excluded
# reader belongs in READER_EXCLUSIONS with a reason rather than silently drifting out.
README_READING_TOOLS = (
    "browser_snapshot", "accessibility_snapshot", "describe_page", "form_introspect",
    "get_text", "get_html", "get_attribute", "get_links", "inspect_element",
    "query_selector_all", "search_page", "extract_table", "extract_structured",
    "detect_content_pattern", "scrape_page", "list_frames", "frame_evaluate",
)
READER_EXCLUSIONS: dict[str, str] = {}
# The longest one sleep step may pause. The whole workflow is one MCP call, and a client stops
# waiting for a call after its own time limit, so a long wait belongs between calls.
SLEEP_CAP_SECONDS = 300
# The sleep step is not an MCP tool, so this stands in for the schema its arguments are checked against.
SLEEP_PARAMETERS = {"type": "object", "properties": {
    "seconds": {"type": "number"}, "min": {"type": "number"}, "max": {"type": "number"}}}
_pause = asyncio.sleep  # tests replace it, so no test waits for real

# A reference may hold one level of ${name} inside brackets: ${rows[${i}].x}.
_REF_BODY = r"(?:\[\$\{[^{}]+\}\]|[^{}])+"
_WHOLE_REF = re.compile(rf"^\$\{{({_REF_BODY})\}}$")
_ANY_REF = re.compile(rf"\$\{{({_REF_BODY})\}}")
_DEEP_NESTING = re.compile(r"\$\{[^{}]*\$\{")
_INNER_INDEX = re.compile(r"\[\$\{([^{}]+)\}\]")
_SEGMENT = re.compile(r"([^.\[\]]+)|\[(-?\d+)\]")

ExportVars = Callable[[str, Any], dict]
Dispatch = Callable[[str, dict], Awaitable[Any]]
# Awaited before each tool step with (the tool of the step before it in this call, or None, the
# step's own tool): None to go on, a pause (text starting PAUSE_PREFIX) to stop before the step, or
# a warning line the report lists. The anti-bot tripwire is one: a click may send the page to a
# site's verification page, and the next step must not open more pages into it.
Checkpoint = Callable[[Optional[str], str], Awaitable[Optional[str]]]


class WorkflowError(ValueError):
    """A step that cannot run as written. Never reaches the browser."""


def _resolve_indexes(path: str, variables: dict) -> str:
    def _one(match: re.Match) -> str:
        name = match.group(1)
        found = lookup(name, variables)
        whole = (isinstance(found, int) and not isinstance(found, bool)) or (
            isinstance(found, str) and re.fullmatch(r"-?\d+", found.strip()) is not None)
        if not whole:
            raise WorkflowError(
                f"${{{path}}}: the index ${{{name}}} holds {found!r}, not a whole number. Nesting is "
                f"supported as an index only, one level deep: ${{rows[${{i}}].name}}")
        return f"[{int(found)}]"

    resolved = _INNER_INDEX.sub(_one, path)
    if "${" in resolved or "}" in resolved:
        raise WorkflowError(
            f"${{{path}}}: nesting is supported as an index only, one level deep: ${{rows[${{i}}].name}}; "
            f"for anything else save the value first and reference that variable")
    return resolved


def lookup(path: str, variables: dict) -> Any:
    """Resolve `rows[0].name` against the variables. Raises when any part is missing. An index may be
    another reference, one level deep: `rows[${i}].name` reads `i` first, and it must hold a whole
    number. Data only: nothing is evaluated."""
    path = _resolve_indexes(path, variables)
    segments = list(_SEGMENT.finditer(path.strip()))
    if not segments:
        raise WorkflowError(f"empty reference ${{{path}}}")
    head = segments[0].group(1)
    if head is None or head not in variables:
        raise WorkflowError(
            f"unknown variable ${{{path}}}; defined: {sorted(variables) or 'none'}"
        )
    value = variables[head]
    for seg in segments[1:]:
        key, index = seg.group(1), seg.group(2)
        try:
            value = value[int(index)] if index is not None else value[key]
        except (KeyError, IndexError, TypeError) as exc:
            raise WorkflowError(
                f"${{{path}}}: no {key if index is None else f'[{index}]'} in "
                f"{type(value).__name__} value ({type(exc).__name__})"
            ) from None
    return value


_NULL_ADVICE = ('look at the step that saved it, or run this one under an if such as '
                '{"value": "${name}", "truthy": true}')


def refuse_null(raw: Any, args: dict, refused: Optional[Callable[[str], bool]]) -> None:
    """A reference that is null for an argument that takes no null: a text argument wrote it as the word
    "None" and the step counted as a success. An argument whose default is null keeps it: left out."""
    for key, value in args.items():
        if value is None and isinstance(raw, dict) and raw.get(key) is not None and refused and refused(key):
            raise WorkflowError(f"{key}: {raw[key]} is null, and {key} needs a value; nothing was done; {_NULL_ADVICE}")


def interpolate(value: Any, variables: dict) -> Any:
    """Substitute references. A string that is exactly one reference keeps its type."""
    if isinstance(value, str):
        if value.count("${") > 1 and _DEEP_NESTING.search(_INNER_INDEX.sub("", value)):
            raise WorkflowError(
                f"{value[:80]!r}: nesting is supported as an index only, one level deep: "
                f"${{rows[${{i}}].name}}; for anything else save the value first and reference that variable")
        whole = _WHOLE_REF.match(value)
        if whole:
            return lookup(whole.group(1), variables)

        def _text(match: re.Match) -> str:
            found = lookup(match.group(1), variables)
            if found is None:
                raise WorkflowError(f"{match.group(0)} is null, and in the middle of a text it would be written as "
                                    f"the word None; {_NULL_ADVICE}")
            return json.dumps(found, default=str) if isinstance(found, (dict, list)) else str(found)

        return _ANY_REF.sub(_text, value)
    if isinstance(value, dict):
        return {k: interpolate(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, variables) for v in value]
    return value


def _exists(path: Any, variables: dict) -> bool:
    text = str(path).strip()
    whole = _WHOLE_REF.match(text)
    try:
        lookup(whole.group(1) if whole else text, variables)
        return True
    except WorkflowError:
        return False


def _number(value: Any, op: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise WorkflowError(f"{op}: {value!r} is not a number") from None


def _type_name(value: Any) -> str:
    return ("null" if value is None else "boolean" if isinstance(value, bool)
            else "number" if isinstance(value, (int, float)) else "string" if isinstance(value, str)
            else "array" if isinstance(value, list) else "object" if isinstance(value, dict)
            else type(value).__name__)


def _same_item(a: Any, b: Any) -> bool:
    """Strict equality between an array element and the wanted value, except that a number and its
    digits as text are the same (the way coerce_to_schema passes a number to a text parameter):
    1 and "1" match, 1 and "01" or true and 1 do not."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    for num, text in ((a, b), (b, a)):
        if isinstance(num, (int, float)) and isinstance(text, str):
            return str(num) == text
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b


def _equal(a: Any, b: Any) -> bool:
    """equals / not_equals. save_as guesses a type from the tool's text (step_value: "0" becomes 0,
    "true" becomes true), and the caller writing the condition cannot see the guess, so text also
    equals the value that same guess makes of it: 0 and "0", true and "true", [1] and "[1]". "007"
    stays text (it would lose digits), so it is not 7."""
    if a == b:
        return True
    if isinstance(a, str) == isinstance(b, str):
        return False
    text, value = (a, b) if isinstance(a, str) else (b, a)
    guess = step_value(text)
    return isinstance(guess, bool) == isinstance(value, bool) and guess == value


def _contains(value: Any, other: Any, op: str) -> bool:
    """contains / not_contains. An array: one of its elements is the wanted value (_same_item). A
    string: the wanted text, a number as its digits, is inside it. An object: it has the wanted key.
    Any other value (a number, true, null) or wanted value (an array, an object, null) cannot be
    tested, and that is an error naming the type, never a quiet false."""
    if isinstance(value, list):
        return any(_same_item(item, other) for item in value)
    scalar = isinstance(other, (str, int, float)) and not isinstance(other, bool)
    if isinstance(value, (str, dict)):
        if not scalar:
            raise WorkflowError(
                f"{op}: cannot look for {_type_name(other)} {other!r} in a {_type_name(value)}; "
                f"a string or an object takes a string or a number")
        return str(other) in value
    raise WorkflowError(
        f"{op}: cannot test a {_type_name(value)} ({value!r}); contains works on an array "
        f"(an element equals the value), a string (a substring) or an object (a key)")


_CONDITION_EXAMPLE = '{"value": "${n}", "gte": 3}'
_OPERATORS = "equals, not_equals, contains, not_contains, matches, gt, gte, lt, lte, truthy, falsy"


def condition(spec: Any, variables: dict) -> bool:
    """Evaluate a condition dict. An unknown operator is an error, never just false.

    {"value": "${x}", "equals": 3}    equals, not_equals, contains, not_contains,
                                       matches, gt, gte, lt, lte, truthy, falsy
    equals: a value and its text are one (0 and "0", true and "true"): _equal.
    contains: an array has an element equal to the value (1 and "1" are one), a string has the
    substring, an object has the key; another type is an error naming it.
    {"exists": "${x.y}"}               the reference resolves
    {"all": [...]}, {"any": [...]}, {"not": {...}}
    """
    if not isinstance(spec, dict):
        raise WorkflowError(f"condition must be a dict, got {type(spec).__name__}")
    if "all" in spec:
        return all(condition(c, variables) for c in spec["all"])
    if "any" in spec:
        return any(condition(c, variables) for c in spec["any"])
    if "not" in spec:
        return not condition(spec["not"], variables)
    if "exists" in spec:
        return _exists(spec["exists"], variables)
    if "value" not in spec:
        raise WorkflowError(
            f"condition needs 'value' with one operator, or all/any/not/exists; got keys {sorted(spec)}. "
            f"Nothing is evaluated as code: save a number or text with a step's save_as, then test "
            f"${{name}}. Example: {_CONDITION_EXAMPLE}; operators: {_OPERATORS}")
    value = interpolate(spec["value"], variables)
    ops = [k for k in spec if k != "value"]
    if len(ops) != 1:
        raise WorkflowError(
            f"condition needs exactly one operator next to 'value', got {len(ops)} ({sorted(ops)}). "
            f"Example: {_CONDITION_EXAMPLE}; operators: {_OPERATORS}")
    op = ops[0]
    other = interpolate(spec[op], variables)
    if op == "equals":
        return _equal(value, other)
    if op == "not_equals":
        return not _equal(value, other)
    if op == "contains":
        return _contains(value, other, op)
    if op == "not_contains":
        return not _contains(value, other, op)
    if op == "matches":
        return re.search(str(other), str(value)) is not None
    if op in ("gt", "gte", "lt", "lte"):
        left, right = _number(value, op), _number(other, op)
        return {"gt": left > right, "gte": left >= right, "lt": left < right, "lte": left <= right}[op]
    if op == "truthy":
        return bool(value) is bool(other)
    if op == "falsy":
        return (not value) is bool(other)
    raise WorkflowError(f"unknown condition operator {op!r}; operators: {_OPERATORS}. "
                        f"Example: {_CONDITION_EXAMPLE}")


_SAFE_INT = 2 ** 53


def _plain_scalar(text: str, value: Any) -> bool:
    """True when a bare number in a tool's text is the same number written the way a program would
    write it back: no leading zeros, no trailing zeros, nothing past 2^53 (a JS number is a double)
    and no exponent. Anything else ("007", "1.50", a 20-digit id) is text the tool returned and
    stays text, so its digits survive save_as and ${name}."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, int):
        return abs(value) <= _SAFE_INT and str(value) == text
    return repr(value) == text and abs(value) < _SAFE_INT


def step_value(text: str) -> Any:
    """What a tool's text means as data: parsed JSON, a bool/None, or the string. A bare scalar
    is a number only when it round-trips exactly (_plain_scalar); a digit string that would lose
    something as a number stays the string the tool returned. Text that is not JSON is kept as the
    tool returned it, spaces at either end included: evaluate returned "word1 word2 " for a typing
    test and type_text("${rem}") typed it without its last space, gluing the next chunk to it."""
    stripped = text.strip()
    if stripped in ("True", "False"):
        return stripped == "True"
    if stripped == "None":
        return None
    try:
        value = json.loads(stripped)
    except (TypeError, ValueError):
        return text
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value if _plain_scalar(stripped, value) else stripped
    # evaluate("JSON.stringify(rows)") hands back a JSON string holding JSON.
    if isinstance(value, str) and value[:1] in ("[", "{"):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def coerce_to_schema(args: dict, parameters: Optional[dict]) -> dict:
    """A number that reached a text parameter through ${name} becomes its own digits as text, so
    type_text(text="${n}") works when n was saved from "1". Only top-level parameters whose schema
    takes text and no number; every other value is left as it is."""
    props = (parameters or {}).get("properties") or {}
    out = args
    for key, value in args.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        spec = props.get(key)
        if not isinstance(spec, dict):
            continue
        kinds = {spec.get("type")} if "type" in spec else {
            alt.get("type") for alt in spec.get("anyOf", []) if isinstance(alt, dict)}
        kinds.discard("null")
        kinds.discard(None)
        if kinds == {"string"}:
            if out is args:
                out = dict(args)
            out[key] = str(value)
    return out


def parse_start(start_at: Any) -> list[int]:
    """start_at is a top-level index, or a path like "3.2.1" from a failure report."""
    if isinstance(start_at, bool):
        raise WorkflowError("start_at must be an index or a path, not a bool")
    if isinstance(start_at, int):
        if start_at < 0:
            raise WorkflowError(f"start_at must not be negative, got {start_at}")
        return [start_at]
    if isinstance(start_at, (list, tuple)):
        parts = list(start_at)
    else:
        parts = str(start_at).split(".")
    try:
        path = [int(p) for p in parts]
    except (TypeError, ValueError):
        raise WorkflowError(f"start_at path must be dotted integers, got {start_at!r}") from None
    if not path or any(p < 0 for p in path):
        raise WorkflowError(f"start_at path is not valid: {start_at!r}")
    return path


@dataclass
class _Run:
    dispatch: Dispatch
    allowed: Callable[[str], bool]
    stop_on_error: bool
    variables: dict
    no_null: Optional[Callable[[str, str], bool]] = None  # (tool, argument): it takes no null
    entries: list[dict] = field(default_factory=list)
    omitted: int = 0
    executed: int = 0
    failure: Optional[dict] = None
    failed_paths: list[str] = field(default_factory=list)
    # For the shorter reports: every step counted, also past the cap; the steps that stored
    # a value (by index); and the last step, even when it fell past the cap.
    tally: dict[str, dict[str, int]] = field(default_factory=dict)
    saved: set[str] = field(default_factory=set)
    saved_names: list[str] = field(default_factory=list)  # variable names save_as wrote, in order
    # The newest save_as: (the entry's index, how `saved` names the value), for last_result.
    newest_save: Optional[tuple[str, str]] = None
    # Names written through save_as="name[]". They are the values that may be externalized from
    # an oversized successful report; ordinary input vars stay available for a caller's resume.
    collected: set[str] = field(default_factory=set)
    # Summary only: step index -> (list name, item index, parsed value). A later step may
    # replace the list; never point to an item the returned collection no longer holds.
    collected_entries: Optional[dict[str, tuple[str, int, Any]]] = None
    # The same for a plain save_as: variable -> (the entry that wrote it last, the value).
    saved_entries: dict[str, tuple[dict, Any]] = field(default_factory=dict)
    last: Optional[dict] = None
    # Failed or ignored entries past the cap (the first MAX_LATE_FAILURES), and how many more.
    late_failures: list[dict] = field(default_factory=list)
    late_failures_omitted: int = 0
    # The anti-bot tripwire: the checkpoint, the tool of the last step run, the pause that stopped
    # the run (never an ordinary failure, whatever stop_on_error says), and warnings (warn mode).
    checkpoint: Optional[Checkpoint] = None
    previous_tool: Optional[str] = None
    pause: Optional[dict] = None
    warnings: list[dict] = field(default_factory=list)
    # min_gap_ms: at least this long between the end of one tool step and the start of the next.
    min_gap_ms: int = 0
    last_end: Optional[float] = None
    gap_waited_ms: int = 0
    # Set when the executed-step limit stopped the run: a stop by the server, never ignorable.
    step_limit: bool = False
    # What workflow_status can show of this run (workflow_status.RunStatus), or None. And the stop a
    # caller asked for with workflow_status(stop=True): taken before the next tool step.
    progress: Any = None
    stop_asked: bool = False
    # How many enclosing steps (this one included) carry continue_on_error: while above 0 every
    # failure is a counted, ignored one, whatever its cause (a tool, a substitution, an unknown tool,
    # a bad condition, an inner step). in_repeat: how many repeat_until bodies this step is inside.
    forgiving: int = 0
    in_repeat: int = 0
    # press_key / wait_and_click calls that ran with their page check outside a repeat_until, and
    # the time they took: many of them is a run that waited about 1 s a key without saying so.
    checked_calls: int = 0
    checked_ms: int = 0
    # The step times of the innermost repeat_until running now, or None outside one.
    timing: Optional[LoopTiming] = None
    timing_depth: int = 0
    # Steps that succeeded and still said something the caller must not miss (CAUTION_MARKS): the shorter
    # reports do not list such a step, so 8 clicks on a page that had scrolled away read as 8 clean clicks.
    cautions: list[dict] = field(default_factory=list)
    cautions_omitted: int = 0
    caution_seen: dict[str, int] = field(default_factory=dict)
    no_change: dict[str, int] = field(default_factory=dict)     # tool -> steps the page showed no reaction to
    no_change_shown: list[dict] = field(default_factory=list)

    @property
    def stopped(self) -> bool:
        return self.failure is not None or self.pause is not None


def _dotted(path: list[int]) -> str:
    return ".".join(str(p) for p in path)


def _record(run: _Run, entry: dict) -> None:
    if not entry.get("ok") and not entry.get("ignored") and not entry.get("paused") and not entry.get("inner"):
        # Kept apart from the capped list, or a failure past the cap would vanish.
        run.failed_paths.append(str(entry.get("index")))
    if "tool" in entry:  # a step, not the record of a branch taken
        run.last = entry
        if run.progress is not None and (entry.get("ran", True) or entry.get("ok")):
            run.progress.note(entry)
        name = entry["tool"] if isinstance(entry["tool"], str) else "(no tool)"
        kind = ("ok" if entry.get("ok") else "ignored" if entry.get("ignored")
                else "paused" if entry.get("paused") else "failed")
        if kind != "paused" or entry.get("ran"):  # a step stopped before it ran is no step run
            run.tally.setdefault(name, {"ok": 0, "failed": 0, "ignored": 0, "paused": 0})[kind] += 1
    if len(run.entries) < MAX_REPORTED_ENTRIES:
        run.entries.append(entry)
        return
    run.omitted += 1
    if not entry.get("ok"):  # failed or ignored: a shorter report must still show it
        if len(run.late_failures) < MAX_LATE_FAILURES:
            run.late_failures.append(entry)
        else:
            run.late_failures_omitted += 1


def _fail(run: _Run, path: list[int], step: Any, error: str, ms: Optional[int] = None) -> None:
    """Record a failure. Stops the run only under stop_on_error. ms: how long the step ran."""
    _note_failure(run, error)
    entry = {"index": path[0] if len(path) == 1 else _dotted(path),
             "tool": step.get("tool") if isinstance(step, dict) else None,
             "ok": False, "error": error}
    if ms is not None:
        entry["ms"] = ms
    if run.forgiving:  # continue_on_error on this step or on a block around it
        entry["ignored"] = True
    _record(run, entry)
    if run.forgiving:
        return
    if run.stop_on_error and run.failure is None:
        run.failure = {"path": path, "step": step, "error": error}


def _note_failure(run: _Run, message: str) -> None:
    """${last} describes the step that just ran, or a branch on ${last.ok} after a failed
    step reads the success before it."""
    run.variables["last"] = {"ok": False, "value": None, "text": message}


def _preview(text: str) -> str:
    """A step's result as the report shows it. A short one is whole. A longer one ends at the last
    line break or ", " in the final PREVIEW_BREAK_WINDOW characters before RESULT_PREVIEW (else at
    the limit) and says how much it left out: cut at 500 with no mark, mid-key ("redirect_c"), it
    read as the whole result."""
    if len(text) <= RESULT_PREVIEW:
        return text
    head = text[:RESULT_PREVIEW]
    start = RESULT_PREVIEW - PREVIEW_BREAK_WINDOW
    cut = max(head.rfind("\n", start), head.rfind(", ", start))
    if cut < 0:
        cut = RESULT_PREVIEW
    if 0xD800 <= ord(text[cut - 1]) <= 0xDBFF and 0xDC00 <= ord(text[cut]) <= 0xDFFF:
        cut -= 1  # never between the two halves of a surrogate pair: a lone half cannot be encoded
    return text[:cut] + CUT_MARK.format(left=len(text) - cut)


def _stop_at_pause(run: _Run, path: list[int], step: dict, text: str, ran: bool) -> None:
    """Stop the run at a verification page: before this step (ran=False, it runs on resume) or at
    this navigation step, which reached it (ran=True, run again on resume: it opens the page that
    stopped). Named as the pause, never counted as a failure, and no copy of the step's result: the
    report's antibot part says it once."""
    found = pause_details(text)
    found.pop("asked_for", None)  # the step itself says what it asked for
    first = text.splitlines()[0][len("Error: "):] if text.startswith("Error: ") else text
    # One line: where (the query and the rest are in the report's antibot part, once).
    one = (f"{PAUSED} at {found['page'].split('?', 1)[0].split(' [', 1)[0]}"
           if "page" in found else first)
    run.variables["last"] = {"ok": False, "value": None, "text": one}
    entry = {"index": path[0] if len(path) == 1 else _dotted(path), "tool": step.get("tool"),
             "paused": "antibot", "ran": ran}
    if step.get("label"):
        entry["label"] = step["label"]
    _record(run, entry)
    run.pause = {"path": path, "first": first, "details": found}


_WHOLE = object()
_NOTHING = object()


def check_field_paths(fields: Any) -> list[str]:
    """`fields` as a clean list of dotted paths, or WorkflowError."""
    if (not isinstance(fields, list) or not fields
            or any(not isinstance(f, str) or not f.strip() or ".." in f or f.strip(".") != f for f in fields)):
        raise WorkflowError(f"fields must be a non-empty list of dotted paths into the result "
                            f"JSON (for example [\"met\", \"regions.pressed\"]), got {fields!r}")
    return list(fields)


def check_fields(path: list[int], fields: Any) -> list[str]:
    """The `fields` of a tool step as a clean list of dotted paths, or WorkflowError."""
    try:
        return check_field_paths(fields)
    except WorkflowError as exc:
        raise WorkflowError(f"step {_dotted(path)}: {exc}; nothing ran") from None


def _field_tree(fields: list[str]) -> dict:
    tree: dict = {}
    for field_path in fields:
        node = tree
        parts = field_path.split(".")
        for i, part in enumerate(parts):
            if i == len(parts) - 1:
                node.setdefault(part, _WHOLE)
            else:
                nxt = node.get(part)
                if nxt is None or nxt is _WHOLE:
                    nxt = node[part] = {}
                node = nxt
    return tree


def _project(value: Any, tree: Any) -> Any:
    if tree is _WHOLE:
        return value
    if isinstance(value, list):
        kept = [_project(item, tree) for item in value]
        return [item for item in kept if item is not _NOTHING]
    if isinstance(value, dict):
        out = {}
        for key, sub in tree.items():
            if key in value:
                got = _project(value[key], sub)
                if got is not _NOTHING:
                    out[key] = got
        return out
    return _NOTHING


def _has_field(value: Any, parts: list[str]) -> bool:
    if isinstance(value, list):
        return any(_has_field(item, parts) for item in value)
    return isinstance(value, dict) and parts[0] in value and (len(parts) == 1 or _has_field(value[parts[0]], parts[1:]))


def project_fields(value: Any, fields: list[str]) -> tuple[Any, list[str]]:
    """value reduced to the dotted `fields`, and the fields it had nowhere. A path through a list applies
    to every item of it (regions.met on a list of regions keeps each one's met). Every other field is
    dropped. The structure above a kept field stays, so ${name.regions[0].met} still reads it."""
    projected = _project(value, _field_tree(fields))
    missing = [f for f in fields if not _has_field(value, f.split("."))]
    return ({} if projected is _NOTHING else projected), missing


async def _run_tool(run: _Run, step: dict, path: list[int]) -> None:
    tool = step["tool"]
    if not run.allowed(tool):
        _fail(run, path, step, f"unknown or non-allowlisted tool: {tool}")
        return
    if run.executed >= MAX_EXECUTED_STEPS:
        _stop_at_step_limit(run, path, step)
        return
    if run.progress is not None and run.progress.stop_requested:
        _stop_at_request(run, path, step)
        return
    if run.checkpoint is not None and isinstance(tool, str):
        said = await run.checkpoint(run.previous_tool, tool)
        if said and said.startswith(PAUSE_PREFIX):
            _stop_at_pause(run, path, step, said, ran=False)
            return
        if said and said.startswith("Error:"):
            _fail(run, path, step, said)
            return
        if said and len(run.warnings) < MAX_LATE_FAILURES:
            run.warnings.append({"before": path[0] if len(path) == 1 else _dotted(path),
                                 "warning": said})
    run.executed += 1
    try:
        args = interpolate(step.get("args") or {}, run.variables)
        if not isinstance(args, dict):
            raise WorkflowError(f"args must be a dict, got {type(args).__name__}")
        refuse_null(step.get("args"), args, run.no_null and (lambda key: run.no_null(tool, key)))
    except WorkflowError as exc:
        _fail(run, path, step, str(exc))
        return
    if run.min_gap_ms and run.last_end is not None:
        wait = run.min_gap_ms / 1000 - (time.monotonic() - run.last_end)
        if wait > 0:
            await _pause(wait)
            run.gap_waited_ms += round(wait * 1000)
    unverified = False
    if run.in_repeat and tool in LOOP_UNVERIFIED_TOOLS and "verify" not in args:
        # Checking a key press costs 100 ms where the page reacts and 1 s where it does not (measured), and
        # wait_and_click's check about 90 ms, too slow for a loop that follows the page in real time. The
        # reply says it was not checked.
        args = {**args, "verify": False}
        unverified = True
    began = time.monotonic()
    waited_from = run.last_end
    if run.progress is not None:
        run.progress.begin(_dotted(path), tool, step.get("label", ""))
    try:
        text = str(await run.dispatch(tool, args))
    except Exception as exc:
        run.previous_tool = tool
        _fail(run, path, step, str(exc) or type(exc).__name__, ms=round((time.monotonic() - began) * 1000))
        return
    run.last_end = time.monotonic()
    took = round((run.last_end - began) * 1000)  # the tool call alone, not the report building
    if run.timing is not None:
        run.timing.add(_dotted(path[run.timing_depth:]), tool, (run.last_end - began) * 1000,
                       None if waited_from is None else (began - waited_from) * 1000)
    run.previous_tool = tool
    if unverified and not text.startswith("Error:"):
        text += UNVERIFIED_IN_LOOP
    elif tool in LOOP_UNVERIFIED_TOOLS and args.get("verify", True) is not False:
        run.checked_calls += 1
        run.checked_ms += took
    if text.startswith(PAUSE_PREFIX):  # a navigation reached a verification page and said so
        _stop_at_pause(run, path, step, text, ran=True)
        return
    failed = text.startswith("Error:")
    value = step_value(text)
    kept_note: dict[str, Any] = {}
    if step.get("fields") and not failed:
        wanted = check_fields(path, step["fields"])
        if isinstance(value, (dict, list)):
            value, missing = project_fields(value, wanted)
            before_chars = len(text)
            text = json.dumps(value, ensure_ascii=False, default=str)
            kept_note = {"fields": wanted, "result_chars_before_fields": before_chars}
            if missing:
                kept_note["fields_not_found"] = missing
        else:
            kept_note = {"fields": wanted, "fields_not_applied": "the result is text, not JSON, so it is kept whole"}
    save_as = step.get("save_as")
    index = path[0] if len(path) == 1 else _dotted(path)
    if save_as:
        try:
            save_name = str(save_as)
            if save_name.endswith("[]"):
                name = save_name[:-2]
                if not name:
                    raise WorkflowError("save_as '[]' needs a variable name before []")
                existing = run.variables.get(name)
                if existing is None and name not in run.variables:
                    existing = []
                    run.variables[name] = existing
                elif not isinstance(existing, list):
                    raise WorkflowError(
                        f"save_as {save_name!r} requires variable {name!r} to be a list, "
                        f"but it holds {type(existing).__name__}"
                    )
                existing.append(value)
                run.collected.add(name)
                if run.collected_entries is not None:
                    run.collected_entries[str(index)] = (name, len(existing) - 1, value)
            else:
                run.variables[save_name] = value
                run.collected.discard(save_name)
            run.saved.add(str(index))
            written = save_name[:-2] if save_name.endswith("[]") else save_name
            if written and written not in run.saved_names:
                run.saved_names.append(written)
            run.newest_save = (str(index), f"saved.{written}" + ("[-1]" if save_name.endswith("[]") else ""))
        except WorkflowError as exc:
            text = f"Error: {exc}"
            failed = True
            value = step_value(text)
            _note_failure(run, text)
    run.variables["last"] = {"ok": not failed, "value": value, "text": text}
    entry = {"index": index, "tool": tool,
             "label": step.get("label", ""), "ok": not failed, "result": _preview(text), "ms": took}
    entry.update(kept_note)
    if save_as and not failed and not str(save_as).endswith("[]"):
        run.saved_entries[str(save_as)] = (entry, value)
    if failed and run.forgiving:
        entry["ignored"] = True
        _record(run, entry)
        return
    if failed:
        _record(run, entry)
        if run.stop_on_error and run.failure is None:
            run.failure = {"path": path, "step": step, "error": text}
        return
    said = next((text[text.index(mark):][:300] for mark in CAUTION_MARKS if mark in text), "")
    if said:
        if said not in entry["result"]:     # past the preview's end
            entry["caution"] = said
        run.caution_seen[said] = run.caution_seen.get(said, 0) + 1
        if len(run.cautions) < MAX_CAUTIONS and run.caution_seen[said] <= MAX_SAME_CAUTION:
            run.cautions.append(entry)
        else:
            run.cautions_omitted += 1
    elif tool not in READERS and (said := next((text[text.index(m):][:300] for m in NO_CHANGE_MARKS if m in text), "")):
        if not any(m in entry["result"] for m in NO_CHANGE_MARKS):
            entry["caution"] = said
        run.no_change[tool] = run.no_change.get(tool, 0) + 1
        if len(run.no_change_shown) < MAX_NO_CHANGE and run.no_change[tool] <= MAX_SAME_CAUTION:
            run.no_change_shown.append(entry)
    _record(run, entry)


def _stop_at_request(run: _Run, path: list[int], step: dict) -> None:
    """workflow_status(stop=True) asked for a stop and this step has not begun. Stopped like the
    step limit: a stop by the caller, resumable (failed_at, resume_with, whole vars), whatever
    stop_on_error says. The step that was running when it asked had already finished; nothing is let
    go here, as after any other stop."""
    error = (f"workflow stopped before this step because workflow_status(stop=True) asked for it "
             f"({run.progress.stop_requested}); this step and those after it did not run. Resume from "
             f"this step with the vars of this report")
    _note_failure(run, error)
    _record(run, {"index": path[0] if len(path) == 1 else _dotted(path),
                  "tool": step.get("tool"), "ok": False, "error": error, "ran": False})
    run.stop_asked = True
    if run.failure is None:
        run.failure = {"path": path, "step": step, "error": error}


def _stop_at_step_limit(run: _Run, path: list[int], step: dict) -> None:
    """The run has executed MAX_EXECUTED_STEPS tool steps and this one would be the next. Stopped
    like a failure a caller can resume from (failed_at, resume_with, whole vars), whatever
    stop_on_error says: a limit is the server's stop, not a step's result, and a run that went on
    would fail every later step the same way. Nothing is released here: held input stays held, as
    after any other stop, and the reply says what is held."""
    error = (f"workflow stopped at the limit of {MAX_EXECUTED_STEPS} executed steps (every tool step "
             f"that ran counts, once for each round of a foreach or repeat_until); this step and "
             f"those after it did not run. Resume from this step, or split the work into runs of "
             f"fewer steps")
    _note_failure(run, error)
    _record(run, {"index": path[0] if len(path) == 1 else _dotted(path),
                  "tool": step.get("tool"), "ok": False, "error": error, "ran": False})
    run.step_limit = True
    if run.failure is None:
        run.failure = {"path": path, "step": step, "error": error}


async def _run_block(run: _Run, steps: Any, prefix: list[int], resume: list[int]) -> None:
    if not isinstance(steps, list):
        raise WorkflowError(f"steps at {_dotted(prefix) or 'top level'} must be a list")
    start = resume[0] if resume else 0
    if resume and start >= len(steps):
        raise WorkflowError(
            f"start_at points at step {_dotted(prefix + [start])}, but there are only "
            f"{len(steps)} steps at that level"
        )
    for i in range(start, len(steps)):
        if run.stopped:
            return
        step = steps[i]
        path = prefix + [i]
        rest = resume[1:] if resume and i == start else []
        forgive = isinstance(step, dict) and bool(step.get("continue_on_error"))
        run.forgiving += forgive
        try:
            if rest and not (isinstance(step, dict) and ("foreach" in step or "if" in step
                                                                 or "repeat_until" in step)):
                raise WorkflowError(
                    f"start_at goes inside step {_dotted(path)}, which has no inner steps"
                )
            if not isinstance(step, dict):
                _fail(run, path, step, "step must be a dict")
            elif "foreach" in step:
                await _run_foreach(run, step, path, rest)
            elif "repeat_until" in step:
                await _run_repeat(run, step, path, rest)
            elif "if" in step:
                branches = run.variables.setdefault(BRANCHES_VAR, {})
                taken = branches.get(_dotted(path)) if rest else None
                # Resuming inside a branch re-enters the one that ran. Its own failure may
                # have changed what the condition reads, and re-evaluating would then run
                # the other branch at the same index and report success.
                branch = taken or ("then" if condition(step["if"], run.variables) else "else")
                branches[_dotted(path)] = branch
                _record(run, {"index": _dotted(path), "if": branch, "ok": True,
                              "label": step.get("label", "")})
                await _run_block(run, step.get(branch) or [], path, rest)
            elif "tool" in step:
                await _run_tool(run, step, path)
            else:
                _fail(run, path, step, "step must have 'tool', 'if', 'foreach' or 'repeat_until'")
        except (WorkflowError, re.error, TypeError, ValueError, AttributeError, KeyError) as exc:
            # A bad regex or a malformed step, found partway through. Earlier steps have
            # already acted on the page, so their record must not be lost to a raise.
            _fail(run, path, step, f"{type(exc).__name__}: {exc}"
                  if not isinstance(exc, WorkflowError) else str(exc))
        finally:
            run.forgiving -= forgive


# The keys each kind of step reads. Anything else was ignored without a word (on_error, max_rounds and
# timeout_ms on a repeat_until), so a run began with a bound or a policy the caller thought it had set.
_COMMON_KEYS = ("label", "continue_on_error")
STEP_KEYS = {
    "tool": ("tool", "args", "save_as", "fields") + _COMMON_KEYS,
    "foreach": ("foreach", "as", "steps") + _COMMON_KEYS,
    "repeat_until": ("repeat_until", "steps", "max_iterations", "max_seconds", "bound_ok", "check_first",
                     "save_as") + _COMMON_KEYS,
    "if": ("if", "then", "else") + _COMMON_KEYS,
}
_KEY_HINTS = {
    "on_error": "continue_on_error: true keeps going after this step fails",
    "max_rounds": "max_iterations is the round bound of a repeat_until",
    "max_iterations": "max_iterations belongs to repeat_until",
    "timeout_ms": "max_seconds is the time bound of a repeat_until, in seconds (up to 600)",
    "timeout": "max_seconds is the time bound of a repeat_until, in seconds (up to 600)",
    "max_ms": "max_seconds is the time bound of a repeat_until, in seconds (up to 600)",
    "arguments": "a tool step's parameters go under args",
    "params": "a tool step's parameters go under args",
    "name": "a tool step names its tool under tool",
    "continue_on_failure": "continue_on_error: true keeps going after this step fails",
    "ignore_errors": "continue_on_error: true keeps going after this step fails",
}


def _kind(step: dict) -> Optional[str]:
    for kind in ("foreach", "repeat_until", "if", "tool"):  # the order _run_block reads them in
        if kind in step:
            return kind
    return None


def check_step_keys(steps: Any, prefix: Optional[list[int]] = None) -> None:
    """Refuse a step key the engine does not read, before anything runs, naming the keys that kind of
    step takes. Looks inside foreach, repeat_until and if. A step that is no dict, or has no kind, is
    left to the run, which reports it with its position."""
    if not isinstance(steps, list):
        return
    prefix = prefix or []
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        path = prefix + [i]
        kind = _kind(step)
        if kind is None:
            continue
        valid = STEP_KEYS[kind]
        unknown = [k for k in step if k not in valid]
        if unknown:
            hints = "; ".join(_KEY_HINTS[k] for k in unknown if k in _KEY_HINTS)
            raise WorkflowError(
                f"step {_dotted(path)} ({kind}) has "
                f"{'a key' if len(unknown) == 1 else 'keys'} it does not read: {', '.join(map(repr, unknown))}. "
                f"A {kind} step takes: {', '.join(valid)}" + (f". {hints}" if hints else "") + "; nothing ran")
        if kind == "tool" and "fields" in step:
            check_fields(path, step["fields"])
        for inner in ("steps", "then", "else"):
            if inner in valid:
                check_step_keys(step.get(inner), path)


def check_tool_steps(steps: Any, allowed: Callable[[str], bool],
                     args_error: Callable[[str, dict], Optional[str]], prefix: Optional[list[int]] = None,
                     found: Optional[list[str]] = None,
                     values_error: Optional[Callable[[str, dict], Optional[str]]] = None,
                     missing_error: Optional[Callable[[str, dict], Optional[str]]] = None) -> list[str]:
    """Every tool step's tool name and argument names, checked before the first step runs, so a typo in
    step 9 does not cost a run its time-critical steps 1 to 8. Looks inside foreach, repeat_until and if.
    Returns one sentence per refused step (empty when all pass). A step whose args hold ${...} is checked by
    the names it has: a key that is itself a ${...} is left to the run, and so is a tool name that is.
    values_error, when given, checks the literal values (those with no ${...} in them) against the tool's
    schema the same way, so combine="bogus" is refused with the choices it has.
    missing_error, when given, names the required arguments a step leaves out."""
    found = [] if found is None else found
    if not isinstance(steps, list):
        return found
    prefix = prefix or []
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            continue
        if step.get("continue_on_error"):
            # The caller asked for every failure inside it to be counted and ignored (#46), a refused
            # tool among them: refusing the whole run here would undo that.
            continue
        path = prefix + [i]
        kind = _kind(step)
        if kind == "tool":
            tool = step.get("tool")
            if not isinstance(tool, str) or "${" in tool:
                continue
            if not allowed(tool):
                found.append(f"step {_dotted(path)}: unknown or non-allowlisted tool: {tool}")
                continue
            args = step.get("args")
            if missing_error is not None and (args is None or isinstance(args, dict)) and not any(
                    isinstance(k, str) and "${" in k for k in args or ()):
                said = missing_error(tool, args or {})
                if said:
                    found.append(f"step {_dotted(path)}: {said}")
            if isinstance(args, dict):
                literal = {k: v for k, v in args.items() if not (isinstance(k, str) and "${" in k)}
                said = args_error(tool, literal)
                if said:
                    found.append(f"step {_dotted(path)}: {said.removeprefix('Error: ')}")
                elif values_error is not None:
                    fixed = {k: v for k, v in literal.items() if "${" not in json.dumps(v, default=str)}
                    said = values_error(tool, fixed)
                    if said:
                        found.append(f"step {_dotted(path)}: {said.removeprefix('Error: ')}")
        for inner in ("steps", "then", "else"):
            if inner in STEP_KEYS.get(kind or "", ()):
                check_tool_steps(step.get(inner), allowed, args_error, path, found, values_error, missing_error)
    return found


def _bound(step: dict, key: str, default: float, cap: float, whole: bool) -> float:
    """A repeat_until bound: the step's value, or the default. Zero, a negative, a bool, a value
    that is no number and one over the cap are refused, never clamped: a smaller loop than asked
    for would report a limit the caller never set."""
    if key not in step or step[key] is None:
        return default
    value = step[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise WorkflowError(f"repeat_until: {key} must be a number, got {value!r}")
    if whole and value != int(value):
        raise WorkflowError(f"repeat_until: {key} must be a whole number, got {value!r}")
    if value <= 0 or value > cap:
        raise WorkflowError(
            f"repeat_until: {key} must be above 0 and at most {cap:g}, got {value!r}"
            + (" (max_seconds is the time bound, in seconds; the default is "
               f"{REPEAT_DEFAULT_SECONDS:g}; for a longer job run the loop again from its vars)"
               if key == "max_seconds" else ""))
    return value


async def _run_repeat(run: _Run, step: dict, path: list[int], resume: list[int]) -> None:
    """{"repeat_until": <condition>, "steps": [...], "max_iterations": 100, "max_seconds": 60,
    "check_first": false}. Runs the steps, then tests the condition the way `if` does (the same
    `condition`), until it holds. Variables the steps save are in the condition and stay after the
    loop. ${iteration} is the round, from 0. The time limit is tested between rounds, so a round
    that has begun is never cut off: its longest step is one tool call (or a sleep of at most
    300 s). A bound that stopped the loop before the condition held is a failed step, named as
    such, with how many rounds ran and how long it took; with "bound_ok": true ("do this for 60 s, or
    until ...") it is an end like any other, and the entry still names the bound. save_as stores
    {rounds, stopped_by, seconds}."""
    inner = step.get("steps") or []
    if not isinstance(inner, list) or not inner:
        raise WorkflowError("repeat_until needs steps: a non-empty list to repeat")
    max_rounds = int(_bound(step, "max_iterations", REPEAT_DEFAULT_ITERATIONS, REPEAT_MAX_ITERATIONS, True))
    max_seconds = _bound(step, "max_seconds", REPEAT_DEFAULT_SECONDS, REPEAT_MAX_SECONDS, False)
    bound_ok = step.get("bound_ok", False)
    if not isinstance(bound_ok, bool):
        raise WorkflowError(f"repeat_until: bound_ok must be true or false, got {bound_ok!r}")
    spec = step["repeat_until"]
    if not isinstance(spec, dict):
        raise WorkflowError(f"repeat_until needs a condition dict, got {type(spec).__name__}")
    first = resume[0] if resume else 0
    if first >= max_rounds:
        raise WorkflowError(
            f"start_at points at round {first} of step {_dotted(path)}, which allows {max_rounds}")
    began = time.monotonic()
    rounds = first
    reason = ""
    problem = ""
    outer = run.timing, run.timing_depth
    timing = run.timing = LoopTiming()
    run.timing_depth = len(path) + 1        # an inner step is named by its place in the body, not by the round
    try:
        if step.get("check_first") and not resume and condition(spec, run.variables):
            reason = "condition met"
        while not reason:
            if rounds >= max_rounds:
                reason = "max_iterations"
            elif time.monotonic() - began >= max_seconds:
                reason = "time limit"
            else:
                run.variables["iteration"] = rounds
                run.in_repeat += 1
                try:
                    await _run_block(run, inner, path + [rounds],
                                     resume[1:] if resume and rounds == first else [])
                finally:
                    run.in_repeat -= 1
                rounds += 1
                if run.stopped:
                    reason = "paused" if run.pause is not None else "error"
                elif condition(spec, run.variables):
                    reason = "condition met"
    except (WorkflowError, re.error, TypeError, ValueError, AttributeError, KeyError) as exc:
        reason = "error"
        problem = f"{type(exc).__name__}: {exc}" if not isinstance(exc, WorkflowError) else str(exc)
    finally:
        run.timing, run.timing_depth = outer
    took = round((time.monotonic() - began) * 1000)
    met = reason == "condition met"
    ran = rounds - first
    entry: dict[str, Any] = {"index": _dotted(path) if len(path) > 1 else path[0],
                             "repeat_until": reason, "rounds": ran,
                             "ok": met, "ms": took, "label": step.get("label", "")}
    if first:
        entry["resumed_at_round"] = first
    entry.update(timing.report())
    if step.get("save_as"):
        run.variables[str(step["save_as"])] = {
            "rounds": ran, "stopped_by": reason, "seconds": round(took / 1000, 3)}
    if met:
        _record(run, entry)
        return
    if reason in ("error", "paused") and not problem:
        entry["inner"] = True  # the failing or pausing step is recorded, and counted, on its own
        entry["note"] = ("stopped by the step that failed" if reason == "error"
                         else "stopped at a verification page")
        _record(run, entry)
        return
    if problem:
        message = f"repeat_until stopped by an error after {ran} rounds: {problem}"
    else:
        limit = (f"max_iterations {max_rounds}" if reason == "max_iterations"
                 else f"time limit (max_seconds {max_seconds:g})")
        if bound_ok:
            entry.update(ok=True, note=f"ended by its bound, {limit}, as bound_ok allows; the condition never held")
            _record(run, entry)
            return
        message = (f"repeat_until stopped by {limit} after {ran} rounds in {took} ms; "
                   "the condition was never met. One loop can run longer: max_iterations up to "
                   f"{REPEAT_MAX_ITERATIONS}, max_seconds up to {REPEAT_MAX_SECONDS:g}, whichever comes first. "
                   'If the bound is a normal end, say "bound_ok": true')
    entry["error"] = message
    if run.forgiving:
        entry["ignored"] = True
        _record(run, entry)
        return
    _note_failure(run, message)
    _record(run, entry)
    if run.stop_on_error and run.failure is None:
        run.failure = {"path": path, "step": step, "error": message}


async def _run_foreach(run: _Run, step: dict, path: list[int], resume: list[int]) -> None:
    items = interpolate(step["foreach"], run.variables)
    if isinstance(items, str):
        parsed = step_value(items)
        items = parsed
    if not isinstance(items, list):
        raise WorkflowError(
            f"foreach needs a list, got {type(items).__name__}: {str(items)[:120]}"
        )
    if len(items) > MAX_FOREACH_ITEMS:
        raise WorkflowError(f"foreach over {len(items)} items exceeds {MAX_FOREACH_ITEMS}")
    name = str(step.get("as") or "item")
    start = resume[0] if resume else 0
    if resume and start >= len(items):
        raise WorkflowError(
            f"start_at points at item {start} of step {_dotted(path)}, which has "
            f"{len(items)} items"
        )
    for n in range(start, len(items)):
        if run.stopped:
            return
        run.variables[name] = items[n]
        run.variables[f"{name}_index"] = n
        await _run_block(
            run, step.get("steps") or [], path + [n],
            resume[1:] if resume and n == start else [],
        )


async def run_workflow(
    steps: list,
    dispatch: Dispatch,
    allowed: Callable[[str], bool],
    start_at: Any = 0,
    stop_on_error: bool = True,
    variables: Optional[dict] = None,
    output: str = "full",
    checkpoint: Optional[Checkpoint] = None,
    export_vars: Optional[ExportVars] = None,
    min_gap_ms: int = 0,
    progress: Any = None,
    args_check: Optional[Callable[[str, dict], Optional[str]]] = None,
    values_check: Optional[Callable[[str, dict], Optional[str]]] = None,
    missing_check: Optional[Callable[[str, dict], Optional[str]]] = None,
    no_null: Optional[Callable[[str, str], bool]] = None,
) -> dict:
    """Run steps and return {completed, total, vars, ...}, plus failed_at on failure, or status
    antibot_paused, paused_at and resume_with when the checkpoint or a step stopped it at a site's
    verification page. output="summary" or "failures" returns the shorter form _shorten makes of
    that report."""
    if output not in OUTPUT_MODES:
        raise WorkflowError(f"output must be one of {', '.join(OUTPUT_MODES)}, got {output!r}; nothing ran")
    if (isinstance(min_gap_ms, bool) or not isinstance(min_gap_ms, int)
            or not 0 <= min_gap_ms <= MIN_GAP_MAX_MS):
        raise WorkflowError(f"min_gap_ms must be a whole number from 0 to {MIN_GAP_MAX_MS}, "
                            f"got {min_gap_ms!r}; nothing ran")
    check_step_keys(steps)
    if args_check is not None:
        refused = check_tool_steps(steps, allowed, args_check, values_error=values_check,
                                   missing_error=missing_check)
        if refused:
            steps_named = len({said.split(': ', 1)[0] for said in refused})  # a step can have two faults
            raise WorkflowError(
                f"{steps_named} step{'s' if steps_named != 1 else ''} refused before anything ran: "
                + " | ".join(refused) + "; nothing ran")
    # Taken before any step runs: a step may change in place an object it was handed (a whole
    # ${ref} passes the object itself), and the run's vars then compare equal to the caller's.
    given = _snapshot(variables) if output != "full" else {}
    # Input objects reach steps by reference, so a step may change the caller's own object. Left
    # so on purpose: over MCP each call parses its own JSON, and no caller keeps that object.
    run = _Run(dispatch=dispatch, allowed=allowed, stop_on_error=stop_on_error, no_null=no_null,
               variables=dict(variables or {}), checkpoint=checkpoint,
               collected_entries={} if output == "summary" else None, min_gap_ms=min_gap_ms)
    run.progress = progress
    try:
        start = parse_start(start_at)
        await _run_block(run, steps, [], start)
    except asyncio.CancelledError:
        # The caller was cancelled: the step in flight was cut off where it awaited. Recorded for
        # workflow_status, then let go on; the client only hears "Request cancelled".
        if progress is not None:
            progress.finish("cancelled")
        raise
    except BaseException as exc:
        if progress is not None:
            progress.finish("errored", error=f"{type(exc).__name__}: {exc}"[:300])
        raise
    result: dict[str, Any] = {"completed": run.entries, "total": len(steps)}
    if run.omitted:
        result["completed_omitted"] = run.omitted
    if run.failed_paths:
        result["failed_count"] = len(run.failed_paths)
        result["failed_paths"] = run.failed_paths[:100]
    # `last` is included: resuming into a step or condition that reads it needs it.
    public_vars = dict(run.variables)
    if not run.stopped:
        # Only a resume needs it, and a resume only follows a failure or a pause.
        public_vars.pop(BRANCHES_VAR, None)
    _guard_vars(result, public_vars, run, retain=run.stopped, export_vars=export_vars)
    if public_vars:
        result["vars"] = public_vars
    if run.failure is not None:
        path = run.failure["path"]
        where = path[0] if len(path) == 1 else _dotted(path)
        result.update({
            "failed_at": path[0],
            "failed_path": _dotted(path),
            "failure_context": {"step": run.failure["step"], "error": run.failure["error"]},
            "resume_with": (
                f"workflow_run(steps=..., start_at={where!r}"
                + (", vars=<the vars above>)" if public_vars else ")")
            ),
            "hint": "fix the underlying issue, then re-run with that start_at to retry "
                    "this step. Variables are not kept between calls, so pass vars back.",
        })
        if run.stop_asked:
            result["stopped_by"] = "stop_requested"
            result["hint"] = ("a stop was asked for with workflow_status(stop=True): re-run with that start_at "
                              "and the vars above to continue. Keys and buttons held with key_down or "
                              "mouse_down stay down (the reply ends with what is held); key_up and "
                              "mouse_up let go. Nothing was let go for you.")
        if run.step_limit:
            result["stopped_by"] = "step_limit"
            result["hint"] = ("the step limit stopped this run, not a failing step: re-run with that "
                              "start_at and the vars above to continue. Keys and buttons held with "
                              "key_down or mouse_down stay down (the reply ends with what is held); "
                              "key_up and mouse_up let go. Nothing was let go for you.")
    if run.pause is not None:
        path = run.pause["path"]
        where = path[0] if len(path) == 1 else _dotted(path)
        result = {"status": PAUSED, **result}  # first, where a reader looks
        result.update({
            "paused_at": path[0],
            "paused_path": _dotted(path),
            "antibot": run.pause["details"] or {"said": run.pause["first"]},
            "resume_with": (
                f"workflow_run(steps=..., start_at={where!r}"
                + (", vars=<the vars above>)" if public_vars else ")")
            ),
        })
    if run.warnings:
        result["antibot_warnings"] = run.warnings
    if min_gap_ms:
        result["min_gap_ms"] = {"asked": min_gap_ms, "waited_ms": run.gap_waited_ms}
    if run.checked_calls >= CHECKED_HINT_CALLS and run.checked_ms >= CHECKED_HINT_MS:
        result["timing_hint"] = (
            f"{run.checked_calls} press_key/wait_and_click calls checked the page after acting and took "
            f"{run.checked_ms} ms together. For a page that must be followed in real time pass verify=false, "
            "or put the steps in a repeat_until, where they are not checked unless verify=true")
    if progress is not None:
        if run.pause is not None:
            progress.finish("paused", paused_at=_dotted(run.pause["path"]))
        elif run.failure is not None:
            where = _dotted(run.failure["path"])
            if run.stop_asked or run.step_limit:
                progress.finish("stopped", stopped_by="stop_requested" if run.stop_asked else "step_limit",
                                resume_at=where)
            else:
                progress.finish("failed", failed_at=where, error=str(run.failure["error"])[:300])
        else:
            progress.finish("finished", failed_count=len(run.failed_paths) or None)
    return result if output == "full" else _shorten(result, run, output, given)


def _json_text(value: Any) -> Optional[str]:
    """value written as canonical JSON text, or None when that proves nothing: it could not be
    written (an exception: a cycle, mixed key types) or it needed repr, being no JSON data (an
    in-process caller's object, whose repr may stay the same while it changes)."""
    needed_repr = False

    def _repr(obj: Any) -> str:
        nonlocal needed_repr
        needed_repr = True
        return repr(obj)

    try:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          default=_repr)
    except Exception:
        return None
    return None if needed_repr else text


def _snapshot(variables: Optional[dict]) -> dict[str, Optional[str]]:
    """Each input var's JSON text before the run, to tell later which ones the run changed. The
    input is in memory once already; this adds its text once (one string per key), not a second
    object tree. Over MCP vars are JSON, so the comparison is exact; None never compares equal."""
    return {key: _json_text(value) for key, value in dict(variables or {}).items()}


def _unchanged(key: str, value: Any, given: dict[str, Optional[str]]) -> bool:
    """Proved unchanged: an input var whose JSON text after the run is the one it had before."""
    before = given.get(key)
    return before is not None and _json_text(value) == before


def _vars_size(variables: dict) -> int:
    """Return the report size of vars without changing or truncating their values."""
    text = _json_text(variables)
    return len(text) if text is not None else len(repr(variables))


def _guard_vars(result: dict, public_vars: dict, run: _Run, *, retain: bool,
                export_vars: Optional[ExportVars]) -> None:
    """Warn at 200k. A run that needs resume keeps its vars whole. Past REPORT_MAX_CHARS a finished run
    writes its large collected lists to private export files and cuts the largest remaining values to a
    marker naming the variable and its size, so a report never reaches the client's limit with megabytes."""
    size = _vars_size(public_vars)
    if size <= VAR_LARGE_THRESHOLD:
        return
    result["vars_size"] = size
    if retain:
        if size <= VAR_INLINE_LIMIT:
            result["vars_warning"] = (
                f"vars are large ({size} characters) but are kept whole; split collected runs "
                "into smaller batches if the result is too large for the client."
            )
        else:
            result["vars_warning"] = (
                f"vars exceed the {VAR_INLINE_LIMIT} character inline limit ({size} characters) "
                "but are retained whole because this run needs resume; no collected value was cut."
            )
        return
    if size <= REPORT_MAX_CHARS:
        result["vars_warning"] = (
            f"vars are large ({size} characters) but are kept whole; split collected runs "
            "into smaller batches if the result is too large for the client."
        )
        return
    exported = []
    for name in sorted(run.collected):
        if export_vars is None or name not in public_vars or not isinstance(public_vars[name], list):
            continue
        value = public_vars[name]
        value_text = _json_text(value)
        chars = len(value_text) if value_text is not None else len(repr(value))
        public_vars[name] = export_vars(name, value)
        exported.append({"name": name, "characters": chars, "items": len(value)})
        if _vars_size(public_vars) <= REPORT_MAX_CHARS:
            break
    cut = []
    while _vars_size(public_vars) > REPORT_MAX_CHARS:
        sizes = []
        for name, value in public_vars.items():
            if name == BRANCHES_VAR or (isinstance(value, dict) and value.get("cut") is True):
                continue
            text = _json_text(value)
            sizes.append((len(text) if text is not None else len(repr(value)), name, text))
        if not sizes:
            break
        chars, name, text = max(sizes, key=lambda item: item[0])
        if chars < 2000:  # nothing big is left to cut; the rest is many small values
            break
        public_vars[name] = {
            "cut": True, "variable": name, "characters": chars,
            "head": (text if text is not None else repr(public_vars[name]))[:200],
            "note": (f"{name} ({chars} characters) was cut from this report because it would pass "
                     f"{REPORT_MAX_CHARS} characters. Give the step that saves it fields=[...] (dotted paths) "
                     "to keep only what is read, or split the run"),
        }
        cut.append({"name": name, "characters": chars})
    parts = []
    if exported:
        parts.append("collected lists were written whole to private export files: "
                     + ", ".join(f"{item['name']} ({item['characters']} characters)" for item in exported))
    if cut:
        parts.append("values cut from the report (variable, size): "
                     + ", ".join(f"{item['name']} ({item['characters']} characters)" for item in cut))
        result["vars_cut"] = cut
    left = _vars_size(public_vars)
    result["vars_warning"] = (
        f"vars were {size} characters, over the {REPORT_MAX_CHARS} a report keeps; " + "; ".join(parts or
        ["nothing could be cut: the rest is many small values"]) + f". The report's vars are now {left} characters.")


_NOTES = {
    "summary": "a summary: counts, failed or ignored steps, results of save_as, reader and last steps, "
               "changed vars. output=\"full\" lists the steps (the first 200).",
    # Only on a run where something failed or was ignored: a clean one is its counts and `saved`.
    "failures": "failures only: counts and every failed or ignored step. output=\"summary\" adds results, "
                "output=\"full\" lists the steps (the first 200).",
}
# What a resume needs, kept whole whatever the output: resume_with says to pass these vars back.
_RESUME_KEYS = ("vars", "failed_at", "failed_path", "failure_context", "resume_with", "hint",
                "stopped_by")
_PAUSE_KEYS = ("vars", "paused_at", "paused_path", "antibot", "resume_with")


def _shorten(full: dict, run: _Run, output: str, given: dict[str, Optional[str]]) -> dict:
    """The summary or failures form of a full report. The one place that decides what a shorter
    report keeps; it names its mode and counts what it leaves out."""
    reported = full["completed"]

    def kept(entry: dict) -> bool:
        if not entry.get("ok"):  # failed or ignored
            return True
        if any(entry is said for said in run.cautions + run.no_change_shown):
            return True
        if output == "failures":
            return "slowed" in entry
        if "tool" not in entry:
            return "repeat_until" in entry  # a loop says how many rounds ran and why it stopped
        return (entry is run.last or entry["tool"] in READERS
                or str(entry.get("index")) in run.saved)

    shown = [entry for entry in reported if kept(entry)]
    counts = _counts(run.tally)
    if run.pause is not None:
        # A pause is said short (the field's failed run was 8 KB): the stopped step is in shown,
        # what fired in antibot, so neither the note, the counts per tool, their sum nor a 0.
        counts = {k: v for k, v in counts.items() if k not in ("by_tool", "steps") and v}
        counts["paused"] = 1
        out: dict[str, Any] = {"status": PAUSED, "output": output, "total": full["total"],
                               "counts": counts, "shown": shown}
    else:
        out = {"output": output, "note": _NOTES[output], "total": full["total"],
               "counts": counts, "shown": shown}
        if output == "failures" and "failed_at" not in full and not (counts["failed"] or counts["ignored"]):
            # Nothing to explain. A loop of short runs paid about 600 characters a call for this.
            del out["note"]
            del counts["by_tool"]
    if len(shown) < len(reported) and run.pause is None:
        out["not_shown"] = len(reported) - len(shown)
    # Past the cap: the failed or ignored steps (the first MAX_LATE_FAILURES), and the last step
    # (in failures only when it failed). They ran after every reported entry, so order is kept.
    late, cut = list(run.late_failures), run.late_failures_omitted
    last = run.last
    if (last is not None and not any(e is last for e in reported) and not any(e is last for e in late)
            and (output == "summary" or not last.get("ok"))):
        late.append(last)
        if not last.get("ok"):
            cut -= 1  # a failed last step the bound had cut is shown after all
    shown.extend(late)
    if cut:
        out["failed_or_ignored_not_shown"] = cut
    late_cautions = [e for e in run.cautions + run.no_change_shown if not any(e is s for s in shown)]
    shown.extend(late_cautions)
    if run.no_change:
        out["no_page_change"] = dict(run.no_change)
    if run.cautions_omitted:
        out["cautions_not_shown"] = run.cautions_omitted
    for key in ("completed_omitted", "failed_count", "failed_paths", "antibot_warnings", "min_gap_ms"):
        if key in full:
            out[key] = full[key]
    for key in ("vars_size", "vars_warning", "vars_omitted"):
        if key in full:
            out[key] = full[key]
    if "failed_at" in full:
        out.update((key, full[key]) for key in _RESUME_KEYS if key in full)
    elif run.pause is not None:
        out.update((key, full[key]) for key in _PAUSE_KEYS if key in full)
    elif output == "failures":
        _add_saved(out, full, run)
    elif output == "summary" and full.get("vars"):
        changed = {k: v for k, v in full["vars"].items() if not _unchanged(k, v, given)}
        # Any failed or ignored step, with or without a stop (failed_at): last stays whole.
        troubled = any(c["failed"] or c["ignored"] for c in run.tally.values())
        if isinstance(changed.get("last"), dict) and not troubled:
            changed["last"] = _last_once(changed["last"])
        if changed:
            out["vars"] = changed
        unchanged = [k for k in full["vars"] if k not in changed]
        if unchanged:
            out["vars_unchanged"] = unchanged  # named, so a reader knows they were not lost
    if "failed_at" not in out and run.pause is None:
        _name_saved(shown, out.get("vars", {}), run)
    if run.collected_entries:
        variables = out.get("vars", {})

        def available(name: str, index: int, value: Any) -> bool:
            # Check the live list even when the public var describes a private export.
            items = run.variables.get(name)
            return (name in variables and isinstance(items, list) and index < len(items)
                    and items[index] is value)

        for entry in shown:
            item = run.collected_entries.get(str(entry["index"]))
            if entry.get("ok") and item and available(*item):
                entry["result"] = f"{item[0]}[{item[1]}]"

        last_var = variables.get("last")
        # Only _last_once shortened this to ok/value. Errors and resume vars stay whole.
        if isinstance(last_var, dict) and last_var.keys() == {"ok", "value"} and last_var["ok"]:
            name, offset, value = next(reversed(run.collected_entries.values()))
            if available(name, offset, value) and offset == len(run.variables[name]) - 1:
                last_value = last_var["value"]
                if (last_value is value or (type(last_value) is type(value)
                        and (encoded := _json_text(last_value)) is not None and encoded == _json_text(value))):
                    variables["last"] = {"ok": True}
    return out


def _name_saved(shown: list[dict], variables: dict, run: _Run) -> None:
    """Say a long value a plain save_as stored once, in `vars`: the step that wrote it names the variable, and
    ${last} does not repeat it: 20 rows came back three times in a summary. Only where the report's vars hold that
    very value; one a later step replaced, or a cut one, leaves the result as it was. "full" is not touched."""
    said_whole = run.cautions + run.no_change_shown
    for name, (entry, value) in run.saved_entries.items():
        if variables.get(name) is not value or len(_json_text(value) or "") < SAVED_ONCE_CHARS:
            continue
        if any(entry is one for one in shown) and not any(entry is one for one in said_whole):
            entry["result"] = f"vars.{name}"
        last = variables.get("last")
        if entry is run.last and isinstance(last, dict) and last.keys() == {"ok", "value"} and last["value"] is value:
            variables["last"] = {"ok": last["ok"]}


def _add_saved(out: dict, full: dict, run: _Run) -> None:
    """failures mode on a run that did not fail: what the caller came for. The values save_as wrote
    (bounded; a cut one is a head and its size, never silently short) and the last step's result."""
    public = full.get("vars") or {}
    saved: dict[str, Any] = {}
    left = SAVED_TOTAL_CHARS
    for name in run.saved_names:
        if name not in public:
            continue
        value = public[name]
        text = _json_text(value)
        if text is None:
            text = repr(value)
        if len(text) <= min(SAVED_VAR_CHARS, left):
            saved[name] = value
            left -= len(text)
        else:
            # The end too: totals and the path of a log file come last in a long reply.
            room = min(SAVED_VAR_CHARS, max(left, 0))
            saved[name] = {"cut": True, "characters": len(text), "head": text[:room // 2],
                           "tail": text[len(text) - room // 4:],
                           "note": "too long for failures mode; use output=\"summary\" or \"full\""}
            left = max(left - room // 2 - room // 4, 0)
    if saved:
        out["saved"] = saved
    last = run.last
    if last is not None and last.get("ok"):
        out["last_result"] = {"index": last.get("index"), "tool": last.get("tool"),
                              "result": last.get("result")}
        # The last step saved its value and that value is in `saved` whole: name it, do not repeat it.
        index, where = run.newest_save or (None, "")
        name = where[len("saved."):].removesuffix("[-1]")
        if index == str(last.get("index")) and name in saved and not (
                isinstance(saved[name], dict) and saved[name].get("cut") is True):
            out["last_result"]["result"] = where


def _last_once(last: dict) -> dict:
    """${last} for a successful summary: without its text when the value came from that text
    (parsed, or the text itself), which said the step's result twice. A value that did not come
    from it (a step refused before it ran: value None, text the reason) keeps both. A new dict:
    the run's own ${last} is not touched."""
    text = last.get("text")
    if set(last) == {"ok", "value", "text"} and isinstance(text, str) and step_value(text) == last["value"]:
        return {"ok": last["ok"], "value": last["value"]}
    return last


def _counts(tally: dict[str, dict[str, int]]) -> dict:
    totals = {kind: sum(c.get(kind, 0) for c in tally.values()) for kind in ("ok", "failed", "ignored")}
    paused = sum(c.get("paused", 0) for c in tally.values())
    by_tool = {name: {"ok": c["ok"], "failed": c["failed"],
                      **({"ignored": c["ignored"]} if c["ignored"] else {}),
                      **({"paused": c["paused"]} if c.get("paused") else {})}
               for name, c in tally.items()}
    return {"steps": sum(totals.values()) + paused, **totals, "by_tool": by_tool}


def _seconds(value: Any) -> Optional[float]:
    """A finite number of seconds, or None. A numeric string counts: "${x}s"-style text is a string."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


async def sleep_step(seconds: Any = None, min: Any = None, max: Any = None) -> str:  # noqa: A002
    """The sleep step of workflow_run and batch_actions: {"seconds": 3}, or {"min": 6, "max": 11}
    for a uniform random pause in that range. Refused, with the reason, rather than guessed at."""
    if seconds is not None and (min is not None or max is not None):
        return "Error: sleep takes seconds, or min and max, not both; nothing was done"
    if seconds is None and (min is None or max is None):
        given = "only min" if min is not None else "only max" if max is not None else "neither"
        return f"Error: sleep needs seconds, or both min and max; got {given}; nothing was done"
    wanted = {"seconds": seconds} if seconds is not None else {"min": min, "max": max}
    numbers = {}
    for name, value in wanted.items():
        number = _seconds(value)
        if number is None:
            return f"Error: sleep {name} must be a number of seconds, got {value!r}; nothing was done"
        if number < 0:
            return f"Error: sleep {name} must not be negative, got {value!r}; nothing was done"
        if number > SLEEP_CAP_SECONDS:
            return (f"Error: sleep {name}={value!r} is over the {SLEEP_CAP_SECONDS} s cap for one step "
                    "(the whole workflow is one call, and a client gives up on a call after its own "
                    "time limit); nothing was done")
        numbers[name] = number
    low, high = ((numbers["seconds"],) * 2 if "seconds" in numbers
                 else (numbers["min"], numbers["max"]))
    if low > high:
        return f"Error: sleep min {min!r} is greater than max {max!r}; nothing was done"
    pause = random.uniform(low, high) if high > low else low
    await _pause(pause)
    return json.dumps({"slept_seconds": round(pause, 3), "min": low, "max": high})
