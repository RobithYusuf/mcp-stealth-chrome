"""Runtime monkey-patches for upstream behaviour in nodriver and FastMCP.

Apply by importing this module once at server startup. Patches are idempotent.

Failure is recorded rather than raised: a broken patch must not stop the server
from starting. But it must not be invisible either — the documented failure mode
is a dead CDP listener, which looks like "the site sent nothing" rather than a
crash. `status()` exposes what applied, and server_status surfaces it.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import os
import sys
import time

# name -> True (applied) | str (why it did not)
_STATUS: dict[str, object] = {}


def status() -> dict:
    """What each compatibility patch did. Read by server_status."""
    failed = {k: v for k, v in _STATUS.items() if v is not True}
    return {
        "applied": sorted(k for k, v in _STATUS.items() if v is True),
        "failed": failed,
        "healthy": not failed,
        "note": (
            "A failed nodriver patch raises inside the CDP event listener, killing it, "
            "so captures return empty instead of erroring. A failed fastmcp_keeps_text "
            "makes text that looks like JSON fail validation. Change the nodriver or mcp "
            "version if this is non-empty."
        ) if failed else None,
    }


def _patch_cookie_same_party() -> None:
    """nodriver 0.48.1 Cookie.from_json crashes when Chrome 147+ omits sameParty.

    Chrome deprecated sameParty tracking and now returns cookies without it,
    causing KeyError in nodriver's CDP connection listener (fatal to the session).
    Patch: use .get() with safe default.
    """
    try:
        from nodriver.cdp import network as cdp_network
        if getattr(cdp_network.Cookie, "_mcp_sameparty_patched", False):
            return

        original_from_json = cdp_network.Cookie.from_json

        @classmethod  # type: ignore[misc]
        def patched_from_json(cls, json):
            # Inject safe defaults for any optional fields Chrome may omit
            json = dict(json)
            json.setdefault("sameParty", False)
            json.setdefault("sourcePort", -1)
            json.setdefault("sourceScheme", "Unset")
            return original_from_json(json)

        cdp_network.Cookie.from_json = patched_from_json
        cdp_network.Cookie._mcp_sameparty_patched = True
        _STATUS["cookie_same_party"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["cookie_same_party"] = f"{type(e).__name__}: {e}"


def _patch_client_security_state() -> None:
    """ClientSecurityState.from_json crashes when Chrome omits fields it once sent.

    Same failure mode as the sameParty cookie bug, one CDP struct over: Chrome
    147+ can emit a ClientSecurityState without `privateNetworkRequestPolicy`,
    nodriver indexes it directly, and the KeyError is raised inside the CDP event
    listener — which kills the listener for the rest of the session, so every
    later network event is silently lost. Observed live while capturing traffic
    on a plain https page.

    Patch: fill in the documented defaults instead of exploding.
    """
    try:
        from nodriver.cdp import network as cdp_network
        target = getattr(cdp_network, "ClientSecurityState", None)
        if target is None or getattr(target, "_mcp_css_patched", False):
            return

        original_from_json = target.from_json

        @classmethod  # type: ignore[misc]
        def patched_from_json(cls, json):
            json = dict(json)
            json.setdefault("initiatorIsSecureContext", False)
            json.setdefault("initiatorIPAddressSpace", "Unknown")
            json.setdefault("privateNetworkRequestPolicy", "Allow")
            json.setdefault("localNetworkAccessRequestPolicy", "Allow")
            return original_from_json(json)

        target.from_json = patched_from_json
        target._mcp_css_patched = True
        _STATUS["client_security_state"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["client_security_state"] = f"{type(e).__name__}: {e}"


def _same_page_url(a: str, b: str) -> bool:
    """Two URLs for the same document, ignoring the fragment and a trailing slash."""
    return a.split("#", 1)[0].rstrip("/") == b.split("#", 1)[0].rstrip("/")


def _patch_tab_get_keeps_session() -> None:
    """Tab.get without a new CDP session and without a fixed wait.

    nodriver 0.50's Tab.get opens a new CDP session after every navigation. Overrides belong
    to a session, so a cross-site navigation drops them: measured as navigator.platform
    returning to the real value while the UA stayed overridden. Navigating without
    re-attaching keeps one session per tab, as up to 0.48.

    Up to 0.48 Tab.get instead ends in `await self`, which is a sleep of half a second on
    every navigation. Page.navigate answers once the navigation has committed, so there is
    nothing left to sleep for; callers that need the load poll readyState themselves.
    """
    try:
        from nodriver.core.connection import Connection
        from nodriver.core.tab import Tab
        if getattr(Tab, "_mcp_get_patched", False):
            return
        from nodriver import cdp

        original_get = Tab.get
        reattaches = hasattr(Connection, "attach")

        async def patched_get(self, url="chrome://welcome", new_tab=False, new_window=False):
            if new_tab or new_window or not self.browser:
                return await original_get(self, url, new_tab, new_window)
            await self.send(cdp.page.navigate(url))
            # attach() (0.50) and the sleep (0.48) were also what refreshed Tab.url. Briefly,
            # since the target only reports the new URL once the navigation commits. A
            # navigation to the URL the tab is already on has nothing to wait for: waiting
            # for the URL to change cost half a second on every reload by URL.
            before = str(getattr(self.target, "url", "") or "")
            for _ in range(10):
                try:
                    info = await self.send(cdp.target.get_target_info(self.target.target_id))
                except Exception:
                    break
                try:
                    self.target = info
                except AttributeError:  # a read-only property over _target, up to 0.48
                    self._target = info
                if info.url and (info.url != before or _same_page_url(info.url, str(url))):
                    break
                await asyncio.sleep(0.05)
            return self

        # Up to 0.48 the class refuses plain attribute assignment through its metaclass.
        type.__setattr__(Tab, "get", patched_get)
        type.__setattr__(Tab, "_mcp_get_patched", True)
        _STATUS["tab_get_no_fixed_wait"] = True
        if reattaches:
            _STATUS["tab_get_keeps_session"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["tab_get_keeps_session"] = f"{type(e).__name__}: {e}"


async def _click_with_button_masks(tab, x, y, button="left", buttons=None, modifiers=0,
                                   _until_event=None, hold_ms=None):
    """Tab.mouse_click with the `buttons` Chrome sends for a person: the pressed button's bit on
    the press, 0 on the release. nodriver sends buttons=1 on both for every button, so a right
    press claimed the left button was held (no pointerdown, pointerup or contextmenu followed).

    hold_ms: keep the button down that many milliseconds before the release (a person holds a
    click 60 to 150 ms; nodriver's own press and release are 1 ms apart). The release goes out
    also when the wait is cancelled, so a button is never left down."""
    from nodriver import cdp
    from . import held_input
    from .humanize import button_mask
    which = cdp.input_.MouseButton(button)
    modifiers |= held_input.modifiers(tab)  # Shift held with key_down is held for the click too
    await tab.send(cdp.input_.dispatch_mouse_event(
        "mousePressed", x=x, y=y, modifiers=modifiers, button=which,
        buttons=button_mask(which), click_count=1))
    try:
        if hold_ms:
            await asyncio.sleep(float(hold_ms) / 1000.0)
    finally:
        await asyncio.shield(tab.send(cdp.input_.dispatch_mouse_event(
            "mouseReleased", x=x, y=y, modifiers=modifiers, button=which,
            buttons=0, click_count=1)))


def _patch_position_follows_transforms() -> None:
    """Element.get_position reads the quad of a rotated element as a rectangle; see quad.py."""
    try:
        from . import quad
        quad.install()
        _STATUS["position_follows_transforms"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["position_follows_transforms"] = f"{type(e).__name__}: {e}"


def _patch_mouse_click_reports_pointer() -> None:
    """Tab.mouse_click tells agent_overlay where the press landed, for the click ring its bar
    can show, and refuses once the person took over. Sixteen places press through it; one
    wrapper here covers them all. A no-op for a browser without an overlay."""
    try:
        from nodriver.core.tab import Tab
        if getattr(Tab, "_mcp_click_reported", False):
            return

        async def mouse_click(self, x, y, *args, **kwargs):
            from . import presence
            await presence.before_input(self)  # refuses once the person took over
            with contextlib.suppress(Exception):
                presence.note_pointer(self, x, y, pressed=True)
            with contextlib.suppress(Exception):
                from . import recording
                recording.note_click(self, x, y)  # the ring record_start draws on its frames
            return await _click_with_button_masks(self, x, y, *args, **kwargs)

        type.__setattr__(Tab, "mouse_click", mouse_click)
        type.__setattr__(Tab, "_mcp_click_reported", True)
        _STATUS["mouse_click_reports_pointer"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["mouse_click_reports_pointer"] = f"{type(e).__name__}: {e}"


def _patch_fastmcp_keeps_text() -> None:
    """FastMCP parses a string as JSON unless the parameter is annotated exactly `str`.

    So http_request(data='{"a":1}') reached validation as a dict and failed, on all 154
    Optional[str] parameters, and 'null' silently became None: wait_for(text='null') slept
    instead of waiting. A parameter that accepts text keeps the text the caller sent.
    """
    try:
        import types
        import typing
        from mcp.server.fastmcp.utilities.func_metadata import FuncMetadata
        if getattr(FuncMetadata, "_mcp_keeps_text", False):
            return

        def text_only(annotation) -> bool:
            # str, or a Literal of strings: Optional[Literal["chrome", "brave"]] turned "null"
            # into None, which reads as "left out" and took the identity pin's browser.
            if annotation is str:
                return True
            return typing.get_origin(annotation) is typing.Literal and all(
                isinstance(a, str) for a in typing.get_args(annotation))

        def takes_text(annotation) -> bool:
            if typing.get_origin(annotation) not in (typing.Union, types.UnionType):
                return text_only(annotation)
            members = [a for a in typing.get_args(annotation) if a is not type(None)]
            # A union that also takes a list or dict still wants JSON parsed for it.
            return any(text_only(a) for a in members) and not any(
                typing.get_origin(a) in (list, dict) or a in (list, dict) for a in members)

        original = FuncMetadata.pre_parse_json

        def pre_parse_json(self, data):
            parsed = original(self, data)
            for name, field in self.arg_model.model_fields.items():
                if takes_text(field.annotation):
                    for key in (name, field.alias):
                        if key in data and isinstance(data[key], str):
                            parsed[key] = data[key]
            return parsed

        FuncMetadata.pre_parse_json = pre_parse_json
        FuncMetadata._mcp_keeps_text = True
        _STATUS["fastmcp_keeps_text"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["fastmcp_keeps_text"] = f"{type(e).__name__}: {e}"


def _patch_transaction_late_reply() -> None:
    """nodriver up to 0.48 dies on a reply to a call nobody is waiting for any more.

    A Transaction is a Future, and asyncio.wait_for cancels it on timeout. When Chrome answers
    later, set_result raises InvalidStateError inside the CDP listener and kills it, so every
    later call on that tab times out. One slow evaluate wedged the whole browser. Absent from
    0.50, where Transaction is no longer a Future and there is nothing to patch.
    """
    try:
        from nodriver.core.connection import Transaction
        if not issubclass(Transaction, asyncio.Future) or getattr(Transaction, "_mcp_late_reply", False):
            return
        original_call = Transaction.__call__

        def patched_call(self, **response):
            if self.done():
                return None
            return original_call(self, **response)

        Transaction.__call__ = patched_call
        Transaction._mcp_late_reply = True
        _STATUS["transaction_late_reply"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["transaction_late_reply"] = f"{type(e).__name__}: {e}"


async def _refresh_nobody_awaits(coro):
    try:
        return await coro
    except Exception:
        return None  # the browser went; the next call that needs the list asks again


def _patch_background_target_refresh() -> None:
    """nodriver starts update_targets() as a task nobody awaits, on every target event and in
    Browser.wait and Tab.sleep. When the browser has gone (each target of a closing browser
    sends one), it fails with ConnectionRefusedError, asyncio logs "Task exception was never
    retrieved", and FastMCP's Rich handler renders that traceback on the event loop: 1.1 to
    1.3 s each on the Windows runner, several per close. The idle reaper read the stall as
    idleness and closed a freshly spawned instance. Those tasks now end quietly; an
    update_targets that is awaited (_refresh_tabs) still raises.
    """
    try:
        import types

        from nodriver.core import browser as nd_browser
        from nodriver.core import tab as nd_tab

        class _Asyncio(types.ModuleType):
            def __getattr__(self, name):
                return getattr(asyncio, name)

            @staticmethod
            def create_task(coro, *args, **kwargs):
                if getattr(coro, "__qualname__", "").endswith("Browser.update_targets"):
                    coro = _refresh_nobody_awaits(coro)
                return asyncio.create_task(coro, *args, **kwargs)

        for module in (nd_browser, nd_tab):
            current = getattr(module, "asyncio", None)
            if getattr(current, "_mcp_shim", False):
                continue
            if current is not asyncio:
                raise RuntimeError(f"{module.__name__} has no asyncio module to wrap")
            shim = _Asyncio("asyncio")
            shim._mcp_shim = True
            module.asyncio = shim
        _STATUS["background_target_refresh"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["background_target_refresh"] = f"{type(e).__name__}: {e}"


def _patch_no_remote_allow_origins() -> None:
    """Drop the --remote-allow-origins=* nodriver adds to every launch.

    Measured on Chrome 157 and Brave 157: with it, a page on a local origin (another dev server,
    a file:// page) that learns the browser's websocket URL can open it and drive the browser;
    without it Chrome answers 403 to any websocket carrying an Origin header. No CDP client of this
    package (nodriver, the quit watcher, keep_alive's close, block_ads, the Turnstile sidecar) sends
    an Origin, and Chrome accepts those. It does nothing against a local process, which sends no
    Origin either. A caller who passes --remote-allow-origins in extra_args keeps it.
    """
    try:
        from nodriver.core.config import Config
        original = Config.__call__
        if getattr(original, "_mcp_no_allow_origins", False):
            _STATUS["no_remote_allow_origins"] = True
            return

        def __call__(self):
            args = original(self)
            if "--remote-allow-origins=*" in (self._browser_args or []):
                return args  # asked for by the caller (nodriver lists it once)
            return [a for a in args if a != "--remote-allow-origins=*"]

        __call__._mcp_no_allow_origins = True
        Config.__call__ = __call__
        _STATUS["no_remote_allow_origins"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["no_remote_allow_origins"] = f"{type(e).__name__}: {e}"


# Environment variables for the Chrome that nodriver.start spawns in this context, or None. Set only
# around one start (server._start_chrome), so other launches and other subprocesses are untouched.
CHROME_ENV: contextvars.ContextVar = contextvars.ContextVar("mcp_chrome_env", default=None)
# True around the start of a keep_alive browser: it gets a process group of its own. A client that
# waits 2 s for this server to leave and then signals its whole group (the Python MCP SDK) ended
# the browser that was to stay.
CHROME_OWN_GROUP: contextvars.ContextVar = contextvars.ContextVar("mcp_chrome_own_group", default=False)


def _patch_chrome_process_env() -> None:
    """Let one launch give its Chrome process environment variables (CHROME_ENV).

    nodriver spawns Chrome with asyncio.create_subprocess_exec and no env, so the browser inherits
    this server's. A pinned timezone goes in as TZ: measured on Chrome 158, the CDP timezone
    override reaches the page and its workers but not a cross-site iframe, which kept the machine's
    zone; TZ gave page, worker and cross-site iframe the same zone. With CHROME_ENV unset the call
    is passed through as it was.
    """
    try:
        original = asyncio.create_subprocess_exec
        if getattr(original, "_mcp_chrome_env", False):
            _STATUS["chrome_process_env"] = True
            return

        async def create_subprocess_exec(*args, **kwargs):
            extra = CHROME_ENV.get()
            if extra and "env" not in kwargs:
                kwargs["env"] = {**os.environ, **extra}
            if CHROME_OWN_GROUP.get() and os.name == "posix":
                kwargs.setdefault("start_new_session", True)
            return await original(*args, **kwargs)

        create_subprocess_exec._mcp_chrome_env = True
        asyncio.create_subprocess_exec = create_subprocess_exec
        _STATUS["chrome_process_env"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["chrome_process_env"] = f"{type(e).__name__}: {e}"


# Set around a start that spawns Chrome (server._start_chrome): how long the first question to
# its debugging port keeps asking. None elsewhere, so connecting to a running Chrome is unchanged.
SPAWN_POLL: contextvars.ContextVar = contextvars.ContextVar("mcp_spawn_poll", default=None)


def _patch_devtools_port_poll() -> None:
    """Ask a starting Chrome for its debugging port every 30 ms rather than every 0.5 s.

    Browser.start sleeps 0.25 s, asks /json/version, and sleeps 0.5 s after each failure, so a
    Chrome ready just after a question waited up to half a second for the next one. The first
    question of a spawn now keeps asking for SPAWN_POLL seconds. Chrome that never answers still
    ends in nodriver's own "Failed to connect", which _start_chrome handles as before.
    """
    try:
        from nodriver.core import browser as nodriver_browser

        original = nodriver_browser.HTTPApi.get
        if getattr(original, "_mcp_polls_spawn", False):
            _STATUS["devtools_port_poll"] = True
            return

        async def get(self, endpoint):
            window = SPAWN_POLL.get()
            if window is None or endpoint != "version" or getattr(self, "_mcp_polled", False):
                return await original(self, endpoint)
            self._mcp_polled = True
            deadline = time.monotonic() + window
            while True:
                try:
                    return await original(self, endpoint)
                except Exception:
                    if time.monotonic() >= deadline:
                        raise
                    await asyncio.sleep(0.03)

        get._mcp_polls_spawn = True
        nodriver_browser.HTTPApi.get = get
        _STATUS["devtools_port_poll"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["devtools_port_poll"] = f"{type(e).__name__}: {e}"


_CAPTURE_LOCKS: dict = {}


def capture_lock(conn) -> asyncio.Lock:
    """The lock one tab's Page.captureScreenshot calls go through, one per CDP target (and per event loop).

    Chrome 159 measured: two clipped captures of one tab that overlap leave the tab's view at the size of
    one clip (80x80), for good: every later screencast frame and capture of that tab is that size until the
    page navigates. One capture at a time is safe, and a capture during a screencast only makes its frames
    that size while it runs.

    A caller that gives up (a time limit, a cancelled call) does not end the capture in Chrome. The lock was let go
    with the caller, the next capture overlapped the one still running, and the view then stayed shifted by the
    clip's corner, at its normal size: every later picture of the tab was off by that. So the lock is held until
    Chrome has answered (_capture_alone).
    """
    target = getattr(conn, "target", None)
    key = str(getattr(target, "target_id", None) or id(conn))
    loop = asyncio.get_running_loop()
    held = _CAPTURE_LOCKS.get(key)
    if held is None or held[0] is not loop:
        held = _CAPTURE_LOCKS[key] = (loop, asyncio.Lock())
    return held[1]


def forget_capture_locks(keys) -> None:
    for key in keys:
        _CAPTURE_LOCKS.pop(str(key), None)


_CAPTURE_ANSWER_S = 20.0    # a page that never answers must not hold the lock for good
_CAPTURES_LEFT: set = set()     # captures whose caller is gone: the loop itself keeps only weak references


async def _capture_alone(conn, start):
    """Run the capture `start()` begins with the tab's lock held until Chrome answers, also when the caller gives up."""
    lock = capture_lock(conn)
    await lock.acquire()
    task = asyncio.ensure_future(start())
    try:
        result = await asyncio.shield(task)
    except BaseException:
        if task.done():
            lock.release()
            raise

        async def rest() -> None:
            try:
                await asyncio.wait({task}, timeout=_CAPTURE_ANSWER_S)
            finally:
                lock.release()
                if not task.done():
                    task.cancel()
                elif not task.cancelled():
                    task.exception()        # read, so that nothing is logged about a result nobody waits for
        left = asyncio.ensure_future(rest())
        _CAPTURES_LEFT.add(left)
        left.add_done_callback(_CAPTURES_LEFT.discard)
        raise
    lock.release()
    return result


def _patch_serial_captures() -> None:
    """One Page.captureScreenshot at a time per tab. Several wait_for_pixel calls on one tab each took clipped
    captures at once and left the tab's view at one clip's size (see capture_lock)."""
    try:
        from nodriver.core.connection import Connection
        if getattr(Connection.send, "_mcp_serial_capture", False):
            return
        original = Connection.send

        async def send(self, cdp_obj, *args, **kwargs):
            code = getattr(cdp_obj, "gi_code", None)
            name = getattr(code, "co_name", "")
            if name == "dispatch_mouse_event":
                sent = getattr(getattr(cdp_obj, "gi_frame", None), "f_locals", None) or {}
                if sent.get("type_") == "mouseWheel":
                    from . import page_masks
                    page_masks.note_wheel(self)
            if name != "capture_screenshot":
                return await original(self, cdp_obj, *args, **kwargs)
            from . import page_masks
            params = dict(getattr(getattr(cdp_obj, "gi_frame", None), "f_locals", None) or {})
            early = page_masks.capture_start(self)      # None unless a page mask applies to this tab
            try:
                result = await _capture_alone(self, lambda: original(self, cdp_obj, *args, **kwargs))
            except BaseException:
                if early is not None:
                    early.cancel()
                raise
            if early is None:
                return result
            return await page_masks.after_capture(self, params, result, early)

        send._mcp_serial_capture = True  # type: ignore[attr-defined]
        type.__setattr__(Connection, "send", send)    # the class refuses plain assignment through its metaclass
        _STATUS["serial_captures"] = True
    except Exception as e:  # never block server startup on patch failure
        _STATUS["serial_captures"] = f"{type(e).__name__}: {e}"


def _patch_enabling_a_domain_never_blocks() -> None:
    """Up to nodriver 0.48 every command first enables the domains that have handlers and waits for each answer.

    A page that cannot answer (crashed, or its script never ends) then held back even Page.navigate, which needs
    no page. And that wait ends in `finally: continue`, which swallows the cancellation, so asyncio.wait_for
    around any command never returned: every time limit in this project was void on such a page. Here the enable
    is sent ahead of the command and its answer is read later; Chrome handles commands in the order sent.
    """
    try:
        from nodriver import cdp
        from nodriver.core import util
        from nodriver.core.connection import Connection
        if not hasattr(Connection, "_register_handlers"):   # 0.50 has no such step
            return
        from nodriver.core.connection import Transaction
        on_already = (cdp.target, cdp.storage, cdp.input_)

        async def _register_handlers(self):
            wanted = []
            for event_type in list(self.handlers):
                if not self.handlers[event_type]:
                    self.handlers.pop(event_type)
                    continue
                domain = util.cdp_get_module(event_type.__module__) if isinstance(event_type, type) else None
                wanted.append(domain)
                if domain in self.enabled_domains or domain in on_already or not hasattr(domain, "enable"):
                    continue
                tx = Transaction(domain.enable())
                tx.id = next(self.__count__)
                self.mapper[tx.id] = tx
                self.enabled_domains.append(domain)

                def answered(done, domain=domain):
                    if (done.cancelled() or done.exception()) and domain in self.enabled_domains:
                        self.enabled_domains.remove(domain)     # the next command tries again

                tx.add_done_callback(answered)
                _hold(asyncio.create_task(self.websocket.send(tx.message)))
            for domain in [d for d in self.enabled_domains if d not in wanted]:
                self.enabled_domains.remove(domain)

        type.__setattr__(Connection, "_register_handlers", _register_handlers)
        _STATUS["enabling_a_domain_never_blocks"] = True
    except Exception as e:
        _STATUS["enabling_a_domain_never_blocks"] = f"{type(e).__name__}: {e}"


_SENDING: set = set()


def _hold(task) -> None:
    """Keep a task nobody awaits alive until it ends, and read its error."""
    _SENDING.add(task)

    def ended(done):
        _SENDING.discard(done)
        if not done.cancelled():
            done.exception()

    task.add_done_callback(ended)


def _patch_query_selector_without_the_tree() -> None:
    """Tab.query_selector fetched the whole DOM for one element: see refs.select_one. A lookup inside a
    node the caller passes keeps nodriver's own way."""
    try:
        from nodriver import Tab
        original = Tab.query_selector
        if getattr(original, "_mcp_patched", False):
            return

        async def query_selector(self, selector, _node=None):
            if _node:
                return await original(self, selector, _node)
            from .refs import select_one
            return await select_one(self, selector.strip())

        query_selector._mcp_patched = True
        type.__setattr__(Tab, "query_selector", query_selector)   # nodriver refuses a plain assignment
        _STATUS["query_selector_without_the_tree"] = True
    except Exception as e:
        _STATUS["query_selector_without_the_tree"] = f"{type(e).__name__}: {e}"


class _AsyncioWithSoundWaitFor:
    """The asyncio module as nodriver's connection module sees it, with Python 3.12's wait_for."""

    def __getattr__(self, name):
        return getattr(asyncio, name)

    @staticmethod
    async def wait_for(fut, timeout):
        async with asyncio.timeout(timeout):
            return await fut


def _patch_listener_can_be_cancelled() -> None:
    """End nodriver's listener when it is cancelled (nodriver < 0.50 on Python 3.11).

    It loops over asyncio.wait_for(recv, 0.05), and Python 3.11's wait_for returns the message and
    drops the cancellation when both arrive together (fixed in 3.12). The listener then ran for
    ever: at stdin EOF asyncio waited for it, so the server never reached _stop_all_browsers and
    its client killed it at 4 s, 6 of 24 exits beside a loading page (22 Dec 2026). nodriver 0.50
    awaits recv itself.
    """
    name = "listener_can_be_cancelled"
    try:
        from nodriver.core import connection
        if sys.version_info < (3, 12) and "wait_for" in connection.Connection._listener.__code__.co_names:
            connection.asyncio = _AsyncioWithSoundWaitFor()
        _STATUS[name] = True
    except Exception as e:
        _STATUS[name] = f"{type(e).__name__}: {e}"


def apply_all() -> None:
    _patch_listener_can_be_cancelled()
    _patch_enabling_a_domain_never_blocks()
    _patch_query_selector_without_the_tree()
    _patch_chrome_process_env()
    _patch_devtools_port_poll()
    _patch_no_remote_allow_origins()
    _patch_fastmcp_keeps_text()
    _patch_background_target_refresh()
    _patch_transaction_late_reply()
    _patch_serial_captures()
    _patch_cookie_same_party()
    _patch_client_security_state()
    _patch_tab_get_keeps_session()
    _patch_mouse_click_reports_pointer()
    _patch_position_follows_transforms()
