"""Multi-instance browser management: spawn_browser, list_instances, instance_describe,
switch_instance, instance_release, close_instance and close_all_instances, with
_launch_browser_instance, the launch behind spawn_browser.

Moved out of server.py unchanged. What these share with browser_launch (starting Chrome, the
idle reaper, the window watch, keep_alive, the cookie move, the close helpers) stays in server.py
and is reached here as _srv.<name> at call time, so a test that patches server.<name> still
reaches the moved code. PROFILE_DIR, PROFILES_ROOT, ensure_dirs, chrome_lock_holder_pid and
find_chrome_binary are reached the same way, never imported here: tests patch them on server to
keep the launch away from the person's real data folder.
"""

import asyncio
import contextlib
import json
import time
from pathlib import Path
from typing import Any, Literal, Optional

from nodriver import Browser

from .. import server as _srv
from .._app import mcp
from .. import _app as _app_module
from .. import brave as brave_mode
from .. import instance_notes
from .. import keep_alive as _keep_alive
from .. import launch_lock
from .. import presence
from .. import antibot
from .. import tab_record
from ..helpers import err, ok
from ..state import (
    DEFAULT_IDLE_TIMEOUT,
    BrowserState,
    InstanceSnapshot,
    chrome_install_hint,
    find_external_chrome_pids,
)


def _instance_profile_path(
    instance_id: str,
    *,
    persistent: bool,
    privacy: bool,
    profile_dir_override: Optional[str],
    browser: str = "chrome",
) -> Optional[Path]:
    """Resolve the user-data dir actually passed to a named Chrome launch."""
    if privacy:
        return _srv._new_privacy_profile(instance_id)
    if profile_dir_override:
        return Path(profile_dir_override).expanduser()
    if not persistent:
        return None
    if browser == brave_mode.BRAVE:
        return brave_mode.instance_profile(_srv._brave_data_root(), instance_id)
    return _srv.PROFILE_DIR if instance_id == "main" else _srv.PROFILES_ROOT / instance_id


async def _launch_browser_instance(
    instance_id: str,
    url: str,
    headless: bool,
    proxy: Optional[str],
    user_agent: Optional[str],
    window_width: int,
    window_height: int,
    persistent: bool,
    lang: str,
    extra_args: Optional[list[str]],
    storage_state_path: Optional[str],
    idle_timeout: int,
    profile_dir_override: Optional[str] = None,
    fingerprint: Optional[dict] = None,
    privacy: bool = False,
    desc: str = "",
    restore_tabs: bool = False,
    keep_alive: Optional[bool] = None,
    ignored: Optional[list[str]] = None,
    browser: str = "chrome",
    vertical_tabs: Optional[str] = None,
    block_ads: Optional[bool] = None,
    brave_lean: Optional[bool] = None,
    agent_overlay: Optional[bool] = None,
    record_audio: bool = False,
) -> tuple[bool, str]:
    """Shared launcher for browser_launch + spawn_browser.

    Returns (success, message).
    """
    try:
        _srv._validate_instance_id(instance_id)
    except ValueError as e:
        return False, str(e)
    product, brave_executable, problem = brave_mode.check_request(browser, vertical_tabs)
    if problem:
        return False, problem
    profile_dir_override, extra_args, problem = _srv._profile_from_extra_args(
        profile_dir_override, extra_args, "profile_dir")
    if problem:
        return False, problem

    # Pre-flight: ensure Chrome is installed before calling nodriver
    chrome_path = brave_executable or _srv.find_chrome_binary()
    if chrome_path is None:
        return False, (
            "Chrome/Chromium not found on this system.\n"
            + chrome_install_hint()
            + "\n\nAfter installing, re-launch the MCP server."
        )

    _srv.ensure_dirs()

    if privacy and (profile_dir_override or any(
        (arg or "").startswith("--user-data-dir=") for arg in (extra_args or [])
    )):
        return False, "privacy mode cannot reuse profile_dir or --user-data-dir"
    if privacy:
        persistent = False
    req = _srv._LaunchRequest(
        url=url, headless=headless, proxy=proxy, user_agent=user_agent, window_width=window_width,
        window_height=window_height, lang=lang, extra_args=extra_args,
        storage_state_path=storage_state_path, testing_mode=False, auto_verify=False,
        user_data_dir=profile_dir_override, profile_directory=None, fingerprint=fingerprint,
        privacy=privacy, profile_conflict="fallback", expect_url=None, expect_status=None,
        profile_mode="default", restore_tabs=restore_tabs, keep_alive=keep_alive,
        vertical_tabs=vertical_tabs, block_ads=block_ads, brave_lean=brave_lean,
        agent_overlay=agent_overlay, product=product, brave_executable=brave_executable,
        record_audio=record_audio)
    plan = _srv._LaunchPlan(
        persistent=persistent, merged_extra_args=list(extra_args or []),
        explicit_udd=Path(profile_dir_override).expanduser() if profile_dir_override else None)
    try:
        plan.effective_proxy, plan.effective_fingerprint, plan.identity_source = await asyncio.to_thread(  # the Keychain can take a while to answer
            _srv._launch_identity, instance_id,
            proxy=proxy,
            user_agent=user_agent,
            fingerprint=fingerprint,
            privacy=privacy,
        )
    except Exception as e:
        return False, f"identity setup failed: {e}"

    # Determine profile dir per instance
    plan.profile_path = _instance_profile_path(
        instance_id,
        persistent=persistent,
        privacy=privacy,
        profile_dir_override=profile_dir_override,
        browser=product,
    )
    plan.privacy_profile = plan.profile_path if privacy else None
    if plan.profile_path is not None:
        settled = await _spawn_claim_profile(instance_id, req, plan, idle_timeout=idle_timeout,
                                             desc=desc, ignored=ignored)
        if settled is not None:
            return settled

    refused = await _spawn_prepare_profile(req, plan)
    if refused:
        return False, refused
    browser, ads_pending, worker_pending, refused = await _spawn_start_chrome(req, plan)
    if refused:
        return False, refused
    try:
        up = await _spawn_set_up(instance_id, req, plan, browser, ads_pending, worker_pending)
    except asyncio.CancelledError:
        # Nothing has registered this browser yet, so nothing else would ever end it.
        await _srv._safe_stop_browser(browser)
        await _srv._remove_privacy_profile(plan.privacy_profile)
        raise
    if isinstance(up, str):
        return False, up
    main_tab, doc_state, observed, initial_observed, slot_tabs, slot_active, restore_text = up
    _spawn_register(instance_id, req, plan, browser, slot_tabs, slot_active,
                    desc=desc, idle_timeout=idle_timeout)
    await _spawn_after_register(instance_id, req, plan, browser)
    if initial_observed is not None:
        return False, _srv._nav_commit_timeout_message(
            f"Browser instance {instance_id!r} is running; switch_instance({instance_id!r}) to use it. First page",
            initial_observed)
    return True, await _spawn_result(instance_id, req, plan, main_tab, doc_state, observed, restore_text)


async def _spawn_set_up(instance_id: str, req: Any, plan: Any, browser: Any, ads_pending: Any,
                        worker_pending: Any) -> Any:
    """Everything between the start and the registration. Returns an error text (the browser
    closed or stopped), or (first tab, its document response state, what the load observed, the
    observation of a navigation that never committed, tabs, selected, restore note)."""
    refused = await _spawn_ready_browser(instance_id, req, plan, browser, ads_pending, worker_pending)
    if refused:
        return refused
    first = await _spawn_first_page(instance_id, req, plan, browser)
    if isinstance(first, str):
        return first
    main_tab, doc_state, observed, initial_observed = first
    slot_tabs, slot_active, restore_text = [main_tab], 0, ""
    if req.restore_tabs and initial_observed is None:
        slot_tabs, slot_active, restore_text = await _spawn_restore_tabs(instance_id, req, plan,
                                                                         browser, main_tab)
    return main_tab, doc_state, observed, initial_observed, slot_tabs, slot_active, restore_text


async def _spawn_restore_tabs(instance_id: str, req: Any, plan: Any, browser: Any, main_tab: Any) -> tuple:
    """restore_tabs: the saved tabs reopen beside the first one. Returns (tabs, selected, note)."""
    try:
        tabs, active, report, summary = await _srv._reopen_saved_tabs(
            instance_id, browser, main_tab, plan.profile_path, req.privacy, req.headless,
            plan.effective_fingerprint, req.url, req.window_width, req.window_height)
        for tab in tabs:
            with contextlib.suppress(Exception):
                await _srv._watch_fedcm(tab)
        return tabs, active, f"{summary}\n{json.dumps({'restore_tabs': report}, indent=2, default=str)}"
    except Exception as e:
        return [main_tab], 0, f" [restore_tabs: failed: {_srv._exc_text(e)}]"


async def _spawn_result(instance_id: str, req: Any, plan: Any, main_tab: Any, doc_state: Any,
                        observed: dict, restore_text: str) -> str:
    """The successful spawn's text."""
    # The first page as the tripwire sees it (antibot_tripwire): spawn_browser observes no
    # auto-verify pass, so retain the document response and inspect the loaded page.
    trip = None
    if req.url and req.url != "about:blank":
        with contextlib.suppress(Exception):  # a look that failed leaves the launch's own result
            trip = await _srv._tripwire_after_navigation(
                main_tab, observed, doc_state=doc_state, headless=req.headless)
    timeout_note = (f" (answer arrived after {observed.get('commit_timeout_seconds'):g}s bound)"
                    if observed.get("_commit_timeout_recovered") else "")
    return _srv._tripwire_render(trip, "spawn_browser", (
        f"instance {instance_id!r} launched (headless={req.headless}, "
        f"privacy={req.privacy}, identity={plan.identity_source}, "
        f"profile={plan.profile_path.name if plan.profile_path else '(ephemeral Chrome temp)'})"
        f"{plan.dock_note}{restore_text}{timeout_note}"
    ), asked_for=req.url, launched=True, launch_notes=plan.dock_note)


async def _spawn_claim_profile(instance_id: str, req: Any, plan: Any, *, idle_timeout: int,
                               desc: str, ignored: Optional[list[str]]) -> Optional[tuple[bool, str]]:
    """The lock and version checks on the profile, before anything writes to it. A held profile
    ends the launch (a kept browser of ours is taken over instead); returns that result, or
    None to go on with plan.launch_choice set."""
    profile_path = plan.profile_path
    if profile_path.exists():
        holder = _srv.chrome_lock_holder_pid(profile_path)
        if holder is not None:
            kept = None if req.privacy else _srv._kept_verdict(
                profile_path, req.product,
                adopt_orphan_for=instance_id if req.user_data_dir is None else None)
            if kept and kept.get("ok"):
                taken = await _spawn_by_reattach(instance_id, profile_path, kept, url=req.url,
                                                 keep_alive=req.keep_alive, ignored=ignored or [],
                                                 idle_timeout=idle_timeout, desc=desc,
                                                 block_ads=req.block_ads, agent_overlay=req.agent_overlay)
                if taken[0] or not _srv._orphan_given_back(profile_path, kept):
                    return taken
                return False, (f"profile {profile_path} is locked by Chrome PID {holder}, a "
                               f"browser of ours left running when its server went, which could "
                               f"not be taken over: {taken[1]}")
            return False, (
                f"profile {profile_path} is locked by Chrome PID {holder}; "
                "close that browser or clone the profile first"
                + _srv._not_reattached_note(profile_path, kept)
            )
    # Before anything writes to it (mkdir and clean_profile_state wait for the cookie checks):
    # whether the profile is new decides whether Chrome Beta may open it, and a refused profile
    # stays as it was.
    plan.launch_choice = _srv._launch_choice(profile_path, req.headless, req.extra_args, req.brave_executable)
    refused = _srv._profile_version_refusal(profile_path, plan.launch_choice.executable, req.product)
    if refused:
        await _srv._remove_privacy_profile(plan.privacy_profile)
        return False, refused
    return None


async def _spawn_prepare_profile(req: Any, plan: Any) -> str:
    """The Config, then browser_launch's own prepare and commit of the profile. Returns a
    refusal (the privacy profile removed), or "" with plan.config ready to start."""
    profile_path = plan.profile_path
    config, plan.effective_fingerprint = _srv._launch_new_config(
        plan.effective_fingerprint, lang=req.lang,
        user_data_dir=str(profile_path) if profile_path is not None else None,
        headless=req.headless,
        browser_args=[*(req.extra_args or []), *_srv._profile_directory_args(profile_path, req.extra_args)],
        proxy=plan.effective_proxy, window_width=req.window_width, window_height=req.window_height)
    plan.config, plan.merged_extra_args = config, list(req.extra_args or [])
    _srv._keep_disabled_features(config, req.extra_args)
    if req.record_audio:
        config.add_argument(_srv.recording_audio.CAPTURE_FLAG)
    if req.headless:
        _screen_arg = _srv._headless_screen_arg(req.window_width, req.window_height, req.extra_args,
                                                plan.effective_fingerprint.get("screen"))
        if _screen_arg:
            config.add_argument(_screen_arg)

    refused = await _srv._launch_prepare_profile(req, plan) or await _srv._launch_commit_profile(req, plan)
    if refused:
        return refused.removeprefix("Error: ")
    if profile_path is not None:
        profile_path.mkdir(parents=True, exist_ok=True)
        if plan.persistent or req.user_data_dir:
            _srv.clean_profile_state(profile_path)
    written_note = (f"this launch had already written {', '.join(plan.written)} in the profile"
                    if plan.written else None)
    refused = await _srv._cookie_preflight(profile_path, plan.cookie_move, written=written_note)
    if refused:
        await _srv._remove_privacy_profile(plan.privacy_profile)
        return refused
    await _srv._launch_keep_keyboard(req, plan)
    return ""


async def _spawn_remove_privacy(plan: Any) -> str:
    """Remove a failed spawn's privacy profile; "" once it is gone, else a note naming it."""
    if await _srv._remove_privacy_profile(plan.privacy_profile):
        return ""
    return (f" The privacy profile could not be removed: {plan.privacy_profile}"
            f"{_srv._removal_failure(plan.privacy_profile)}")


async def _spawn_end_failed(plan: Any, browser: Any) -> str:
    """End a browser whose spawn failed past the start, verified as a close is (stop() can return
    while Chrome runs on and holds the profile). Returns what the error adds about what is left."""
    reap = await _srv._ensure_browser_dead(browser, plan.profile_path)
    return _srv._launch_end_note(reap, False) + await _spawn_remove_privacy(plan)


async def _spawn_start_chrome(req: Any, plan: Any) -> tuple:
    """Start the browser. Returns (browser, ad blocker pending, worker identity pending,
    refusal). A start that fails ends what it started and removes privacy data."""
    worker_pending = _srv.worker_identity.begin(req.headless, plan.effective_fingerprint, req.product)
    ads_pending = (_srv._adblock_module().begin(req.block_ads, plan.config.browser_executable_path)
                   if req.block_ads else None)
    browser: Optional[Browser] = None
    try:
        plan.config._mcp_own_group = _srv._keep_alive_decision(
            req.keep_alive, plan.profile_path, req.privacy, req.headless)[0]
        browser = await _srv._start_chrome(plan.config)
        _srv._mark_allow_origins(browser, plan.config)
        brave_mode.mark(browser, req.product)
        if not req.headless:
            await _srv._open_background_window(browser, req.window_width, req.window_height)
    except asyncio.TimeoutError:
        await _srv._safe_stop_browser(browser)
        return None, None, None, (
            f"launch timed out after {_srv.BROWSER_LAUNCH_TIMEOUT}s — profile "
            f"{plan.profile_path or '(ephemeral)'} may be locked or Chrome is hung."
            + await _spawn_remove_privacy(plan)
        )
    except asyncio.CancelledError:
        await _srv._safe_stop_browser(browser)
        await _srv._remove_privacy_profile(plan.privacy_profile)
        raise
    except Exception as e:
        await _srv._safe_stop_browser(browser)
        survived = getattr(e, "reap_report", {}).get("still_alive")
        warning = f" WARNING: PID(s) {survived} survived and are orphaned." if survived else ""
        return None, None, None, (f"launch failed: {_srv._exc_text(e)}{warning}"
                                  + await _spawn_remove_privacy(plan))
    return browser, ads_pending, worker_pending, ""


async def _spawn_ready_browser(instance_id: str, req: Any, plan: Any, browser: Any,
                               ads_pending: Any, worker_pending: Any) -> str:
    """What must be in place before the first navigation: the ad blocker, worker identity,
    extensions, the overlay, the moved cookies, the storage state. Returns a refusal (the
    browser closed or stopped first), or ""."""
    if ads_pending is not None:
        plan.dock_note += await _srv._adblock_module().attach(ads_pending, browser, instance_id,
                                                             BrowserState.session_key())
    plan.dock_note += await _srv.worker_identity.attach(worker_pending, browser, instance_id,
                                                       BrowserState.session_key())
    plan.dock_note += await _srv._load_extensions(browser)
    plan.dock_note += await _srv.downloads.attach(browser, instance_id, req.headless)
    plan.dock_note += await presence.attach(browser, _srv._browser_process_pid(browser),
                                            ask=req.agent_overlay, headless=req.headless)

    if plan.cookie_move.backup is not None:
        moved, moved_text = await _srv._finish_cookie_move(browser, Path(str(plan.profile_path)),
                                                           plan.cookie_move)
        if not moved:
            # Not registered: a running instance would be reused and the move never tried again.
            return (f"instance {instance_id!r}: its cookies were not all moved: {moved_text}. "
                    f"{await _srv._close_after_cookie_failure(browser, plan.profile_path)}")
        plan.dock_note += moved_text

    if req.storage_state_path:
        try:
            await _srv._apply_storage_state(browser, req.storage_state_path)
        except Exception as e:
            return f"storage_state load failed: {e}" + await _spawn_end_failed(plan, browser)
    return ""


async def _spawn_first_page(instance_id: str, req: Any, plan: Any, browser: Any) -> Any:
    """The identity on the first tab and the caller's url loaded there. Returns (tab, document
    response state, what the load observed, the observation of a navigation that never
    committed or None), or an error text once the browser is ended."""
    try:
        await asyncio.sleep(0.5)
        main_tab = await _srv._first_live_tab(browser)
        await _srv._apply_fingerprint_to_tab(main_tab, plan.effective_fingerprint)
        # close_instance saves where the window was; nothing put it back until 0.44.0.
        if not await _srv._launch_place_window(req, plan, main_tab, instance_id):
            await _srv._wait_window_settled(main_tab, None)
        plan.dock_note += plan.place_note
        doc_state, disarm = await _srv._arm_document_watch(main_tab)
        try:
            initial_timeout = await _srv._commit_navigation(main_tab, req.url, doc_state)
            if (initial_timeout is not None and
                    not initial_timeout.get("_commit_timeout_recovered")):
                initial_observed = initial_timeout
                observed = initial_timeout
            else:
                initial_observed = None
                await _srv._wait_load_complete(main_tab, 3)
                observed = _srv._carry_nav_timeout_recovery(
                    await _srv._observe_navigation(main_tab, req.url, disarm()), initial_timeout)
        finally:
            disarm()
        with contextlib.suppress(Exception):
            await _srv._watch_fedcm(main_tab)
    except Exception as e:
        return f"initial nav failed: {_srv._exc_text(e)}" + await _spawn_end_failed(plan, browser)
    return main_tab, doc_state, observed, initial_observed


def _spawn_register(instance_id: str, req: Any, plan: Any, browser: Any, tabs: list, active: int,
                    *, desc: str, idle_timeout: int) -> None:
    """Write the new browser into its instance slot, current or stored."""
    if instance_id == BrowserState.current_instance_id:
        BrowserState.browser = browser
        BrowserState.tabs = tabs
        BrowserState.own(BrowserState.tabs)  # opened or taken over by this server
        BrowserState.active_tab_index = active
        BrowserState.current_profile_dir = plan.profile_path
        BrowserState.current_desc = desc
        BrowserState.current_headless = req.headless
        BrowserState.current_privacy = req.privacy
        BrowserState.current_fingerprint = dict(plan.effective_fingerprint)
        BrowserState.current_proxy = plan.effective_proxy
        BrowserState.current_idle_timeout = idle_timeout
        BrowserState.current_last_active = time.time()
        BrowserState.current_created_at = time.time()
    else:
        # Store as snapshot without becoming current
        snap = InstanceSnapshot(
            instance_id=instance_id,
            browser=browser,
            tabs=tabs,
            active_tab_index=active,
            owned_targets={_srv._target_key(t) for t in tabs},
            profile_dir=plan.profile_path,
            desc=desc,
            headless=req.headless,
            privacy=req.privacy,
            fingerprint=dict(plan.effective_fingerprint),
            proxy=plan.effective_proxy,
            idle_timeout=idle_timeout,
            last_active=time.time(),
            created_at=time.time(),
        )
        BrowserState.instances[instance_id] = snap


async def _spawn_after_register(instance_id: str, req: Any, plan: Any, browser: Any) -> None:
    """The idle reaper, the window watch, the saved tab list, keep_alive and the focus."""
    # Kick off the idle reaper (once)
    _srv._ensure_idle_reaper_running()
    BrowserState.window_closed.pop(instance_id, None)
    if not req.headless:
        _srv._watch_windows(browser)
    await _srv._record_tabs_at_launch(instance_id)
    _keep, _keep_note = _srv._keep_alive_decision(req.keep_alive, plan.profile_path, req.privacy, req.headless)
    if _keep:
        _keep_note = _srv._arm_keep_alive(browser, plan.profile_path, instance_id, req.headless,
                                           plan.effective_fingerprint) or _keep_note
    plan.dock_note += _keep_note
    plan.dock_note += _srv._allow_origins_note(browser)
    await _srv._give_focus_back(plan.previous_app)


async def _spawn_by_reattach(instance_id: str, profile: Path, verdict: dict, *, url: str,
                            keep_alive: Optional[bool], ignored: list[str], idle_timeout: int,
                            desc: str, block_ads: Optional[bool] = None,
                            agent_overlay: Optional[bool] = None) -> tuple[bool, str]:
    """spawn_browser's reattach: the kept browser fills the instance slot, current or stored."""
    record = verdict["record"]
    ignored = [item for item in ignored if item != f"headless={bool(record.get('headless'))!r}"]
    try:
        browser, tabs, select, observed, summary, keep_text = await _srv._reattach_kept(
            instance_id, profile, verdict, url=url, keep_alive=keep_alive, ignored=ignored)
    except Exception as e:
        return False, (f"a browser kept alive on {profile} ({_keep_alive.describe(record)}) is "
                       f"ours and free, but connecting to it failed: {_srv._exc_text(e)}. It was left "
                       f"running as it was")
    owned = observed.pop("_owned", None)
    doc_state = observed.pop("_doc_state", None)
    owned = {BrowserState.COUNTED, *owned} if owned is not None else {_srv._target_key(t) for t in tabs}
    if _srv._persons_browser(browser) and idle_timeout:
        # The person's browser is theirs to Quit: never ended for the agent's idleness.
        idle_timeout = 0
        keep_text += " [idle_timeout: 0, since the person opened this browser from the launcher]"
    fields = dict(browser=browser, tabs=tabs, active_tab_index=select,
                  owned_targets=owned,
                  profile_dir=Path(_keep_alive.profile_key(profile)), desc=desc,
                  headless=bool(record.get("headless")), privacy=False,
                  fingerprint=dict(record.get("fingerprint") or {}), proxy=verdict.get("proxy"),
                  idle_timeout=idle_timeout, last_active=time.time(), created_at=time.time())
    if instance_id == BrowserState.current_instance_id:
        BrowserState.browser = browser
        BrowserState.tabs = tabs
        BrowserState.owned_targets, BrowserState.adopted_targets = set(owned), set()
        BrowserState.active_lost = ""
        BrowserState.active_tab_index = select
        BrowserState.current_profile_dir = fields["profile_dir"]
        BrowserState.current_desc = desc
        BrowserState.current_headless = fields["headless"]
        BrowserState.current_privacy = False
        BrowserState.current_fingerprint = fields["fingerprint"]
        BrowserState.current_proxy = fields["proxy"]
        BrowserState.current_idle_timeout = idle_timeout
        BrowserState.current_last_active = time.time()
        BrowserState.current_created_at = time.time()
    else:
        BrowserState.instances[instance_id] = InstanceSnapshot(instance_id=instance_id, **fields)
    _srv._ensure_idle_reaper_running()
    BrowserState.window_closed.pop(instance_id, None)
    _srv._ATTACHED_BROWSERS.discard(instance_id)
    keep_text += await _srv._block_ads_on_reattach(block_ads, browser, instance_id)
    if not _srv._persons_browser(browser) and record.get("opened_by") != _keep_alive.LAUNCHER:
        keep_text += await _srv.downloads.attach(browser, instance_id, bool(record.get("headless")))
    else:
        keep_text += " [downloads: tracking unavailable for the person's browser; nothing measured]"
    keep_text += await _srv.worker_identity.ensure(
        browser, bool(verdict["record"].get("headless")), dict(record.get("fingerprint") or {}),
        brave_mode.product_of(browser), instance_id, BrowserState.session_key())
    keep_text += await presence.attach(browser, _srv._browser_process_pid(browser), ask=agent_overlay,
                                 headless=bool(verdict["record"].get("headless")),
                                 persons_browser=_srv._persons_browser(browser))
    if "commit_timeout_seconds" in observed and not observed.get("_commit_timeout_recovered"):
        return False, _srv._nav_commit_timeout_message(f"Instance {instance_id!r} {summary}", observed)
    trip = (await _srv._tripwire_after_navigation(
                tabs[select], observed, doc_state=doc_state, headless=bool(record.get("headless")))
            if doc_state is not None and _srv._target_key(tabs[select]) in owned else None)
    timeout_note = (f" (answer arrived after {observed.get('commit_timeout_seconds'):g}s bound)"
                    if observed.get("_commit_timeout_recovered") else "")
    keep_text += _srv.extension_setting.not_reloaded_note()
    return True, _srv._tripwire_render(trip, "spawn_browser", (
        f"instance {instance_id!r} {summary}{keep_text}{timeout_note}\n"
        f"{json.dumps({key: value for key, value in observed.items() if not key.startswith('_')}, indent=2, default=str)}"), asked_for=url, launched=True, launch_notes=keep_text)


@mcp.tool()
async def spawn_browser(
    instance_id: str,
    url: str = "about:blank",
    headless: bool = False,
    proxy: Optional[str] = None,
    user_agent: Optional[str] = None,
    window_width: int = 1280,
    window_height: int = 800,
    persistent: bool = True,
    lang: str = "en-US",
    extra_args: Optional[list[str]] = None,
    storage_state_path: Optional[str] = None,
    idle_timeout_seconds: int = DEFAULT_IDLE_TIMEOUT,
    profile_dir: Optional[str] = None,
    desc: str = "",
    fingerprint: Optional[dict] = None,
    privacy: bool = False,
    restore_tabs: bool = False,
    keep_alive: Optional[bool] = None,
    browser: Optional[Literal["chrome", "brave"]] = None,
    vertical_tabs: Optional[str] = None,
    block_ads: Optional[bool] = None,
    brave_lean: Optional[bool] = None,
    agent_overlay: Optional[bool] = None,
    record_audio: bool = False,
) -> str:
    """Create a named browser instance running beside main, with its own profile, cookies, tabs and logs (multiple
    accounts). switch_instance(id) routes later tools to it. See browser_launch for the shared parameters.

    instance_id: unique name. url: first page. idle_timeout_seconds: auto close when idle (default 600, 0 =
    never). profile_dir: override ~/.mcp-stealth/profiles/<id>/. desc: purpose, to find it later.
    headless, proxy, user_agent, window_width, window_height, persistent, lang, extra_args, storage_state_path:
    as browser_launch.
    fingerprint: identity overrides (see identity_pin). privacy: empty profile deleted on close (leave off for
    logged-in accounts). restore_tabs, keep_alive: as browser_launch.
    browser: "chrome" or "brave"; unset: the identity pin, else Chrome. vertical_tabs: "left", "right" (Brave
    only), "off". block_ads: None keeps. brave_lean: Brave only. agent_overlay: macOS headed, None follows
    settings. record_audio: allows record_start(audio=True or method="tab_capture"); any page in the instance
    can then capture its own tab without asking.

    More: tool_help("spawn_browser")
    """
    try:
        _srv._validate_instance_id(instance_id)
    except ValueError as e:
        return err(str(e))
    problem = _srv._dangerous_switch_refusal(extra_args) or _srv._mock_keychain_refusal(extra_args)
    if not problem and record_audio:
        problem = _srv._record_audio_refusal(False, "default", extra_args)
    if problem:
        return err(problem)
    foreign = BrowserState.foreign_instance(instance_id)
    if foreign:
        return err(foreign)
    browser, browser_note = _srv._pinned_browser(instance_id, browser, bool(privacy))
    if instance_id in BrowserState.released_ids():
        return err(f"instance {instance_id!r} was released by another session. "
                   f"Take it with switch_instance({instance_id!r}).")
    if _srv._LAUNCH_LOCK.locked():
        return err("another launch is already in progress — wait for it to finish")
    # The name is only visible to other sessions once the launch finishes, so two
    # sessions spawning one name would both pass the check above and share a profile.
    holder = _srv._SPAWNING.get(instance_id)
    if holder is not None:
        return err(f"instance {instance_id!r} is being launched by another session ({holder}).")
    _srv._SPAWNING[instance_id] = BrowserState.session_key()
    try:
        async with _srv._LAUNCH_LOCK:
            if instance_id == BrowserState.current_instance_id:
                if BrowserState.is_up():
                    return err(
                        f"instance {instance_id!r} already running (current). "
                        "Use switch_instance instead."
                        + (" To turn ad blocking on or off in it, browser_launch(block_ads=True or "
                           "False) on that instance." if block_ads is not None else "")
                    )
                if BrowserState.current_privacy and BrowserState.current_profile_dir:
                    return err(
                        f"instance {instance_id!r} has pending privacy cleanup. "
                        "Retry close_instance() before relaunching."
                    )
            if instance_id in BrowserState.instances:
                state = (
                    "running" if BrowserState.instances[instance_id].is_running()
                    else "stopped or awaiting cleanup"
                )
                return err(
                    f"instance {instance_id!r} already exists ({state}). "
                    "Call close_instance() before reusing its name."
                )
            _reserved = _srv._launch_reservation(
                instance_id, (browser or "chrome").strip().lower(), persistent=bool(persistent),
                privacy=privacy, explicit=profile_dir, extra_args=extra_args)
            async with launch_lock.reserve(_reserved, _srv.BROWSER_LAUNCH_TIMEOUT) as _busy:
                if _busy:
                    return err(_busy)
                ok_flag, msg = await _launch_browser_instance(
                    instance_id=instance_id,
                    url=url,
                    headless=headless,
                    proxy=proxy,
                    user_agent=user_agent,
                    window_width=window_width,
                    window_height=window_height,
                    persistent=persistent,
                    lang=lang,
                    extra_args=extra_args,
                    storage_state_path=storage_state_path,
                    idle_timeout=idle_timeout_seconds,
                    profile_dir_override=profile_dir,
                    fingerprint=fingerprint,
                    privacy=privacy,
                    desc=desc,
                    restore_tabs=restore_tabs,
                    keep_alive=keep_alive,
                    ignored=_srv._reattach_ignored(locals()),
                    browser=browser,
                    vertical_tabs=vertical_tabs,
                    block_ads=block_ads,
                    brave_lean=brave_lean,
                    agent_overlay=agent_overlay,
                    record_audio=bool(record_audio),
                )
                if ok_flag and msg.startswith(antibot.PAUSE_PREFIX):
                    ok_flag, msg = False, msg.removeprefix("Error: ")
                elif ok_flag:
                    msg += launch_lock.note()
    finally:
        _srv._SPAWNING.pop(instance_id, None)
    if not ok_flag:
        return err(msg + browser_note)
    return ok(msg + browser_note)


@mcp.tool()
async def list_instances() -> str:
    """List all browser instances with status + last-active time.
    Also reports external (non-MCP) Chrome processes that may conflict with
    custom --user-data-dir launches."""
    if BrowserState.browser is not None:
        with contextlib.suppress(Exception):
            await _srv._refresh_tabs()
    snapshots = BrowserState.list_snapshots()
    out = []
    now = time.time()
    for s in snapshots:
        is_current = s.instance_id == BrowserState.current_instance_id
        idle_s = int(now - s.last_active) if s.is_running() else 0
        out.append({
            "instance_id": s.instance_id,
            "current": is_current,
            "running": s.is_running(),
            "tabs": len(s.tabs),
            "idle_seconds": idle_s,
            "idle_timeout": s.idle_timeout,
            "auto_close_in": max(0, s.idle_timeout - idle_s) if s.idle_timeout > 0 and s.is_running() else None,
            "profile": str(s.profile_dir) if s.profile_dir else None,
            "desc": s.desc,
            "headless": s.headless,
            "privacy": s.privacy,
            "browser": brave_mode.product_of(s.browser) if s.browser is not None else None,
            "uptime_seconds": int(now - s.created_at) if s.is_running() else 0,
        })
    external = find_external_chrome_pids()
    payload = {
        "instances": out,
        "session": BrowserState.session_key(),
        "released_claimable": BrowserState.released_ids(),
        "other_sessions": BrowserState.other_session_instances(),
        "external_chrome_pids": external,
        "warning": (
            f"{len(external)} external Chrome process(es) detected — "
            "custom --user-data-dir pointing to your daily Chrome profile will conflict."
        ) if external else None,
    }
    return ok(json.dumps(payload, indent=2, default=str))


@mcp.tool()
async def instance_describe(instance_id: str, desc: str, append: bool = False) -> str:
    """Set or append the natural-language purpose of a browser instance."""
    try:
        _srv._validate_instance_id(instance_id)
        foreign = BrowserState.foreign_instance(instance_id)
        if foreign:
            return err(foreign)
        if instance_id == BrowserState.current_instance_id:
            old = BrowserState.current_desc
            BrowserState.current_desc = (
                f"{old}; {desc}" if append and old and desc else (desc or old if append else desc)
            )
            updated = BrowserState.current_desc
        else:
            snap = BrowserState.instances.get(instance_id)
            if snap is None:
                return err(f"instance {instance_id!r} not found")
            old = snap.desc
            snap.desc = f"{old}; {desc}" if append and old and desc else (desc or old if append else desc)
            updated = snap.desc
        return ok(f"instance {instance_id!r} description: {updated}")
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def switch_instance(instance_id: str) -> str:
    """Make instance_id the active one for subsequent tool calls.

    The previous current instance continues running in the background,
    cookies/tabs preserved. Swap back anytime.
    """
    try:
        _srv._validate_instance_id(instance_id)
    except ValueError as e:
        return err(str(e))
    if instance_id == BrowserState.current_instance_id:
        return ok(f"already on {instance_id!r}")
    foreign = BrowserState.foreign_instance(instance_id)
    if foreign:
        return err(foreign)
    # Being closed by a sweep (idle timeout, last window gone): switching it in now would hand
    # the caller a browser that is going, and the close would then reset the current instance.
    still = await _app_module.wait_while_closing(BrowserState.session_key(), instance_id)
    if still:
        return still
    # A launch can have begun while this waited: the gate saw none when the call came in.
    refused = _srv._launch_gate("switch_instance")
    if refused:
        return refused
    BrowserState.claim_released(instance_id)
    existed = instance_id in BrowserState.instances
    BrowserState.switch_to(instance_id)
    if not existed and not BrowserState.is_up():
        closed = BrowserState.window_closed.get(instance_id)
        if closed:
            return ok(f"switched to {instance_id!r}, which is not running: {closed} Start it again "
                      f"with spawn_browser or browser_launch")
        return ok(f"switched to {instance_id!r} (not yet running — call spawn_browser or browser_launch)")
    return ok(f"switched to {instance_id!r}")


@mcp.tool()
async def instance_release(instance_id: str) -> str:
    """Hand a running instance over so another MCP session can take it.

    Only meaningful in HTTP mode, where several sessions share one server. The
    instance keeps running, tabs and logins intact, until another session calls
    switch_instance on it or the idle timeout closes it. Switch away first if it is
    the current one.
    """
    try:
        _srv._validate_instance_id(instance_id)
    except ValueError as e:
        return err(str(e))
    foreign = BrowserState.foreign_instance(instance_id)
    if foreign:
        return err(foreign)
    if instance_id == BrowserState.current_instance_id:
        return err(
            f"{instance_id!r} is this session's current instance. "
            "switch_instance to another name first, then release it."
        )
    if instance_id not in BrowserState.instances:
        return err(f"instance {instance_id!r} not found in this session")
    BrowserState.release_instance(instance_id)
    return ok(f"released {instance_id!r}; another session can take it with "
              f"switch_instance({instance_id!r})")


@mcp.tool()
@instance_notes.says_what_stays_current
async def close_instance(instance_id: str, forget_tabs: bool = False) -> str:
    """Close a specific browser instance (frees profile + memory).

    Its open tabs are saved first (persistent profiles only) for restore_tabs=True on the next
    launch of that instance. forget_tabs=True closes without saving and removes the saved list.
    Closing the current instance leaves that id current, not running: the next browser_launch
    starts it again on its own profile, and the result says so. switch_instance('main') to go
    back to main.
    """
    try:
        _srv._validate_instance_id(instance_id)
    except ValueError as e:
        return err(str(e))
    foreign = BrowserState.foreign_instance(instance_id)
    if foreign:
        return err(foreign)
    still = await _app_module.wait_while_closing(BrowserState.session_key(), instance_id)
    if still:
        return still
    # Said before the first await: a sweep picking the same instance would close it twice.
    with _srv._closing_in_background(instance_id):
        return await _close_instance_now(instance_id, forget_tabs)


async def _close_instance_now(instance_id: str, forget_tabs: bool) -> str:
    BrowserState.claim_released(instance_id)
    # Close current
    if instance_id == BrowserState.current_instance_id:
        # The handle, not is_up(): see browser_close.
        if BrowserState.browser is not None:
            _profile = BrowserState.current_profile_dir
            _privacy = BrowserState.current_privacy
            _tabs = list(BrowserState.tabs)
            # Remember the placement before the window goes away, so the next
            # launch can land on the same monitor instead of the primary one.
            try:
                await _srv._save_window_bounds(BrowserState.current_instance_id,
                                          BrowserState.tabs[0] if BrowserState.tabs else None)
            except Exception:
                pass
            if forget_tabs:
                _srv._mark_closing(BrowserState.browser)
            else:
                await _srv._record_tabs_before_close(
                    instance_id, BrowserState.browser, _tabs, BrowserState.active_tab_index,
                    _profile, _privacy, "close_instance")
            _kill = await _srv._ensure_browser_dead(BrowserState.browser, _profile)
            if _srv._close_incomplete(_kill):
                return err(f"close failed: {_srv._close_failure(_kill)} — instance retained")
            _forgot = _srv._forget_tabs_note(instance_id, _profile, _privacy) if forget_tabs else ""
            _iid = BrowserState.current_instance_id
            BrowserState.reset()
            _srv._clear_tab_scoped_state(_tabs)
            BrowserState.current_headless = False
            BrowserState.current_privacy = False
            BrowserState.current_fingerprint = {}
            BrowserState.current_proxy = None
            if _privacy:
                if not await _srv._remove_privacy_profile(_profile):
                    BrowserState.current_profile_dir = _profile
                    BrowserState.current_privacy = True
                    return err(f"closed browser but failed to remove privacy profile {_profile}"
                               f"{_srv._removal_failure(_profile)}")
            elif _profile:
                _srv.clean_profile_state(_profile)
            _srv._ATTACHED_BROWSERS.discard(_iid)
            return ok(f"closed current instance {instance_id!r}" + _srv._kill_note(_kill) + _forgot)
        if BrowserState.current_privacy:
            _profile = BrowserState.current_profile_dir
            if not await _srv._remove_privacy_profile(_profile):
                return err(f"failed to remove stale privacy profile {_profile}{_srv._removal_failure(_profile)}")
            BrowserState.current_privacy = False
            BrowserState.current_headless = False
            BrowserState.current_fingerprint = {}
            BrowserState.current_proxy = None
            return ok(f"current instance {instance_id!r} was not running; privacy profile removed")
        if forget_tabs:
            gone = tab_record.forget_instance(instance_id)
            return ok(f"current instance {instance_id!r} was not running."
                      + (" Removed its saved tab list." if gone else " It had no saved tab list."))
        return ok(f"current instance {instance_id!r} was not running")
    # Close stored
    snap = BrowserState.instances.get(instance_id)
    if snap is None:
        return err(f"instance {instance_id!r} not found")
    _tabs = list(snap.tabs)
    try:
        await _srv._save_window_bounds(instance_id, snap.tabs[0] if snap.tabs else None)
    except Exception:
        pass
    if forget_tabs:
        _srv._mark_closing(snap.browser)
    else:
        await _srv._record_tabs_before_close(instance_id, snap.browser, _tabs, snap.active_tab_index,
                                        snap.profile_dir, snap.privacy, "close_instance")
    _kill = await _srv._ensure_browser_dead(snap.browser, snap.profile_dir)
    if _srv._close_incomplete(_kill):
        return err(
            f"close failed for instance {instance_id!r}: {_srv._close_failure(_kill)}"
            f" — instance retained for retry"
        )
    _forgot = _srv._forget_tabs_note(instance_id, snap.profile_dir, snap.privacy) if forget_tabs else ""
    # Chrome is stopped even if residue cleanup below fails. Retain a minimal
    # snapshot in that case so a second close_instance call can retry cleanup.
    snap.browser = None
    snap.tabs = []
    _srv._clear_tab_scoped_state(_tabs)
    cleanup_ok = True
    if snap.privacy:
        cleanup_ok = await _srv._remove_privacy_profile(snap.profile_dir)
    elif snap.profile_dir:
        _srv.clean_profile_state(snap.profile_dir)
    if not cleanup_ok:
        return err(f"closed browser but failed to remove privacy profile {snap.profile_dir}"
                   f"{_srv._removal_failure(snap.profile_dir)}")
    BrowserState.instances.pop(instance_id, None)
    _srv._ATTACHED_BROWSERS.discard(instance_id)
    return ok(f"closed instance {instance_id!r}" + _srv._kill_note(_kill) + _forgot)


@mcp.tool()
async def close_all_instances() -> str:
    """Close every running browser instance. Useful for cleanup."""
    session = BrowserState.session_key()
    for key in [k for k in list(_app_module.INSTANCE_CLOSING) if k[0] == session]:
        still = await _app_module.wait_while_closing(*key)  # one closer per browser
        if still:
            return still
    # Said before the first await, for every instance: a sweep must not close one of them too.
    with contextlib.ExitStack() as closing:
        for iid in {BrowserState.current_instance_id, *BrowserState.instances}:
            closing.enter_context(_srv._closing_in_background(iid))
        return await _close_all_instances_now()


async def _close_all_instances_now() -> str:
    closed = []
    failures = []
    # Close stored
    for iid, snap in list(BrowserState.instances.items()):
        _tabs = list(snap.tabs)
        if snap.browser:
            await _srv._record_tabs_before_close(iid, snap.browser, _tabs, snap.active_tab_index,
                                            snap.profile_dir, snap.privacy, "close_all_instances")
            _kill = await _srv._ensure_browser_dead(snap.browser, snap.profile_dir)
            if _srv._close_incomplete(_kill):
                failures.append(f"{iid}: {_srv._close_failure(_kill)}; instance retained")
                continue
        snap.browser = None
        snap.tabs = []
        _srv._clear_tab_scoped_state(_tabs)
        if snap.privacy:
            if not await _srv._remove_privacy_profile(snap.profile_dir):
                failures.append(f"{iid}: privacy cleanup failed ({snap.profile_dir}"
                                f"{_srv._removal_failure(snap.profile_dir)})")
                continue
        elif snap.profile_dir:
            _srv.clean_profile_state(snap.profile_dir)
        BrowserState.instances.pop(iid, None)
        closed.append(iid)
    # Close current. The handle, not is_up(): see browser_close.
    if BrowserState.browser is not None:
        _current_profile = BrowserState.current_profile_dir
        _current_privacy = BrowserState.current_privacy
        _current_tabs = list(BrowserState.tabs)
        await _srv._record_tabs_before_close(
            BrowserState.current_instance_id, BrowserState.browser, _current_tabs,
            BrowserState.active_tab_index, _current_profile, _current_privacy,
            "close_all_instances")
        _kill = await _srv._ensure_browser_dead(BrowserState.browser, _current_profile)
        if _srv._close_incomplete(_kill):
            failures.append(
                f"{BrowserState.current_instance_id}: "
                f"{_srv._close_failure(_kill)}; instance retained"
            )
        else:
            _srv._clear_tab_scoped_state(_current_tabs)
            cleanup_ok = True
            if _current_privacy:
                cleanup_ok = await _srv._remove_privacy_profile(_current_profile)
            elif _current_profile:
                _srv.clean_profile_state(_current_profile)
            if cleanup_ok:
                closed.append(BrowserState.current_instance_id)
                BrowserState.reset()
                BrowserState.current_headless = False
                BrowserState.current_privacy = False
                BrowserState.current_fingerprint = {}
                BrowserState.current_proxy = None
            else:
                BrowserState.reset()
                BrowserState.current_profile_dir = _current_profile
                BrowserState.current_privacy = True
                failures.append(
                    f"{BrowserState.current_instance_id}: privacy cleanup failed "
                    f"({_current_profile}{_srv._removal_failure(_current_profile)})"
                )
    elif BrowserState.current_privacy:
        if await _srv._remove_privacy_profile(BrowserState.current_profile_dir):
            BrowserState.current_privacy = False
            BrowserState.current_headless = False
            BrowserState.current_fingerprint = {}
            BrowserState.current_proxy = None
        else:
            failures.append(
                f"{BrowserState.current_instance_id}: stale privacy cleanup failed "
                f"({BrowserState.current_profile_dir}"
                f"{_srv._removal_failure(BrowserState.current_profile_dir)})"
            )
    for _iid in closed:
        _srv._ATTACHED_BROWSERS.discard(_iid)
    if failures:
        return err(
            f"closed {len(closed)} instance(s): {closed}; "
            f"{len(failures)} failure(s): {' | '.join(failures)}"
        )
    return ok(f"closed {len(closed)} instance(s): {closed}")
