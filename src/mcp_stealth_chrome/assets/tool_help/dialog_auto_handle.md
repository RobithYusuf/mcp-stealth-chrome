Install a PERSISTENT auto-handler for native browser dialogs. Unlike dialog_handle (one-shot, action
fixed when armed), it stays armed across many dialogs and reads its config when one fires: call again with
a new action or types to update it without re-arming.

Args:
    action: "accept" (Leave / OK) or "dismiss" (Cancel / Stay)
    enabled: True to arm, False to disable (config preserved)
    types: list to scope handling, any of ["alert", "confirm", "prompt", "beforeunload"]; None (default)
        handles all types.
    text: prompt response when action="accept" on prompt() dialogs. It does not answer an HTTP 401
        login, which is no page dialog: navigate to https://user:pass@host/ instead.

Examples:
    dialog_auto_handle(action="accept", types=["beforeunload"])  # leave "unsaved changes" guards
    dialog_auto_handle(action="accept", types=["alert"])  # auto-OK pages that spam alert()
    dialog_auto_handle(enabled=False)  # disable when done

Native dialogs only (Chrome's own card UI). HTML/CSS modal overlays are regular DOM: use
click_text("Cancel") / click_role.
