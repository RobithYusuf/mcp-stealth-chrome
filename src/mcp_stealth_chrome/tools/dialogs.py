"""Dialog and accessibility tools, including the browser's FedCM account chooser."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from .. import server as _srv
from .._app import mcp
from ..helpers import FEDCM_DIALOGS, FEDCM_NOT_WATCHED, FEDCM_WATCH_FAILED, err, ok
from ..state import BrowserState



def _fedcm_record(tab) -> Optional[dict]:
    return FEDCM_DIALOGS.get(_srv._target_key(tab))


def _fedcm_accounts(record: dict) -> list[dict]:
    return [{"index": i, "name": a.get("name", ""), "email": a.get("email", "")}
            for i, a in enumerate(record.get("accounts", []))]


async def _fedcm_command(tab, action: str, account: Any, button: Any, trigger_cooldown: bool) -> str:
    record = _fedcm_record(tab)
    if not record:
        return err("fedcm_dialog: no open FedCM dialog on the active tab")
    from nodriver.cdp import fed_cm
    dialog_id = record.get("dialog_id")
    try:
        if action == "select":
            if account is None or isinstance(account, bool):
                return err("fedcm_dialog select requires account (an index or email); no account was chosen")
            index = None
            if isinstance(account, int):
                index = account if 0 <= account < len(record.get("accounts", [])) else None
            elif isinstance(account, str):
                index = next((i for i, a in enumerate(record.get("accounts", [])) if a.get("email") == account), None)
            if index is None:
                return err(f"fedcm_dialog: account {account!r} was not found; choose an index or email")
            chosen = record["accounts"][index]
            closed_event = _srv._FEDCM_CLOSED.setdefault((_srv._target_key(tab), dialog_id), asyncio.Event())
            closed_event.clear()
            await _srv._wait(tab.send(fed_cm.select_account(dialog_id, index)), timeout=5, what="FedCM selectAccount")
            try:
                await asyncio.wait_for(closed_event.wait(), timeout=5)
                closed = True
            except asyncio.TimeoutError:
                closed = False
            await asyncio.sleep(0.15)
            url, title = await _srv._page_facts_for_report(tab)
            return ok(f"FedCM account chosen: {chosen.get('name') or chosen.get('email')!r} ({chosen.get('email','')}); "
                      f"dialogClosed={closed} within 5s; observed page URL={url}, title={title!r}. "
                      "This does not establish that sign-in succeeded.")
        if action == "dismiss":
            await _srv._wait(tab.send(fed_cm.dismiss_dialog(dialog_id, trigger_cooldown=trigger_cooldown)), timeout=5, what="FedCM dismissDialog")
            await asyncio.sleep(0.15)
            return ok(f"FedCM dialog closed={_fedcm_record(tab) is None}; trigger_cooldown={trigger_cooldown}")
        if action == "button":
            if button is None:
                return err("fedcm_dialog button requires button")
            try:
                selected = fed_cm.DialogButton(button)
            except ValueError:
                return err(f"fedcm_dialog: unknown button {button!r}; accepted buttons are {', '.join(x.value for x in fed_cm.DialogButton)}")
            if record.get("dialog_type") not in ("ConfirmIdpLogin", "Error"):
                return err(f"fedcm_dialog: {record.get('dialog_type')} has no buttons; accepted on button dialogs: {', '.join(x.value for x in fed_cm.DialogButton)}")
            await _srv._wait(tab.send(fed_cm.click_dialog_button(dialog_id, selected)), timeout=5, what="FedCM clickDialogButton")
            return ok(f"FedCM button {selected.value} requested; dialogClosed={_fedcm_record(tab) is None}")
        return err(f"fedcm_dialog: unknown action {action!r}")
    except Exception as exc:
        return err(f"fedcm_dialog {action} failed: {type(exc).__name__}: {exc}")


@mcp.tool()
async def fedcm_dialog(action: str = "list", account: Any = None, button: Optional[str] = None,
                       trigger_cooldown: bool = False) -> str:
    """Inspect or answer Chrome's own FedCM account chooser on the active tab.

    select signs in to the site with the chosen account; do this only when the user asked for that sign-in.
    It requires account as an index or exact email and never auto-picks. dismiss closes the chooser;
    trigger_cooldown=True asks Chrome to block that site's FedCM prompts for a while. Tabs that were already open when attach_to_chrome connected are not watched; use tab_new for them.
    """
    if action not in ("list", "select", "dismiss", "button"):
        return err(f"fedcm_dialog: action must be list, select, dismiss or button, not {action!r}")
    if action == "select" and (account is None or isinstance(account, bool)):
        return err("fedcm_dialog select requires account (an index or email); no account was chosen")
    try:
        tab = BrowserState.active_tab()
        _key = _srv._target_key(tab)
        if _key in FEDCM_NOT_WATCHED:
            return err("fedcm_dialog: not watched: this tab of an attached browser was open before attach; open the page in a new tab (tab_new) to use fedcm_dialog")
        with __import__("contextlib").suppress(Exception):
            if _key not in FEDCM_NOT_WATCHED:
                await _srv._watch_fedcm(tab)
        record = _fedcm_record(tab)
        if action == "list":
            if _key in FEDCM_WATCH_FAILED:
                return err("FedCM dialog state not measured on this tab; watching could not be set up")
            if not record:
                return ok("No FedCM dialog is open on the active tab.")
            return ok(json.dumps({"type": record.get("dialog_type"), "title": record.get("title"), "subtitle": record.get("subtitle"), "accounts": _fedcm_accounts(record)}))
        return await _fedcm_command(tab, action, account, button, trigger_cooldown)
    except Exception as exc:
        return err(str(exc))


def _instance_dialog_cfg(kind: str) -> dict:
    """Dialog settings of the current instance.

    A handler captures this when armed and is armed once per tab. Keyed by instance, not
    by session: otherwise an instance handed to another session keeps obeying its previous
    owner, while the new owner is told its setting was applied. Instance names are unique
    across sessions, so no session can reach another's settings.
    """
    return _DIALOG_INSTANCE_CFG.setdefault((BrowserState.current_instance_id, kind), {
        "action": "accept", "text": "", "enabled": False, "types": None,
    })


_DIALOG_INSTANCE_CFG: dict[tuple[str, str], dict] = {}


@mcp.tool()
async def dialog_handle(action: str = "accept", text: Optional[str] = None) -> str:
    """Answer the next alert/confirm/prompt. Call BEFORE the action that triggers it.

    A click that opened a dialog with nothing armed reports it; call this then too, and
    the dialog that is already open gets the answer.
    """
    if action not in ("accept", "dismiss"):
        return err(f"dialog_handle: action must be 'accept' or 'dismiss', not {action!r}")
    pre_cfg = _instance_dialog_cfg("pre")
    try:
        tab = BrowserState.active_tab()
        answered = await _srv._answer_open_dialog(tab, action, text)
        if answered:
            return answered
        pre_cfg["action"] = action
        pre_cfg["text"] = text
        pre_cfg["pending"] = True
        from nodriver.cdp import page as cdp_page
        tid = _srv._target_key(tab)
        if tid in _srv._dialog_pre_action["_registered_tab_ids"]:
            # Handler already armed on this tab — config updated above; don't
            # stack a second handler (which would accumulate every call).
            return ok(f"dialog handler re-armed ({action})")

        async def handle(_event):
            # Armed for the NEXT dialog only. Answering every later one would accept a
            # destructive confirm nobody decided on.
            if not pre_cfg.get("pending"):
                return
            pre_cfg["pending"] = False
            try:
                await tab.send(cdp_page.handle_java_script_dialog(
                    accept=(pre_cfg["action"] == "accept"),
                    prompt_text=pre_cfg["text"] or "",
                ))
            except Exception:
                pass

        # nodriver up to 0.48 enabled the domain for a registered handler; 0.50 does not,
        # and without this the dialog event never arrives. Bounded, because the renderer
        # cannot answer while a dialog this server never saw is open.
        await _srv._wait(tab.send(cdp_page.enable()), timeout=5.0, what="dialog_handle")
        tab.add_handler(cdp_page.JavascriptDialogOpening, handle)
        _srv._dialog_pre_action["_registered_tab_ids"].add(tid)
        return ok(f"dialog handler armed ({action})")
    except Exception as e:
        return err(str(e))



@mcp.tool()
async def dialog_auto_handle(
    action: str = "accept",
    enabled: bool = True,
    types: Optional[list[str]] = None,
    text: str = "",
) -> str:
    """Install a PERSISTENT auto-handler for native browser dialogs. Unlike dialog_handle (one-shot, action
    fixed when armed), it stays armed across many dialogs and reads its config when one fires: call again with
    a new action or types to update it without re-arming.

    Args:
        action: "accept" (Leave / OK) or "dismiss" (Cancel / Stay)
        enabled: True to arm, False to disable (config preserved)
        types: list to scope handling, any of ["alert", "confirm", "prompt", "beforeunload"]; None (default)
            handles all types.
        text: prompt response when action="accept" on prompt() dialogs; also basic-auth "user:pass" for HTTP 401.

    Examples:
        dialog_auto_handle(action="accept", types=["beforeunload"])  # leave "unsaved changes" guards
        dialog_auto_handle(action="accept", types=["alert"])  # auto-OK pages that spam alert()
        dialog_auto_handle(enabled=False)  # disable when done

    Native dialogs only (Chrome's own card UI). HTML/CSS modal overlays are regular DOM: use
    click_text("Cancel") / click_role.
    """
    if action not in ("accept", "dismiss"):
        return err(f"dialog_auto_handle: action must be 'accept' or 'dismiss', not {action!r}")
    unknown = set(types or ()) - {"alert", "confirm", "prompt", "beforeunload"}
    if unknown:
        return err(f"dialog_auto_handle: unknown dialog type(s) {sorted(unknown)}; "
                   f"use alert, confirm, prompt or beforeunload")
    auto_cfg = _instance_dialog_cfg("auto")
    auto_cfg["enabled"] = bool(enabled)
    auto_cfg["action"] = action
    auto_cfg["text"] = text or ""
    auto_cfg["types"] = set(types) if types else None

    if not enabled:
        return ok("dialog auto-handle disabled (config preserved — re-enable to resume)")

    try:
        tab = BrowserState.active_tab()
        tab_id = _srv._target_key(tab)
        await _srv._answer_open_dialog(tab, action, text)
        if tab_id in _srv._DIALOG_AUTO_CFG["_registered_tab_ids"]:
            return ok(
                f"auto-handle config updated (action={action}, "
                f"types={list(types) if types else 'all'}); already armed on this tab"
            )

        from nodriver.cdp import page as cdp_page

        async def auto_handler(event):
            cfg = auto_cfg
            if not cfg["enabled"]:
                return
            ev_type = getattr(event, "type_", None) or getattr(event, "type", None)
            type_str = getattr(ev_type, "value", str(ev_type)) if ev_type else ""
            if cfg["types"] and type_str not in cfg["types"]:
                return
            try:
                _srv._record_auto_dialog(tab, type_str or "dialog",
                                          str(getattr(event, "message", ""))[:200], cfg["action"])
                await tab.send(cdp_page.handle_java_script_dialog(
                    accept=(cfg["action"] == "accept"),
                    prompt_text=cfg["text"] or "",
                ))
            except Exception:
                pass

        await _srv._wait(tab.send(cdp_page.enable()), timeout=5.0, what="dialog_auto_handle")
        tab.add_handler(cdp_page.JavascriptDialogOpening, auto_handler)
        _srv._DIALOG_AUTO_CFG["_registered_tab_ids"].add(tab_id)
        return ok(
            f"dialog auto-handle armed (action={action}, "
            f"types={list(types) if types else 'all'})"
        )
    except Exception as e:
        return err(str(e))


@mcp.tool()
async def accessibility_snapshot(interesting_only: bool = True) -> str:
    """Return ARIA accessibility tree of current page."""
    try:
        tab = BrowserState.active_tab()
        from nodriver.cdp import accessibility as cdp_a11y
        result = await _srv._wait(tab.send(cdp_a11y.get_full_ax_tree()), what="accessibility_snapshot")
        # Filter to meaningful nodes
        nodes = result if isinstance(result, list) else []
        filtered = []
        for n in nodes[:500]:
            node_dict = {
                "role": getattr(getattr(n, "role", None), "value", None),
                "name": getattr(getattr(n, "name", None), "value", None),
                "value": getattr(getattr(n, "value", None), "value", None),
            }
            if interesting_only:
                if not node_dict["name"] and not node_dict["value"]:
                    continue
            filtered.append(node_dict)
        return ok(json.dumps(filtered, indent=2, default=str))
    except Exception as e:
        return err(str(e))
