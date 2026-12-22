"""History (go_back, go_forward, reload), tabs, and handing the browser to a person.

Moved out of server.py. navigate and the navigation helpers stay there because launch
paths and other tools share them; code here reaches them as _srv.<name> at call time,
so a test that patches server.<name> still reaches this code.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from typing import Any, Optional

from nodriver import Tab

from .. import downloads
from .. import held_input
from .. import page_watch
from .. import presence
from .. import server as _srv
from .._app import mcp
from ..helpers import err, get_url, ok
from ..state import BrowserState, connection_alive


# ══════════════════════════════════════════════════════════════════════════
# 2. NAVIGATION
# ══════════════════════════════════════════════════════════════════════════

# ── Navigation postconditions ─────────────────────────────────────────────
# Reporting the URL a caller ASKED for is the same class of lie as a click that
# reports "clicked" without hit-testing: browser_launch said it had loaded
# /admin while the tab had already been redirected to /, and every read after
# that described the wrong page with no way to tell. So every navigation entry
# point reports what was OBSERVED afterwards — final_url, the redirect chain,
# the document status, readyState — and marks a field `unmeasured` rather than
# guessing when it could not see it. An unmeasured status is never treated as a
# passing expect_status.


@mcp.tool()
async def tab_focus() -> str:
    """Bring the active tab's window to the OS foreground, to see what MCP is doing (it may be behind, or a
    separate fallback-profile window; see server_status).

    More: tool_help("tab_focus")
    """
    try:
        tab = BrowserState.active_tab()
        focused_actions = []
        try:
            await tab.activate()
            focused_actions.append("activate")
        except Exception as e:
            focused_actions.append(f"activate_failed:{type(e).__name__}")
        try:
            await tab.bring_to_front()
            focused_actions.append("bring_to_front")
        except Exception as e:
            focused_actions.append(f"front_failed:{type(e).__name__}")
        if not any(
            action in {"activate", "bring_to_front"}
            for action in focused_actions
        ):
            return err(
                "could not confirm that the browser was focused; "
                f"actions: {', '.join(focused_actions)}"
            )
        url, title = await _srv._page_facts_for_report(tab)
        profile = (
            BrowserState.current_profile_dir.name
            if BrowserState.current_profile_dir else "(default)"
        )
        hint = ""
        if profile.startswith("profile-pid"):
            hint = (
                "\nNOTE: MCP is using a per-PID profile fallback "
                f"({profile}) — this is a SEPARATE Chrome window from your "
                "personal Chrome. Look for the new window in Mission "
                "Control / Alt-Tab."
            )
        return ok(
            f"focused: {title!r} @ {url}\n"
            f"actions: {', '.join(focused_actions)}\n"
            f"profile: {profile}{hint}"
        )
    except Exception as e:
        return err(str(e))


NOT_IN_FRONT = "NOT the app in front: another app still is, so the person has to switch to this window"


async def _foreground_for_human(tab: Tab) -> list[str]:
    """Best-effort CDP + OS foregrounding for a local headed browser."""
    actions: list[str] = []
    try:
        await tab.activate()
        actions.append("tab activated")
    except Exception:
        pass
    try:
        await tab.bring_to_front()
        actions.append("window brought to front")
    except Exception:
        pass
    if sys.platform == "darwin":
        # Only this browser's own process, and checked: `open -a <Chrome.app>` activated whichever
        # Chrome macOS chose, and another project's browser came to the front instead.
        pid = _srv._browser_process_pid(BrowserState.browser)
        if pid:
            with contextlib.suppress(Exception):
                front = await asyncio.to_thread(_srv._frontmost_pid)
                if front is not None and front != pid:
                    await asyncio.to_thread(_srv._activate_pid, pid)
                    await asyncio.sleep(0.3)
                    front = await asyncio.to_thread(_srv._frontmost_pid)
                if front == pid:
                    actions.append("this browser is the app in front")
                elif front is not None:
                    actions.append(NOT_IN_FRONT)
    return actions


# ── Handing the browser to a person ───────────────────────────────────────
# Without the overlay's Done button a page change is the only evidence that a person finished,
# and a weak one. Shopee moves /buyer/login to /buyer/login/qr a moment after it loads, and a wait
# measured from the page at request_human_help answered "human handoff completed after 0.0s: page
# changed" (a research run of about 150 pages, Nov 2026). A page that moves by itself does so within
# HANDOFF_GRACE of the request, or of a wait_for_human with no request, and no person finishes a
# login that fast, so until then the baseline follows the page. A changed page counts only once it
# held HANDOFF_SETTLE: a redirect chain or a page still drawing itself is not a finished state.
# Neither number was measured: both are estimates of those two times, with room on each side.
HANDOFF_GRACE = 5.0
HANDOFF_SETTLE = 2.0
HANDOFF_POLL = 0.25  # seconds between reads while wait_for_human waits
# Durations (timeout, grace, settle, elapsed) run on one monotonic clock, so a change of the system
# time moves none of them; tests replace it and _pause, and nothing sleeps. Wall-clock time.time is
# kept for the stamps shared with the overlay process (asked_at, help_done, since).
_clock = time.monotonic
_pause = asyncio.sleep
TARGETS_AGAIN = 0.3  # seconds before a target list that came back empty or unread is read again


@mcp.tool()
async def request_human_help(objective: str, timeout: float = 300) -> str:
    """Hand a headed local browser to the human without blocking the MCP call.

    The caller should immediately follow this with wait_for_human, optionally
    naming a completion URL fragment or selector.
    """
    try:
        tab = BrowserState.active_tab()
        browser = BrowserState.browser
        if BrowserState.current_headless:
            return err(
                "human help unavailable: this browser is headless, so there is no "
                "window a person can operate. Close it and relaunch with headless=False, "
                "then call request_human_help again."
            )
        actions = await _foreground_for_human(tab)
        if not actions:
            return err(
                "human help unavailable: no foreground action succeeded, so the "
                "browser window could not be confirmed visible"
            )
        # The record (shared with the anti-bot tripwire's own requests) replaces the tab's earlier
        # one and shows in the overlay's bar when one runs.
        record = _srv._record_human_help(tab, objective, timeout, by="agent", clock=_clock(),
                                         baseline=await _srv._page_sig(tab),
                                         browser=browser)
        if record["asked_at"] is not None:
            how = ("Call wait_for_human next. The overlay's bar shows the request with a Done "
                   "button: the wait ends when the person presses it, or on done_url_contains or "
                   "done_selector. A page change alone does not end it.")
        else:
            how = ("Call wait_for_human(done_url_contains=... or done_selector=...). Without "
                   "either, a page change is weak evidence: it counts only "
                   f"{HANDOFF_GRACE:g}s after this request and once it held {HANDOFF_SETTLE:g}s, "
                   "and the request stays pending.")
        lead = ("Browser window raised, but it is not in the foreground" if NOT_IN_FRONT in actions
                else "Browser is visible and in the foreground")
        return ok(
            f"{lead} ({', '.join(actions) or 'focus requested'}).\n"
            f"Human: {objective}\n"
            f"When finished, leave the page in its completed state.\n{how}"
        )
    except Exception as e:
        return err(str(e))


def _pending_human_request() -> tuple[Any, str, dict, str]:
    """Choose one pending request across this instance's tabs, including popup targets."""
    browser = BrowserState.browser
    for key, request in _srv._HUMAN_HELP.items():
        if request["browser"] is browser and request["instance_id"] == BrowserState.current_instance_id:
            tab = _srv._tab_for_target(key)
            note = "" if tab else f"request {request['request_id']} targets unavailable tab {key}"
            return tab, key, request, note
    active = BrowserState.active_tab()
    return active, _srv._target_key(active), {}, ""


@mcp.tool()
async def wait_for_human(
    timeout: Optional[float] = None,
    done_url_contains: Optional[str] = None,
    done_selector: Optional[str] = None,
) -> str:
    """Wait for objective evidence that a handoff to the person finished (after request_human_help).

    timeout: seconds (default: the handoff's, else 300). done_url_contains, done_selector: finish when seen.
    With the overlay bar, the person's Done or Resume (or a signal) ends it; the bar shows Done
    even with overlay_bar off. Without it, a page change is weak evidence: it counts only 5s after request_human_help and
    once it held 2s, and the result says what changed. A timeout is an error, the request stays pending.

    More: tool_help("wait_for_human")
    """
    try:
        tab, key, request, selection_note = _pending_human_request()
        if request and tab is None:
            # nodriver 0.50 learns new targets only after update_targets; refresh once before
            # concluding that a popup request's target is unavailable.
            if await _srv._refresh_tabs():
                tab = _srv._tab_for_target(key)
            if tab is None:
                return err(f"wait_for_human: {selection_note}; no active tab was used")
        unasked = (f"{selection_note}; no handoff was pending on this tab (request_human_help was not "
                   "called), so this only says the page changed after wait_for_human started") if not request else selection_note
        # None means "inherit". Keying off the literal 300 would silently
        # override a caller who genuinely asked for 300 seconds.
        if timeout is None:
            timeout = (
                float(request["timeout"])
                if "timeout" in request
                else 300.0
            )
        # agent_overlay: Done in the bar, or Resume agent after Take over, ends the wait. While
        # the person holds the browser their own clicks change the page, so a change is no answer.
        browser = BrowserState.browser
        if request and request.get("was_shown") and request.get("shown_at") is None:
            # A timeout took the request off the bar, so the person never saw "Your help is
            # needed" while the agent did something else: this wait shows it again. A request
            # that never reached a bar stays without one, even if an overlay runs by now.
            shown = presence.show_again(browser, str(request.get("objective") or ""),
                                        request.get("request_id"))
            if shown is not None:
                request["shown_at"] = shown
        presence.waiting_for_person(browser, True)  # the bar: "The agent is waiting for you"
        try:
            return await _wait_for_human_loop(
                tab, key, browser, request, unasked, timeout, done_url_contains, done_selector)
        finally:
            presence.waiting_for_person(browser, False)
    except Exception as e:
        return err(str(e))


def _page_key(sig: dict) -> tuple:
    return (sig.get("url"), sig.get("nodes"), sig.get("len"), sig.get("hash"))


class _ChangeWatch:
    """wait_for_human's page-change rule, used when nothing stronger can answer. Until
    `grace_until` the baseline follows the page. After it, a page that differs from the baseline
    counts once it stayed the same for HANDOFF_SETTLE: its URL when that changed (a page the
    person reached may go on drawing, a feed or a clock, and would otherwise never count), else
    its content. `content_moved` says the content did not hold while the URL did, and the result
    says so: only the URL held then."""

    def __init__(self, baseline: Optional[dict], grace_until: float):
        self.baseline = baseline or None
        self.grace_until = grace_until
        self.current: dict = {}
        self.pending: Optional[tuple] = None  # (what has to hold, since when, the page then)
        self.content_moved = False
        self.read_once = False
        self.differed_at_first_read = False

    def changed(self, sig: Optional[dict], now: float) -> bool:
        first, self.read_once = not self.read_once, True
        if not sig:  # unreadable, as during a navigation: nothing has held
            self.pending = None
            return False
        if now < self.grace_until or not self.baseline:
            self.baseline, self.pending = sig, None
            return False
        if _page_key(sig) == _page_key(self.baseline):
            self.pending = None
            return False
        self.differed_at_first_read = self.differed_at_first_read or first
        held = (("url", sig.get("url")) if sig.get("url") != self.baseline.get("url")
                else ("content",) + _page_key(sig))
        if self.pending is None or self.pending[0] != held:
            self.pending, self.content_moved = (held, now, _page_key(sig)), False
        elif _page_key(sig) != self.pending[2]:
            self.content_moved = True
        self.current = sig
        return now - self.pending[1] >= HANDOFF_SETTLE


BAR_ENDED = ("the overlay's bar showed this request but ended during the wait (its process exited "
             "and could not be started again), so the person had no Done button")


async def _tab_listed(browser, tab) -> Optional[bool]:
    """Whether Chrome lists the tab's page; None when the list could not be read or came back
    empty, which proves nothing (a page moving between renderer processes is not the tab closing)."""
    try:
        pages = await asyncio.wait_for(_srv._page_targets(browser), timeout=2)
    except Exception:
        return None
    if not pages:
        return None
    key = _srv._target_key(tab)
    return any(target_id == key for target_id, _url in pages)


async def _gone(tab, browser) -> Optional[str]:
    """Why the page can no longer answer, or None: the browser quit or lost its connection, or a
    non-empty list of Chrome's pages, read now or once more after TARGETS_AGAIN, lacks the tab.
    Asked only once a read of the page failed; unknown is not gone, and the wait goes on."""
    if browser is None:
        return "no browser is attached any more"
    up = (connection_alive(browser) if getattr(browser, "_process", None) is None
          else not getattr(browser, "stopped", True))
    if not up:
        return "the browser is gone (its process ended or its connection closed)"
    listed = await _tab_listed(browser, tab)
    if listed is None:
        await _pause(TARGETS_AGAIN)
        listed = await _tab_listed(browser, tab)
    if listed is False:
        return "the tab is gone (Chrome listed its pages and this one was not among them)"
    return None


def _weak_change(request: dict, watch: _ChangeWatch, elapsed: float, unasked: str,
                 bar_ended: bool = False) -> str:
    """A page change, said as what it is: what changed, that the page may have done it, and that
    the request is still open (only the bar's answer, a selector or a URL close it)."""
    before, after = watch.baseline or {}, watch.current
    if before.get("url") != after.get("url"):
        what = f"the URL went from {before.get('url')!r} to {after.get('url')!r}"
    else:
        what = (f"the page's content changed at {after.get('url')!r} (elements {before.get('nodes')} "
                f"to {after.get('nodes')}, HTML length {before.get('len')} to {after.get('len')})")
    held = (f"; the URL held {HANDOFF_SETTLE:g}s but the content did not (it kept changing)"
            if watch.content_moved else f", and it held {HANDOFF_SETTLE:g}s")
    text = (f"page changed after {elapsed}s, weak evidence only: {what}{held}{unasked}. That can "
            "be the page itself (a redirect, a timer, an ad), not the person.")
    if watch.differed_at_first_read:
        text += " It already differed at this wait's first read, so when it changed is not known."
    if bar_ended:
        text += f" It counted because {BAR_ENDED}."
    if request:
        # The next wait measures from the page as reported here; the request keeps its asked
        # time, so a Done pressed later is still heard.
        request["baseline"] = after
        text += (" The request for help stays pending: read the page to judge it. A later "
                 "wait_for_human still counts as this handoff, and done_selector or "
                 "done_url_contains confirms it.")
    return ok(text)


async def _wait_for_human_loop(tab, key, browser, request, unasked, timeout,
                               done_url_contains, done_selector) -> str:
    """wait_for_human's wait, while the bar says the agent is waiting."""
    started = _clock()
    shown_at = request.get("shown_at")  # the bar's current showing of the request, if any
    asked_since = float(shown_at or request.get("requested_at") or time.time())
    grace_from = request.get("requested_clock")
    watch = None if done_url_contains or done_selector else _ChangeWatch(
        request.get("baseline"), (started if grace_from is None else grace_from) + HANDOFF_GRACE)
    selector_expr = (
        "(() => JSON.stringify({hit: !!document.querySelector(%s)}))()"
        % json.dumps(done_selector)
        if done_selector else None
    )

    # Whether the request reached the overlay's bar, and whether the overlay then ended for good
    # during this wait. While it runs (started again if its process exited) the person has Done,
    # so the page is not even read; only once it cannot come back may a page change count.
    reached, overlay_ended, bar_ended = shown_at is not None, False, False

    def done(text: str) -> str:
        """Strong evidence: close only this request's bar and record."""
        if request:
            if _srv._HUMAN_HELP.get(key) is not request:
                return err(f"request {request['request_id']} is no longer pending; no answer was taken")
            del _srv._HUMAN_HELP[key]
            presence.end_help(browser, request["request_id"])
        return ok(text)

    async def stopped(elapsed: float) -> Optional[str]:
        """The error ending a wait whose browser or tab is gone, or None while they are there: the
        person's answer can no longer come, so this is never any kind of success."""
        why = await _gone(tab, browser)
        if why is None:
            return None
        if presence.shows_request(browser, shown_at, request.get("request_id") if request else None):
            presence.end_help(browser, request.get("request_id") if request else None)
        dropped = " The request for help was dropped with it." if request else ""
        if request and _srv._HUMAN_HELP.get(key) is request:
            del _srv._HUMAN_HELP[key]
        return err(f"wait_for_human stopped after {elapsed}s: {why}, so no answer from the person "
                   f"can come and nothing was completed.{dropped}")

    while _clock() - started < max(0.0, timeout):
        elapsed = round(_clock() - started, 2)
        # The bar first, once per pass and before anything else: an overlay whose process exited
        # is started again here, also while the person holds the browser or a selector or URL is
        # awaited (their Done and Resume agent are on it).
        bar = None
        if not overlay_ended:
            state = presence.keep_running(browser)  # None: this browser has no overlay
            overlay_ended = state == "ended" or (reached and state is None)
            if state == "running" and reached:
                bar = presence.bar_state(browser, shown_at, request.get("request_id"))  # "shown" or "replaced"
            elif state == "waiting" and reached:
                bar = "waiting"  # its overlay may come back: no page verdict meanwhile
        bar_ended = reached and overlay_ended
        if request.get("replaced_by") or bar == "replaced":
            return err(f"wait_for_human: request {request.get('request_id')} was replaced; no answer was taken")
        answer = presence.answered(browser, asked_since, request.get("request_id") if request else None)
        if answer:
            return done(f"human handoff completed after {elapsed}s: the person pressed "
                        + ("Done in the overlay's bar" if answer == "done"
                           else "Resume agent in the overlay's bar, handing the browser back"))
        if presence.holds(browser):
            if overlay_ended:
                # The hold is the overlay's last word, and nothing can show Resume agent any more:
                # waiting on it would wait on a button nobody has.
                pending = " The request for help stays pending." if request else ""
                return err(f"wait_for_human stopped after {elapsed}s: the person took over this "
                           "browser, and its overlay ended (its process exited and could not be "
                           "started again), so Resume agent is no longer available. Ask the person "
                           "in the chat whether they are done; browser_launch(agent_overlay=False) "
                           f"releases the browser.{pending}")
            await _pause(HANDOFF_POLL)
            continue
        if done_url_contains:
            try:
                current_url = await get_url(tab)  # "" when unread; a lost connection raises
            except Exception:
                current_url = ""
            if not current_url and (ended := await stopped(elapsed)):
                return ended
            if done_url_contains in current_url:
                return done(f"human handoff completed after {elapsed}s: URL contains "
                            f"{done_url_contains!r}{unasked}")
        if selector_expr:
            try:
                value = await tab.evaluate(selector_expr, return_by_value=True)
            except Exception:
                if ended := await stopped(elapsed):
                    return ended
                raise
            value = value.value if hasattr(value, "value") and not isinstance(value, str) else value
            if value and bool(json.loads(value).get("hit")):
                return done(f"human handoff completed after {elapsed}s: selector "
                            f"{done_selector!r} appeared{unasked}")
        # While the bar shows the request the person has its Done button, so a page change is
        # no answer: the page may move by itself, and the person's own steps change it.
        if watch is not None and bar not in ("shown", "waiting"):
            sig = await _srv._page_sig(tab)
            if not sig and (ended := await stopped(elapsed)):
                return ended
            if watch.changed(sig, _clock()):
                return _weak_change(request, watch, elapsed, unasked, bar_ended)
        await _pause(HANDOFF_POLL)
    # The request stays pending here: the person may still be at it, and the next wait counts as
    # the handoff (dropping it made that wait say request_human_help had not been called). The bar
    # stops asking, though, so the person never reads "Your help is needed" while the agent does
    # something else; the next wait_for_human shows the request again.
    on_bar = presence.shows_request(browser, shown_at, request.get("request_id") if request else None)
    if request:
        request["shown_at"] = None
        if on_bar:
            presence.end_help(browser, request.get("request_id"))
    if not request:
        after = (" Call request_human_help if the person still needs to act: no handoff was "
                 "pending on this tab.")
    elif on_bar:
        after = (" The bar no longer shows the request. It stays pending here: wait_for_human "
                 "shows it in the bar again and counts it as this handoff (a Done counts from "
                 "then on), or request_human_help asks anew.")
    else:
        after = (" The request for help stays pending: call wait_for_human again to keep "
                 "waiting, or request_human_help to ask anew.")
    if presence.holds(browser):
        return err(f"timeout after {timeout}s: the person still holds the browser (Take over "
                   f"in the overlay's bar) and has not pressed Resume agent.{after if request else ''}")
    if done_url_contains or done_selector:
        watched = " and ".join(
            ([f"the URL never contained {done_url_contains!r}"] if done_url_contains else [])
            + ([f"selector {done_selector!r} never appeared"] if done_selector else []))
        if bar_ended:
            watched += f", and {BAR_ENDED}"
        elif on_bar:
            watched += ", and the person did not press Done in the overlay's bar"
    elif on_bar:
        watched = ("the person did not press Done in the overlay's bar (a page change does not "
                   "end this wait while the bar shows the request)")
    elif bar_ended:
        watched = f"{BAR_ENDED}, and no page change held {HANDOFF_SETTLE:g}s after that"
    else:
        watched = (f"no page change held {HANDOFF_SETTLE:g}s (a change within "
                   f"{HANDOFF_GRACE:g}s of " + ("request_human_help" if request else "this call")
                   + " is taken as the page's own)")
    return err(f"timeout after {timeout}s waiting for human completion: {watched}.{after}")


async def _history_step(tab, step: int) -> None:
    """Go one entry back or forward and return once Chrome shows that entry. Chrome is asked, not the page:
    history.back() needs a page that answers, does nothing at the end of the history, and returns before the move."""
    from nodriver.cdp import page as cdp_page
    index, entries = await tab.send(cdp_page.get_navigation_history())
    wanted = index + step
    if not 0 <= wanted < len(entries):
        raise RuntimeError(f"this tab has no page to go {'back' if step < 0 else 'forward'} to; it stayed where it was")
    await tab.send(cdp_page.navigate_to_history_entry(entries[wanted].id_))
    while True:
        with contextlib.suppress(Exception):    # "Not attached to an active page" while the pages change over
            if (await tab.send(cdp_page.get_navigation_history()))[0] == wanted:
                return
        await asyncio.sleep(0.05)


async def _loader_of(tab) -> str:
    """The id of the document the tab shows now; a reload gives the same address a new one."""
    from nodriver.cdp import page as cdp_page
    # Not wait_for: Python 3.11's drops a cancel that arrives in the step the answer does, and the loop below never ends.
    async with asyncio.timeout(2.0):
        tree = await tab.send(cdp_page.get_frame_tree())
    return str(tree.frame.loader_id)


async def _reload_until_committed(tab, doc_state: dict) -> None:
    """Reload and return once the new document is there. Page.reload answers within 3 to 27 ms, and a readyState read
    just after it can still be the old document's "complete" (5 of 20 reloads of one site): the tool then came back
    with status unmeasured, and the next step acted on a page that had only begun to load."""
    before = ""
    with contextlib.suppress(Exception):    # a page that cannot answer is what a reload is for
        before = await _loader_of(tab)
    await tab.reload()
    while before:
        if doc_state.get("failure") or doc_state.get("status") in (204, 205):
            return      # no new document comes: the page stays, or Chrome shows its own error page
        with contextlib.suppress(Exception):
            if await _loader_of(tab) != before:
                return
        await asyncio.sleep(0.03)


async def _history_navigation(
    action: str,
    move,
    requested_url: Optional[str],
    expect_url: Optional[str],
    expect_status: Optional[int],
    tool: str = "go_back",
) -> str:
    """Shared body for go_back / go_forward / reload.

    The commit phase is bounded by 30 seconds. If the page has not committed, the server stops the
    load and says whether that stop was confirmed; if it cannot confirm the stop, the result says the
    tab may still be loading. A response that arrives just after the bound and is proved loaded is
    reported as success with a note. Load completion remains best-effort afterwards.

    History moves are navigations like any other and get the same observed
    postconditions. A back/forward served from the back-forward cache emits no
    document request at all, so its status comes back explicitly unmeasured
    rather than silently absent.
    """
    if not BrowserState.is_up():
        return err(BrowserState.not_running())
    tab = BrowserState.active_tab()
    doc_state, disarm = await _srv._arm_document_watch(tab)
    try:
        await asyncio.wait_for(move(tab, doc_state), _srv.NAV_COMMIT_TIMEOUT)
        try:
            await _srv._wait_load_complete(tab, 10)
        except Exception:
            pass  # settle is best-effort; the postcondition probe is the truth
        doc = disarm()
        observed = await _srv._observe_navigation(tab, requested_url, doc)
        result = _srv._nav_result(
            action, observed, expect_url=expect_url, expect_status=expect_status,
        )
        trip = await _srv._tripwire_after_navigation(tab, observed, doc_state=doc)
        return await _srv._with_refused_note(tab, _srv._tripwire_render(trip, tool, result, asked_for=requested_url))
    except asyncio.TimeoutError:
        timeout_observation = await _srv._observe_navigation(tab, requested_url, doc_state)
        timeout_observation["commit_timeout_seconds"] = _srv.NAV_COMMIT_TIMEOUT
        if not _srv._nav_timeout_recovered(requested_url, timeout_observation):
            stopped = await _srv._stop_navigation_after_timeout(tab)
            timeout_observation["loading_stopped"] = stopped is True
            if stopped is False:
                timeout_observation["loading_stop_error"] = "Page.stopLoading failed"
            return _srv._nav_commit_timeout(action, timeout_observation)
        try:
            await _srv._wait_load_complete(tab, 10)
        except Exception:
            pass
        doc = disarm()
        observed = _srv._carry_nav_timeout_recovery(
            await _srv._observe_navigation(tab, requested_url, doc), timeout_observation)
        result = _srv._nav_result(
            action, observed, expect_url=expect_url, expect_status=expect_status,
        )
        trip = await _srv._tripwire_after_navigation(tab, observed, doc_state=doc)
        return _srv._tripwire_render(trip, tool, result, asked_for=requested_url)
    except Exception as e:
        return err(str(e))
    finally:
        disarm()


@mcp.tool()
async def go_back(
    expect_url: Optional[str] = None,
    expect_status: Optional[int] = None,
) -> str:
    """Go back in history. The commit phase is bounded by 30 seconds. If the page has not committed,
    the server stops the load and says whether that stop was confirmed; if it cannot confirm the stop,
    the result says the tab may still be loading. A response that arrives just after the bound and is
    proved loaded is reported as success with a note. Reports final_url / redirect_chain / status /
    ready_state observed afterwards; requested_url is null because history decides the destination.
    See navigate() for the expect_* rules."""
    return await _history_navigation(
        "Went back", lambda tab, _doc: _history_step(tab, -1), None, expect_url, expect_status, "go_back",
    )


@mcp.tool()
async def go_forward(
    expect_url: Optional[str] = None,
    expect_status: Optional[int] = None,
) -> str:
    """Go forward in history. The commit phase is bounded by 30 seconds. If the page has not committed,
    the server stops the load and says whether that stop was confirmed; if it cannot confirm the stop,
    the result says the tab may still be loading. A response that arrives just after the bound and is
    proved loaded is reported as success with a note. Reports the observed postconditions; see
    navigate() for the expect_* rules."""
    return await _history_navigation(
        "Went forward", lambda tab, _doc: _history_step(tab, 1), None, expect_url, expect_status, "go_forward",
    )


@mcp.tool()
async def reload(
    expect_url: Optional[str] = None,
    expect_status: Optional[int] = None,
) -> str:
    """Reload the active tab. The commit phase is bounded by 30 seconds. If the page has not committed,
    the server stops the load and says whether that stop was confirmed; if it cannot confirm the stop,
    the result says the tab may still be loading. A response that arrives just after the bound and is
    proved loaded is reported as success with a note. Reports the observed postconditions. See
    navigate() for the expect_* rules."""
    if not BrowserState.is_up():
        return err(BrowserState.not_running())
    tab = BrowserState.active_tab()
    try:
        before = await asyncio.wait_for(get_url(tab), 2.0)
    except Exception:   # a page that cannot answer is what a reload is for
        before = str(getattr(getattr(tab, "target", None), "url", "") or "")
    return await _history_navigation(
        "Reloaded", _reload_until_committed, before or None, expect_url, expect_status, "reload",
    )


# ══════════════════════════════════════════════════════════════════════════
# 7. TABS
# ══════════════════════════════════════════════════════════════════════════


# How long tab_list waits for one tab's page before reading Chrome's target list instead.
_TAB_READ_TIMEOUT = 2.0


def _unanswered_reason(tab) -> str:
    """Why a tab's page did not answer tab_list, as far as the server knows."""
    if page_watch.crashed(tab):
        return "this tab crashed; tab_select it, then navigate or reload opens a page in it again"
    found = _srv._OPEN_DIALOGS.get(_srv._target_key(tab))
    if found:
        return (f"page did not answer: a native {found['type']} dialog is open there "
                f"({found['message'][:60]!r}); tab_select it, then dialog_handle")
    return (f"page did not answer in {_TAB_READ_TIMEOUT:g} s: a native dialog is probably open "
            f"there (this server only watches tabs its tools have used, so it cannot answer "
            f"one in a tab it never touched; the person can, in the window), or the page is busy")


@mcp.tool()
async def tab_list() -> str:
    """List all open tabs with index, URL, title."""
    try:
        problem = await _srv._tab_list_problem()
        if problem:
            return err(problem)
        BrowserState.own_untracked()
        active = BrowserState.active_tab_index
        lines = [f"Active tab: {active}" if active >= 0 else
                 f"Active tab: none. {BrowserState.active_lost or 'tab_select picks one.'}"]
        for i, t in enumerate(BrowserState.tabs):
            # One combined evaluate per tab (was two: get_url + get_title). A native dialog in
            # a tab (often one a person opened, on a tab no tool has touched) freezes its page,
            # and an unbounded evaluate there hung tab_list for ever. Bounded, the row falls back
            # to what Chrome's target list says, which needs no renderer.
            note = ""
            try:
                r = await asyncio.wait_for(t.evaluate(
                    "JSON.stringify([window.location.href, document.title])",
                    return_by_value=True,
                ), timeout=_TAB_READ_TIMEOUT)
                r = r.value if hasattr(r, "value") and not isinstance(r, str) else r
                url, title = json.loads(r)
                url, title = (url or ""), (title or "")
            except asyncio.TimeoutError:
                info = getattr(t, "target", None)
                url, title = str(getattr(info, "url", "") or ""), str(getattr(info, "title", "") or "")
                note = f"  [{_unanswered_reason(t)}; URL and title from Chrome's target list]"
            except Exception:
                url, title = "", ""
            if BrowserState.opened_outside(t):
                key = _srv._target_key(t)
                note += ("  [not opened by this server; selected with tab_select]"
                         if key in BrowserState.adopted_targets else "  [not opened by this server]")
            marker = "*" if i == active else " "
            lines.append(f"{marker}[{i}] {title[:40]} | {url}{note}")
        return ok("\n".join(lines))
    except Exception as e:
        return err(str(e))


def _tab_new_mode(headless: bool, new_window: Optional[bool]) -> str:
    """'window' (its own window), 'tab' (a tab, headless) or 'behind' (a tab behind, headed).

    Headed defaults to its own window: a tab brought to the front activates Chrome, and a
    tab left behind reads as hidden unless _keep_painting_behind succeeds.
    """
    if new_window is None:
        new_window = not headless
    if new_window:
        return "window"
    return "tab" if headless else "behind"


async def _behind_note(browser, new_tab, before_tab, emulation_error: Optional[str]) -> str:
    """Where a tab opened behind another one ended up, and what its page reads."""
    new_window = await _srv._window_of(browser, new_tab)
    old_window = await _srv._window_of(browser, before_tab) if before_tab is not None else None
    if new_window is not None and old_window is not None and new_window != old_window:
        place = "in another existing window, behind its current tab (Chrome picks the window)"
    elif new_window is not None and old_window is not None:
        place = "in the same window, behind the tab it shows"
    else:
        place = "behind the tab its window shows (Chrome would not say which window)"
    state = await _srv._page_visibility(new_tab)
    if state == "visible":
        return (f"{place}; the page reads as visible and has focus as far as it can tell "
                f"(focus emulation), while the window keeps showing the other tab")
    why = f" (focus emulation failed: {emulation_error})" if emulation_error else ""
    if state == "hidden":
        return (f"{place}; the page reads as hidden until it is shown{why}: tab_select with "
                f"focus=True or tab_focus shows it, and brings Chrome to the front")
    return f"{place}; its visibility could not be read{why}, so it may be hidden"


@mcp.tool()
async def tab_new(
    url: str = "about:blank",
    expect_url: Optional[str] = None,
    expect_status: Optional[int] = None,
    new_window: Optional[bool] = None,
) -> str:
    """Open a new tab and make it the active one for every later tool.

    The navigation commit is bounded by 30 seconds. If the page has not committed, the server stops
    the load and says whether that stop was confirmed; if it cannot confirm the stop, the result says
    the tab may still be loading. A response that arrives just after the bound and is proved loaded is
    reported as success with a note. Load completion is then best-effort. Reports the same observed
    postconditions as navigate().

    new_window: where it opens. Left unset: headed, its own window behind the app the
        person is using (in a browser the person opened from the Dock launcher: a tab of
        their window, as False); headless, a tab. True: its own window in both. False: a tab in
        an existing window. Headed, that tab stays behind the tab its window shows, so
        Chrome never comes to the front, and focus emulation keeps the page reading as
        visible (and focused). Chrome picks the window, usually the browser's first one
        rather than the active tab's, so the result says where it landed and what the
        page reads, and says so when the page reads as hidden.
    """
    try:
        if not BrowserState.browser:
            return err(BrowserState.not_running())
        browser = BrowserState.browser
        # A browser the person opened from the launcher: a tab of their window, unless the
        # caller says otherwise. A window of the agent's own lands exactly over theirs.
        if new_window is None and not BrowserState.current_headless and _srv._persons_browser(browser):
            new_window = False
        mode = _tab_new_mode(BrowserState.current_headless, new_window)
        before_tab = None
        if mode == "behind":
            with contextlib.suppress(Exception):
                before_tab = BrowserState.active_tab()
        # Headed, a foreground tab activates Chrome, and a background tab in the same window
        # is hidden from the page. Its own window behind the person's app is neither.
        if mode == "tab":
            new_tab = await browser.get("about:blank", new_tab=True)
        elif mode == "window":
            new_tab = await _srv._open_background_window(browser)
        else:
            new_tab = await _srv._open_background_tab(browser)
        # Apply the instance identity before the destination sees any script.
        await _srv._apply_fingerprint_to_tab(new_tab, BrowserState.current_fingerprint)
        emulation_error = await _srv._keep_painting_behind(new_tab) if mode == "behind" else None
        doc_state, disarm = await _srv._arm_document_watch(new_tab)
        armed = downloads.arm()
        try:
            timeout_observation = (await _srv._commit_navigation(new_tab, url, doc_state)
                                   if url != "about:blank" else None)
            if timeout_observation is not None and not timeout_observation.get("_commit_timeout_recovered"):
                timeout = timeout_observation
            else:
                timeout = None
                if url != "about:blank":
                    with contextlib.suppress(Exception):
                        await _srv._wait_load_complete(new_tab, 10)
                doc = disarm()
                observed = await _srv._explain_no_page(_srv._carry_nav_timeout_recovery(
                    await _srv._observe_navigation(new_tab, url, doc), timeout_observation), armed)
        finally:
            disarm()
        problem = await _srv._tab_list_problem()
        if problem:
            return err(f"a tab was opened, but {problem}")
        if new_tab not in BrowserState.tabs:
            return err("a tab was opened, but the browser's tab list does not show it, so it was "
                       "not made the active tab")
        BrowserState.own([new_tab])
        await _srv._watch_fedcm(new_tab)
        BrowserState.active_tab_index = BrowserState.tabs.index(new_tab)
        if timeout is not None:
            return _srv._with_data_url_note(_srv._nav_commit_timeout(
                f"Opened tab [{BrowserState.active_tab_index}], now active", timeout), url)
        if mode == "behind":
            where = await _behind_note(browser, new_tab, before_tab, emulation_error)
        elif mode == "window":
            where = ("in its own window" if BrowserState.current_headless
                     else "in its own window, behind the app in use")
        else:
            where = "as a tab"
        result = _srv._nav_result(
            f"opened tab [{BrowserState.active_tab_index}] {where}", observed,
            expect_url=expect_url, expect_status=expect_status,
        )
        if url == "about:blank":
            return result
        trip = await _srv._tripwire_after_navigation(new_tab, observed, doc_state=doc)
        return _srv._with_data_url_note(
            _srv._tripwire_render(trip, "tab_new", result, asked_for=url), url)
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def tab_select(index: int, focus: bool = False) -> str:
    """Make the tab at index (from tab_list) the one every later tool acts on.

    Does not raise the window, since that takes the keyboard from whatever the person is
    doing, so a headed browser may keep showing another tab. focus=True, or tab_focus,
    brings this one to the front.
    """
    try:
        problem = await _srv._tab_list_problem()
        if problem:
            return err(f"tab {index} not selected: {problem}")
        if index < 0 or index >= len(BrowserState.tabs):
            return err(f"tab {index} out of range: {len(BrowserState.tabs)} tab(s), "
                       f"0..{len(BrowserState.tabs) - 1}")
        chosen = BrowserState.tabs[index]
        BrowserState.active_tab_index = index
        BrowserState.active_lost = ""
        # Picking a tab by index is the explicit request that lets tools act on a tab this
        # server did not open; the result says so, since it may be the one a person is using.
        outside = ""
        if BrowserState.opened_outside(chosen):
            BrowserState.adopted_targets.add(_srv._target_key(chosen))
            outside = ("; this tab was not opened by this server (a person opened it, or a page "
                       "with no opener did), and tools now act on it because you selected it")
        if focus or BrowserState.current_headless:
            # Headless has no foreground to take, and an unselected tab there stops painting.
            await chosen.activate()
            return ok(f"switched to tab {index}{outside}")
        # Headed and left where it is: a tab behind another one in its window reads as hidden
        # unless tab_new kept it painting, and an agent must not take its page for a shown one.
        if await _srv._page_visibility(chosen) == "hidden":
            return ok(f"switched to tab {index}{outside}; its page reads as hidden, because another "
                      f"tab is shown in its window: focus=True or tab_focus shows it, and brings "
                      f"Chrome to the front")
        return ok(f"switched to tab {index}{outside}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def tab_close(index: Optional[int] = None) -> str:
    """Close tab at index (defaults to active)."""
    try:
        problem = await _srv._tab_list_problem()
        idx = index if index is not None else BrowserState.active_tab_index
        if problem:
            return err(f"tab {idx} not closed: {problem}")
        if idx < 0 or idx >= len(BrowserState.tabs):
            return err(f"tab {idx} out of range: {len(BrowserState.tabs)} tab(s), "
                       f"0..{len(BrowserState.tabs) - 1}")
        closed_tab = BrowserState.tabs[idx]
        if not BrowserState.acts_on(closed_tab):
            # Closing is the most destructive thing a tool does to a tab; a person's tab is closed
            # only after tab_select picked it.
            return err(f"tab {idx} not closed: {BrowserState.not_ours_note(idx, closed_tab)}")
        closing_active = idx == BrowserState.active_tab_index
        browser = BrowserState.browser
        marked = len(BrowserState.tabs) == 1
        if marked:
            # Said before the close: the quit watcher polls on its own and must never see this
            # browser empty without knowing a tool emptied it.
            _srv._window_watch_tool_closed(browser)
        # Keys and buttons held on this tab are let go while it still answers.
        released_input = await held_input.release_for_tab(closed_tab, "the tab was closed")
        try:
            await closed_tab.close()
        except Exception as e:
            # The mark must not outlive a close that did not happen: the watcher would then
            # wait on an empty browser for as long as this server runs. Only a target Chrome
            # no longer lists counts as closed; unknown takes the mark back.
            gone = await _target_gone(browser, closed_tab)
            if not gone:
                if marked:
                    _srv._window_watch_tool_closed_undo(browser)
                return err(f"tab {idx} not closed: {e}")
        try:
            _srv._clear_tab_scoped_state([closed_tab])
            # Target.closeTarget answers before the target is gone, and a list read in between
            # still holds it: the next tool then talked to a closing page and could hang.
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not await _target_gone(browser, closed_tab):
                await asyncio.sleep(0.05)
            await _srv._refresh_tabs()
            closed_key = _srv._target_key(closed_tab)
            still = BrowserState.active_tab_index
            active_key = (_srv._target_key(BrowserState.tabs[still])
                          if 0 <= still < len(BrowserState.tabs) else None)
            BrowserState.tabs = [t for t in BrowserState.tabs if _srv._target_key(t) != closed_key]
            if active_key is not None and active_key != closed_key:
                BrowserState.active_tab_index = next(
                    i for i, t in enumerate(BrowserState.tabs) if _srv._target_key(t) == active_key)
            if not BrowserState.tabs:
                _srv._window_watch_tool_closed(browser)
            if closing_active:
                # The tool closed it, so this is no outside close: take the tab now at its place
                # (or the last), as always, but never one this server did not open.
                BrowserState.active_lost = ""
                BrowserState.active_tab_index = _next_own_tab(min(idx, len(BrowserState.tabs) - 1))
            elif BrowserState.active_tab_index >= len(BrowserState.tabs):
                BrowserState.active_tab_index = max(0, len(BrowserState.tabs) - 1)
        except Exception as e:
            return err(f"closed tab {idx}, but reading the tabs afterwards failed: {e}; "
                       "tab_list reads them again")
        return ok(f"closed tab {idx}" + (f" [held input: {released_input}]" if released_input else ""))
    except Exception as e:
        return err(str(e))


def _next_own_tab(start: int) -> int:
    """The tab at `start` if the tools may act on it, else the nearest one they may; -1 for none."""
    tabs = BrowserState.tabs
    if start < 0 or not tabs:
        return 0 if not tabs else -1
    order = sorted(range(len(tabs)), key=lambda i: (abs(i - start), -i))
    for i in order:
        if BrowserState.acts_on(tabs[i]):
            return i
    BrowserState.active_lost = ("The active tab was closed, and every tab left was opened outside "
                                "this server. tab_new opens a tab of the agent's own; tab_select "
                                "picks one of the others to act on it on purpose.")
    return -1


async def _target_gone(browser, tab) -> bool:
    """True only when Chrome answered and no longer lists the tab's page."""
    try:
        pages = await asyncio.wait_for(_srv._page_targets(browser), timeout=2)
    except Exception:
        return False
    key = _srv._target_key(tab)
    return key is not None and all(target_id != key for target_id, _url in pages)


# Cookie, storage, IndexedDB and cache tools live in tools/storage.py. These two helpers
# stay here because tools across this file use them.
