"""Single FastMCP instance shared between server.py and tools.* submodules."""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import json
import re
import time
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP

from .result_types import StructuredResult
from . import page_watch
from . import recording as _recording
from .state import BrowserState
from .helpers import ACTION_STARTED, OPEN_DIALOGS, dialog_note, target_key


_TAB_SERIALIZED_TOOLS = frozenset({
    "evaluate", "wait_for_function", "get_text", "screenshot",
    "screenshot_element", "inspect_image", "vision_describe", "vision_ocr", "vision_check",
})
# These type or press on the page. A tab has one keyboard focus and one mouse: two fills sent together typed
# into one field, mixed ("ABABAB"), and five clicks sent together pressed once. Longer watchers that also press
# (wait_for_pixel) are not here, since other tools are meant to run beside them; dialog_handle must get through.
_TAB_INPUT_TOOLS = frozenset({
    "click", "click_text", "click_role", "click_at_corner", "click_at_image", "click_element_offset",
    "mouse_click_xy", "fill", "fill_form", "smart_fill", "type_text", "humanize_type", "paste_text",
    "press_key", "check", "uncheck", "select_option", "hover", "drag_and_drop", "mouse_drag_path", "upload_file",
})
_TURN_WAIT_S = 30.0


class _Queue:
    """Who holds one tab for one kind of tool. Kept only while someone holds it or waits."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.users = 0
        self.head = ""


_TAB_QUEUES: dict[tuple[str, str], _Queue] = {}      # (tab, "read" or "input")


@contextlib.asynccontextmanager
async def tab_turn(name: str, tab_index: Any = None):
    """Hold the tab for one tool: readers take turns among themselves, and so do the tools that type or press.

    Yields None, or the error to answer with. workflow_run and batch_actions, which call the tools directly,
    take a turn for each step.
    """
    kind = "read" if name in _TAB_SERIALIZED_TOOLS else "input" if name in _TAB_INPUT_TOOLS else None
    if kind is None or not BrowserState.is_up():
        yield None
        return
    if isinstance(tab_index, int) and not isinstance(tab_index, bool) and 0 <= tab_index < len(BrowserState.tabs):
        tab = BrowserState.tabs[tab_index]
    else:
        try:
            tab = BrowserState.active_tab()
        except Exception as exc:  # no tab selected, or not one of ours: say why
            yield f"Error: {exc}"
            return
    key = (target_key(tab), kind)
    queue = _TAB_QUEUES.setdefault(key, _Queue())
    queue.users += 1
    try:
        try:
            await asyncio.wait_for(queue.lock.acquire(), _TURN_WAIT_S)
        except asyncio.TimeoutError:
            yield (f"Error: {name} did nothing: {queue.head} was still running on this tab after "
                   f"{_TURN_WAIT_S:g}s. Wait for it to finish, then call again.")
            return
        queue.head = name
        try:
            yield None
        finally:
            queue.lock.release()
    finally:
        queue.users -= 1
        if not queue.users:
            _TAB_QUEUES.pop(key, None)

# These do not need the page's renderer, so an open native dialog cannot block them.
_RUNS_DESPITE_DIALOG = frozenset({
    "dialog_handle", "dialog_auto_handle", "fedcm_dialog", "browser_close", "browser_recover", "browser_launch",
    "spawn_browser", "attach_to_chrome", "detach", "close_instance", "close_all_instances",
    "switch_instance", "list_instances", "instance_describe", "instance_release", "server_status",
    "tab_list", "tab_new", "tab_select", "tab_close", "http_request", "http_request_status",
    "http_request_cancel", "http_request_retry", "http_request_with_session",
    "http_session_cookies", "list_chrome_profiles", "clone_chrome_profile", "list_external_chrome",
    "profile_report", "profile_cleanup", "identity_pin", "identity_show", "console_get",
    "get_page_errors", "network_get", "network_save_status", "intercept_log", "intercept_stop",
    "export_har", "export_curl", "request_human_help", "wait_for_human", "web_search",
    "deep_research", "github_read", "youtube_read", "record_stop", "workflow_status", "tool_help",
})
# Called with the tool's name after every tool call, inside the caller's session. server.py adds
# the saved-tabs writer here. Each must be cheap and must not await; one that raises is ignored.
AFTER_TOOL_HOOKS: list = []
# Awaited with the tool's name before a tool that may act on the active tab (anything not in
# _RUNS_DESPITE_DIALOG), inside the caller's session. server.py adds the check that notices an
# active tab closed outside the tools. Each must be quick and bounded; one that raises is ignored.
BEFORE_TOOL_HOOKS: list = []
# Called with (session key, result) on every text result, returning the text to give. block_ads
# adds one that says, once, that it stopped and why. Each must be cheap; one that raises is skipped.
RESULT_FILTERS: list = []
# Filled by tools/capture.py at import: "to_blocker" and "to_own", how a running intercept_start moves
# between its own Fetch session and the block_ads blocker's when block_ads is switched mid-session.
# server.py calls them by key at call time and imports nothing back from the tools module.
INTERCEPT_HANDOVER: dict = {}
# Called with the tool's name before every tool, inside the caller's session: a text returned is
# the call's result and the tool does not run. agent_overlay adds the refusal while the person
# holds the browser. Each must be cheap and must not await; one that raises lets the call through.
CALL_GATES: list = []
# Tools that never wait for a close of the current instance (wait_while_closing). The way out of
# a stuck state must not depend on what is stuck: a close that never ends answered every call
# "still being closed ... or browser_recover if it never ends", and browser_recover met the same
# wait and gave the same answer. browser_recover acts on its own instance and browser
# (server.py), and server_status only reads. Every other tool still waits.
RUNS_DURING_A_CLOSE = frozenset({"browser_recover", "server_status", "tool_help"})
# The arguments of the tool call running in this context, for hooks that describe it (the
# overlay's bar names what is clicked or opened). Never the place to change them.
CALL_ARGUMENTS: contextvars.ContextVar = contextvars.ContextVar("mcp_call_arguments", default=None)
# Tool calls running, per session. Every call is use of the session's current instance, so the
# idle reaper never closes that instance while one runs: tab_new, tab_select and switch_instance
# never touched last_active, and an instance spawned with idle_timeout_seconds=2 was closed between
# tab_new and the next call, which then read an empty tab list ("tab 0 out of range").
_CALLS_IN_FLIGHT: dict[str, int] = {}
# (session, instance) -> set once a close of that instance has finished: a background one (idle
# timeout, last window gone) or close_instance, close_all_instances and browser_close. A call on
# it waits, rather than acting on a browser half closed or switching it in while the close goes
# on and resets whichever instance is current by then, and a sweep leaves it to that close.
INSTANCE_CLOSING: dict[tuple[str, str], asyncio.Event] = {}
_CLOSING_WAIT_SECONDS = 60.0


def calls_in_flight(session_key: str) -> int:
    return _CALLS_IN_FLIGHT.get(session_key, 0)


async def wait_while_closing(session_key: str, instance_id: str) -> str:
    """Wait until no close of that instance is under way. "" then, or why not after
    _CLOSING_WAIT_SECONDS: going ahead anyway let the caller act on, or switch in, an instance
    whose close then changed the state under it."""
    event = INSTANCE_CLOSING.get((session_key, instance_id))
    if event is None:
        return ""
    try:
        await asyncio.wait_for(event.wait(), timeout=_CLOSING_WAIT_SECONDS)
    except asyncio.TimeoutError:
        return (f"Error: instance {instance_id!r} is still being closed after "
                f"{_CLOSING_WAIT_SECONDS:g} s; nothing was done. Try again once that close is over "
                "(list_instances shows it), or browser_recover if it never ends")
    return ""


def _touch_current() -> None:
    if BrowserState.browser is not None:
        BrowserState.current_last_active = time.time()


# Long enough for a dialog_handle armed in advance to answer, and for an input tool to return
# its own better message. A dialog still open after this is blocking the tool.
_DIALOG_GRACE_SECONDS = 1.5


def _active_dialog_key() -> str | None:
    if not BrowserState.is_up():
        return None
    try:
        return target_key(BrowserState.active_tab())
    except Exception:
        return None


# Tools that make the page act with a script and send no press. A press arms the dialog watch itself; without it
# an alert that one of these opened, in a tab no press had reached yet, could not be named nor answered.
_ACTS_BY_SCRIPT = frozenset({"select_option", "smart_fill", "fill", "fill_form", "check", "uncheck", "upload_file",
                             "frame_evaluate"})


async def _run_unless_a_dialog_blocks(name: str, run) -> Any:
    """Stop a tool waiting on a page that a native dialog has frozen.

    Anything that needs the renderer waits for ever while a dialog is open, including calls
    with no timeout of their own, and the dialog can open before the call or during it.
    """
    if name in _RUNS_DESPITE_DIALOG:
        return await run()
    key = _active_dialog_key()
    if key in OPEN_DIALOGS:
        return f"Error: {name} did not run" + dialog_note(BrowserState.active_tab())
    if key and name in _ACTS_BY_SCRIPT:
        with contextlib.suppress(Exception):
            from . import server
            await server._watch_dialogs(BrowserState.active_tab())  # once per tab; about 1 ms
    task = asyncio.ensure_future(run())
    watch = page_watch.Watch(name, BrowserState.active_tab()) if key else None
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=0.2)
            stop = watch.look() if watch and not task.done() and key not in OPEN_DIALOGS else None
            if stop:
                task.cancel()
                await asyncio.wait({task}, timeout=1.0)
                return stop
            found = OPEN_DIALOGS.get(key) if key else None
            if (not task.done() and found
                    and time.monotonic() - found.get("since", 0) >= _DIALOG_GRACE_SECONDS):
                task.cancel()
                await asyncio.wait({task}, timeout=1.0)
                return f"Error: {name} stopped" + dialog_note(BrowserState.active_tab())
    except asyncio.CancelledError:
        # The client cancelled this call (notifications/cancelled). asyncio.wait leaves the tool's
        # own task running, so a cancelled workflow_run went on through every remaining step with
        # nobody listening (measured: a 30 s sleep step ran its 30 s, then the steps after it).
        task.cancel()
        raise
    finally:
        if watch:
            watch.close()
    return task.result()


async def run_step(name: str, arguments: dict, run) -> Any:
    """One step of workflow_run or batch_actions: its turn on the tab, and the watch over the page, as a call from
    the client has. The run as a whole is watched for dialogs."""
    async with tab_turn(name, arguments.get("tab")) as busy:
        if busy:
            return busy
        if name in _RUNS_DESPITE_DIALOG or _active_dialog_key() is None:
            return await run()
        return (await page_watch.refusal(name, BrowserState.active_tab())
                or await _run_unless_a_dialog_blocks(name, run))


# Tool name -> the argument names its schema advertises, read once per tool.
_PARAMETER_NAMES: dict[str, frozenset] = {}


def unknown_arguments_error(name: str, tool: Any, arguments: Any) -> str | None:
    """Words for arguments the tool does not take, or None when every one is known.

    FastMCP's argument model ignores a name it does not know, on every tool, so
    screenshot(path="x.jpg", quality=45) saved shot-<ts>.png and said nothing about `path`.
    """
    if not arguments:
        return None
    known = _PARAMETER_NAMES.get(name)
    if known is None:
        known = frozenset((tool.parameters or {}).get("properties") or ())
        _PARAMETER_NAMES[name] = known
    unknown = [key for key in arguments if key not in known]
    if not unknown:
        return None
    import difflib
    hints = []
    for key in unknown:
        close = difflib.get_close_matches(str(key), sorted(known), n=1, cutoff=0.6)
        if close:
            hints.append(f"{key!r}: did you mean {close[0]!r}?")
    listed = ", ".join(repr(key) for key in unknown)
    valid = ", ".join(sorted(known)) or "none"
    return (f"Error: {name} does not take {listed}; nothing was done. "
            + (" ".join(hints) + " " if hints else "")
            + f"Valid arguments: {valid}")


def same_timeout(tool: Any, arguments: Any) -> None:
    """Take `timeout` for `timeout_ms` and the other way round, in place, on a tool that has only one of them.

    Of 27 calls that gave wait_for_function a `timeout`, 25 meant milliseconds (115000) and 2 seconds (8). So a
    `timeout` of 1000 and up is read as milliseconds and one up to 600 as seconds; what lies between stays an unknown
    argument, as does anything that is no number."""
    known = (getattr(tool, "parameters", None) or {}).get("properties") or {}
    if not isinstance(arguments, dict):
        return
    for given, taken in (("timeout", "timeout_ms"), ("timeout_ms", "timeout")):
        if given not in arguments or taken in arguments or given in known or taken not in known:
            continue
        value = arguments[given]
        try:
            number = float(value) if not isinstance(value, bool) else -1.0
        except (TypeError, ValueError):
            continue
        if not 0 < number < float("inf") or (given == "timeout" and 600 < number < 1000):
            continue
        del arguments[given]
        arguments[taken] = number / 1000 if given == "timeout_ms" else round(number * (1000 if number <= 600 else 1))


def missing_arguments_error(name: str, tool: Any, arguments: Any) -> Optional[str]:
    """Words for required arguments that are not there, or None."""
    needed = (tool.parameters or {}).get("required") or ()
    missing = [key for key in needed if key not in (arguments or {})]
    return f"{name} needs {', '.join(repr(key) for key in missing)}, which the step does not give" if missing else None


_LAX_TRUE = {"true", "t", "yes", "y", "on", "1"}
_LAX_FALSE = {"false", "f", "no", "n", "off", "0"}


def _resolve(node: Any, root: dict) -> Any:
    seen = 0
    while isinstance(node, dict) and "$ref" in node and seen < 8:
        target: Any = root
        for part in str(node["$ref"]).lstrip("#/").split("/"):
            target = target.get(part) if isinstance(target, dict) else None
        node, seen = target, seen + 1
    return node


def _type_ok(kind: str, value: Any) -> bool:
    """One JSON Schema type, read as FastMCP's argument model reads it (pydantic's lax mode): a whole
    number for an integer parameter, a numeric text for a number, the usual yes/no words and 0/1 for a
    boolean. Text for an array or object passes: the tools parse JSON text for those themselves. A number
    for a text parameter passes: the workflow engine turns one saved from "1" into its digits."""
    if kind == "null":
        return value is None
    if kind == "boolean":
        return (isinstance(value, bool) or value in (0, 1) and not isinstance(value, float)
                or isinstance(value, str) and value.strip().lower() in _LAX_TRUE | _LAX_FALSE)
    if kind == "integer":
        if isinstance(value, bool):
            return False
        if isinstance(value, int) or isinstance(value, float) and value == int(value):
            return True
        try:
            return isinstance(value, str) and float(value) == int(float(value))
        except (ValueError, OverflowError):
            return False
    if kind == "number":
        if isinstance(value, bool):
            return False
        if isinstance(value, (int, float)):
            return True
        try:
            return isinstance(value, str) and bool(float(value) == float(value))
        except ValueError:
            return False
    if kind == "string":
        return isinstance(value, (str, int, float)) and not isinstance(value, bool)
    if kind == "array":
        return isinstance(value, (list, str))
    if kind == "object":
        return isinstance(value, (dict, str))
    return True


def _shown(value: Any) -> str:
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


def _value_problem(node: Any, value: Any, root: dict) -> Optional[str]:
    """What is wrong with `value` against a schema node, or None. Checks the node's enum or const, its
    type, and the alternatives of anyOf. Not required keys, formats, ranges or nested objects."""
    node = _resolve(node, root)
    if not isinstance(node, dict):
        return None
    for key in ("anyOf", "oneOf"):
        if key in node and isinstance(node[key], list):
            problems = [_value_problem(alt, value, root) for alt in node[key]]
            if all(p is not None for p in problems):
                enums = [alt for alt in node[key] if isinstance(_resolve(alt, root), dict)
                         and "enum" in _resolve(alt, root)]
                if enums and value is not None:
                    allowed = [v for alt in enums for v in _resolve(alt, root)["enum"]]
                    return f"is {_shown(value)}, which is not one of {', '.join(_shown(v) for v in allowed)}"
                return problems[0]
            return None
    if "const" in node and value != node["const"]:
        return f"is {_shown(value)}, which is not {_shown(node['const'])}"
    if "enum" in node and isinstance(node["enum"], list) and value not in node["enum"]:
        return f"is {_shown(value)}, which is not one of {', '.join(_shown(v) for v in node['enum'])}"
    kinds = node.get("type")
    kinds = [kinds] if isinstance(kinds, str) else [k for k in kinds or [] if isinstance(k, str)]
    if kinds and not any(_type_ok(k, value) for k in kinds):
        return f"is {_shown(value)}, which is not {' or '.join(kinds)}"
    if isinstance(value, list) and isinstance(node.get("items"), dict):
        for i, item in enumerate(value[:50]):
            inner = _value_problem(node["items"], item, root)
            if inner:
                return f"item {i} {inner}"
    return None


def invalid_values_error(name: str, tool: Any, arguments: Any) -> Optional[str]:
    """Words for argument VALUES the tool's advertised schema refuses (a Literal or enum it is not one of,
    the wrong type), or None. The names are unknown_arguments_error's. A value FastMCP would take (the
    lax forms, see _type_ok) passes, because the tool would run it the same way."""
    schema = getattr(tool, "parameters", None) or {}
    props = schema.get("properties") or {}
    problems = []
    for key, value in (arguments or {}).items():
        spec = props.get(key)
        if spec is None:
            continue
        said = _value_problem(spec, value, schema)
        if said:
            problems.append(f"{name} {key} {said}")
    return "; ".join(problems) or None


# Where a JSON Schema node holds further schema nodes. "default", "enum", "const" and "examples"
# hold values, and a value may be a dict with a "title" key of its own, so those are not entered.
_SCHEMA_MAPS = ("properties", "$defs", "definitions", "patternProperties")
_SCHEMA_LISTS = ("anyOf", "oneOf", "allOf", "prefixItems")
_SCHEMA_NODES = ("items", "additionalProperties", "not")


def without_titles(schema: Any) -> Any:
    """A JSON Schema without the "title" annotations, as a new object.

    pydantic gives every property a title made from its name ("js_fallback" becomes "Js Fallback")
    and the model one too ("clickArguments"). They say nothing the names do not, and they were 30%
    of the input schemas the server advertised (15.9 of 53.4 KB, measured over the 169 tools of
    0.26.0), which a client hands to its model with every session. A property that is itself
    called "title" stays: it is a key under "properties", and only a schema node's own "title"
    string goes.
    """
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key == "title" and isinstance(value, str):
            continue
        if key in _SCHEMA_MAPS and isinstance(value, dict):
            out[key] = {name: without_titles(node) for name, node in value.items()}
        elif key in _SCHEMA_LISTS and isinstance(value, list):
            out[key] = [without_titles(node) for node in value]
        elif key in _SCHEMA_NODES:
            out[key] = without_titles(value)
        else:
            out[key] = value
    return out


def without_null_choice(schema: Any) -> Any:
    """`schema` with each optional parameter shown by its real type, as a new object.

    `Optional[int] = None` comes out as anyOf [integer, null] with default null. Leaving the argument
    out says the same, and the choice was 10% of what the tool list costs a model (35.5 to 32.0 thousand
    tokens, o200k_base, 191 tools). Only the listing changes: a call that sends null is still accepted.
    A null that is not the default stays, since there it means something."""
    if not isinstance(schema, dict) or not isinstance(schema.get("properties"), dict):
        return schema
    properties = {}
    for name, node in schema["properties"].items():
        choices = node.get("anyOf") if isinstance(node, dict) else None
        if isinstance(choices, list) and {"type": "null"} in choices and "default" in node and node["default"] is None:
            real = [one for one in choices if one != {"type": "null"}]
            node = {key: value for key, value in node.items() if key not in ("anyOf", "default")}
            node = {**real[0], **node} if len(real) == 1 else {"anyOf": real, **node}
        properties[name] = node
    return {**schema, "properties": properties}


async def _page_mask_gate(name: str, arguments: Any) -> Optional[str]:
    """page_masks.before_call, failing closed: a call that cannot be checked is not run."""
    from . import page_masks
    try:
        return await page_masks.before_call(name, arguments)
    except Exception as exc:
        if not page_masks.configured():
            return None
        return (f"Error: the page masks could not be checked ({str(exc)[:100] or type(exc).__name__}), "
                f"so {name} was not run.")


async def _page_mask_net(name: str, arguments: Any, result: Any) -> Any:
    """page_masks.after_call, failing closed: a result that cannot be checked is not shown."""
    from . import page_masks
    if not page_masks.configured():
        return result
    try:
        return await page_masks.after_call(name, arguments, result)
    except Exception as exc:
        return (f"Error: the page masks could not be applied to this result ({str(exc)[:100] or type(exc).__name__}), "
                "so it is not shown.")


# What a page or a file holds, as it is: a JSON document shown there keeps its layout.
_TEXT_AS_IT_IS = frozenset({
    "get_text", "get_html", "get_attribute", "evaluate", "frame_evaluate", "wait_for_function", "scrape_page",
    "scrape_markdown", "smart_fetch", "github_read", "webmcp_call", "browser_snapshot", "accessibility_snapshot",
    "tool_help",
})
_INDENTED_JSON = re.compile(r"^((?:Error: )?)([\[{]\n(?: .*\n)+[\]}])$", re.MULTILINE)


def without_indentation(name: str, text: str) -> str:
    """The reply with its indented JSON on one line: the spaces were up to a third of what the agent pays for.
    Nothing else changes, since a line break inside a JSON string is written as an escape."""
    if name in _TEXT_AS_IT_IS or "\n  " not in text:
        return text

    def join(block: "re.Match") -> str:
        with contextlib.suppress(ValueError):
            json.loads(block[2])
            return block[1] + re.sub(r"\n *", "", block[2])
        return block.group()

    return _INDENTED_JSON.sub(join, text)


class StealthMCP(FastMCP):
    """FastMCP boundary preserving native content and rejecting tab races."""

    async def list_tools(self):
        """The tools as advertised: only those in the person's `tools` profile (discovery only:
        `call_tool` still reaches every registered tool), with the made-up titles left out of each
        schema, and each description without its docstring's indentation (FastMCP hands on the
        raw docstring: 9.1 of 96.9 KB was leading spaces; `inspect.cleandoc` keeps the indent of
        one line against another). The tool itself keeps its full schema (`tool.parameters`),
        which the argument check and FastMCP's own validation read."""
        from . import settings, tool_annotations
        from .tool_groups import selected_tools
        visible = selected_tools(settings.get("tools"))
        tools = await super().list_tools()
        return [tool.model_copy(update={
            "description": inspect.cleandoc(tool.description) if tool.description else tool.description,
            "inputSchema": without_null_choice(without_titles(tool.inputSchema)),
            "outputSchema": without_titles(tool.outputSchema),
            "annotations": tool_annotations.for_tool(tool.name),
        }) for tool in tools if tool.name in visible]

    async def call_tool(self, name: str, arguments: dict[str, Any]):
        context = self.get_context()
        tool = self._tool_manager.get_tool(name)
        if tool is None:
            return await super().call_tool(name, arguments)
        same_timeout(tool, arguments)
        refused = unknown_arguments_error(name, tool, arguments)
        if refused:
            return tool.fn_metadata.convert_result(refused)

        try:
            session = context.session
        except ValueError:  # called outside a request, as direct callers do
            session = None
        token = None
        if session is not None:
            request = getattr(context.request_context, "request", None)
            headers = getattr(request, "headers", None)
            http_id = headers.get("mcp-session-id") if headers is not None else None
            token = BrowserState.bind_session(session, http_id)
        key = BrowserState.session_key()
        # Capture initialize's clientInfo once per MCP session for the cross-process registry.
        try:
            from . import server_registry
            params = getattr(getattr(context, "session", None), "client_params", None)
            info = getattr(params, "clientInfo", None)
            if info is not None:
                server_registry.observe_client(getattr(info, "name", None), getattr(info, "version", None),
                                                session=session)
        except Exception:
            pass
        arguments_token = CALL_ARGUMENTS.set(arguments)
        ACTION_STARTED.set(time.monotonic())  # what a dialog note is measured against
        _CALLS_IN_FLIGHT[key] = _CALLS_IN_FLIGHT.get(key, 0) + 1
        try:
            if name not in RUNS_DURING_A_CLOSE:
                still = await wait_while_closing(key, BrowserState.current_instance_id)
                if still:
                    return tool.fn_metadata.convert_result(still)
            _touch_current()
            for gate in CALL_GATES:
                try:
                    refused = gate(name)
                except Exception:
                    refused = None
                if refused:
                    return tool.fn_metadata.convert_result(refused)
            if name not in _RUNS_DESPITE_DIALOG and _active_dialog_key() is not None:
                await page_watch.install(BrowserState.browser)
                refused = await page_watch.refusal(name, BrowserState.active_tab())
                if refused:
                    return tool.fn_metadata.convert_result(refused)
            refused = await _page_mask_gate(name, arguments)
            if refused:
                return tool.fn_metadata.convert_result(refused)
            if name not in _RUNS_DESPITE_DIALOG:
                for hook in BEFORE_TOOL_HOOKS:
                    try:
                        await hook(name)
                    except Exception:
                        pass
            caption = None
            if _recording._ACTIVE:
                try:
                    caption = await _recording.begin_call(name, arguments)
                except Exception:
                    caption = None
            try:
                return await self._call_bound(name, arguments, context, tool)
            finally:
                if caption is not None:
                    _recording.end_call(caption)
        finally:
            _touch_current()  # the instance current now: switch_instance may have changed it
            if _CALLS_IN_FLIGHT.get(key, 0) <= 1:
                _CALLS_IN_FLIGHT.pop(key, None)
            else:
                _CALLS_IN_FLIGHT[key] -= 1
            for hook in AFTER_TOOL_HOOKS:
                try:
                    hook(name)
                except Exception:
                    pass
            CALL_ARGUMENTS.reset(arguments_token)
            if token is not None:
                BrowserState.unbind_session(token)

    async def _call_bound(self, name: str, arguments: dict[str, Any], context: Any, tool: Any):
        async with tab_turn(name, arguments.get("tab")) as refused:
            if refused:
                return tool.fn_metadata.convert_result(refused)
            result = await _run_unless_a_dialog_blocks(
                name, lambda: tool.run(arguments, context=context, convert_result=False))
            with_images = result if hasattr(result, "images") else None
            if isinstance(result, str):
                if with_images is None and type(result) is str:
                    result = without_indentation(name, result)
                if name in {"navigate", "click", "click_text", "click_role", "press_key", "type_text",
                            "fill", "wait_for", "get_text"}:
                    try:
                        from .helpers import fedcm_dialog_note
                        note = fedcm_dialog_note(BrowserState.active_tab())
                        # A click outcome may carry it already (helpers.dialog_note): said once.
                        if note and note.strip().lstrip("; ") not in result:
                            result += "\n" + note
                    except Exception:
                        pass
                if name in {"browser_launch", "spawn_browser"}:
                    # The first page is opened where navigate does it, but these tools have many
                    # returns: a data: URL cut at a raw "#" is said once, at the boundary.
                    from .helpers import data_url_fragment_note
                    note = data_url_fragment_note(arguments.get("url"))
                    if note and note not in result:
                        result += "\n" + note
                from . import viewport_note
                note = await viewport_note.after_tool(name)
                if note:
                    result += "\n" + note
                result = await _page_mask_net(name, arguments, result)
                for result_filter in RESULT_FILTERS:
                    try:
                        result = result_filter(BrowserState.session_key(), result)
                    except Exception:
                        pass
            if isinstance(result, StructuredResult):
                return result.to_call_tool_result()
            from .image_output import ImageResult, ImagesResult
            if with_images is not None and not isinstance(result, ImagesResult):
                # A filter added a notice and returned a plain string: the pictures stay with it.
                result = ImagesResult(str(result), with_images.images)
            if isinstance(result, (ImageResult, ImagesResult)):
                from mcp.types import CallToolResult
                # Every tool is annotated -> str, so FastMCP advertises an output schema
                # requiring {"result": str}. Official clients reject a reply without it.
                return CallToolResult(
                    content=result.to_mcp_content(), structuredContent={"result": str(result)},
                )
            return tool.fn_metadata.convert_result(result)


mcp = StealthMCP("stealth-chrome")
