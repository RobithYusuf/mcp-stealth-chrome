Diagnostic info about the server, browser, and CDP compatibility patches.

`compat_patches`: read it when captures come back empty. A nodriver patch that failed to apply crashes
nothing but leaves console/network capture empty, which looks like a quiet page.

`dock_icon`: whether visible browsers get their own Dock icon (macOS): off, beta-ready (they run from
Chrome Beta with the project icon), beta-missing, icon-missing or unavailable, with the reason. Reading
it changes nothing.

`block_ads`: per browser launched with block_ads=True, the requests looked at, blocked and allowed by
type and host, the targets covered and any that could not be, and the filter lists' age.

`cdp`: the current browser's DevTools endpoint, {host, port, browser_ws} (its own websocket URL), or
null with no browser. A host that is not a loopback address carries a note saying so.

`profile_gc`: the startup pass over leftover privacy-profiles/* and profile-pid<N> folders: what it
removed, kept because it holds data, found in use, and errors. It never removes a fallback with cookies,
logins, storage, extensions or bookmarks; `fallback_profiles_left` counts those for profile_report and
profile_cleanup.
