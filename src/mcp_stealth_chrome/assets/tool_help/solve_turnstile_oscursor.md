Try interactive Turnstile with the real OS cursor in a disposable headed Chrome.

Takes desktop focus and moves the physical cursor: do not use the desktop during the call. Needs a running
main browser, matching IP and natural user agent, and macOS Accessibility + Screen Recording permissions
(install [os-cursor]); the Windows SendInput and Linux X11 backends are not yet field-tested. Site cookies
are transferred privately through the storage-state loader, then main's HTTP status/challenge are checked.
A clearance cookie or a click alone never counts as confirmed access. Only this call's temporary profile is
removed.

url defaults to the active tab URL. timeout_s bounds the attempt, not cleanup; at least 16 seconds is
required; keep the default 50, since a run inside the MCP server is slower than standalone (35 timed out).
