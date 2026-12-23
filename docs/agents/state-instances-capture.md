# State, instances and capture

Part of the agent guide: [AGENTS.md](../../AGENTS.md) says when to read this. Its rules bind like the rest of the guide. Add what you learn about this topic here, not to AGENTS.md.

## Cross-server profile registry

Each production server writes a best-effort private record under `<data-root>/servers/<pid>-<start>.json`; the folder is 0700 and records are 0600, written through `helpers.write_private`. Records contain only server/client metadata and secret-free instance/profile facts. Server and browser PIDs are validated with their recorded process start times before a reader calls them live. Pytest disables the registry for spawned servers, and writes to the real data root are refused under pytest. Startup removes only stale exact-named regular files; clean shutdown removes the current record. Registry failures never fail or delay a browser tool. Stdio intentionally ignores SIGTERM; its
record remains until process exit and readers then report it stale, not running. HTTP shutdown
runs normal cleanup.

## Sessions and instances

- `BrowserState.tabs` and friends reflect the CURRENT instance of the CALLING MCP session; other instances live in
  `instances` as snapshots swapped by `switch_to()`. A metaclass routes those names to per-session state chosen by a
  ContextVar that `StealthMCP.call_tool` binds; a stdio server has one session, the primary, so there every call site
  behaves as if the state were global. A background task must bind a session itself (`in_session`), as the idle reaper
  does, or it only ever sees the primary.
- Each stdio client has its own server process, so sessions matter only over `--http`, and subagents sharing a
  connection are one session: session isolation does not separate them.
- A session that disconnects moves its browsers to the pool rather than dropping them: losing the handle orphans a live
  Chrome. Tools taking an `instance_id` refuse another session's (`foreign_instance`).
- `close_instance` of the current instance leaves that id current, not running; switching to main would let the next
  tool act on main's browser, which may be the person's. The next `browser_launch` starts that instance again on its own
  profile (`profiles/<id>`, `brave-profiles/<id>`); v0.19.0 did so naming neither, and an agent expecting main got
  another cookie jar. `instance_notes` wraps both tools: the close says the id stays current, and a launch of any
  instance but main names it and its profile on the summary line (the JSON body after it still parses).
- The HTTP transport always requires the token (never printed) and refuses non-loopback binds without `--allow-remote`.
  Use pure ASGI middleware: `BaseHTTPMiddleware` buffers the MCP event stream.
- An instance holding no browser names no removed folder: once a privacy profile is removed, the instance that
  still names it forgets it (`_forget_removed_profile`, called by `_remove_privacy_profile`). `list_instances` and
  `server_status` gave the removed folder as the profile after a `browser_close` and after a failed launch. A new
  browser's uptime starts when `_launch_record_browser` records it: `current_created_at` was never set there, so
  `list_instances` showed 84 s for a browser just launched.
- Per-tab caches are keyed by `_target_key(tab)` (the CDP target id), never `id(tab)`: the object address changes when
  nodriver recreates a `Tab` for the same target, and can be reused for another tab after GC.

## Held input

- Keys and mouse buttons held with `key_down` / `mouse_down` live in `held_input._HELD`, keyed by `_target_key(tab)` like
  every per-tab cache, and are dropped by `_clear_tab_scoped_state`. Each holds its tab, the keys with their repeater
  tasks, the buttons in press order and the last pointer position.
- A held key or button turns every later action into a drag or a shortcut, so every way out lets go: the tools' own
  `finally` (`drag_and_drop`, `mouse_drag_path`, `mouse_replay(button=...)`, `press_key(hold_ms)`), `tab_close` and
  `_ensure_browser_dead` (before the overlay stops, while the page still answers; named in the close result as
  `[held input: ...]`) and the person pressing Take over. Take over has no event: a watcher task per tab polls
  `presence.person_holds` every 150 ms while anything is held, so a release does not wait for the agent's next call.
- A release never goes through `presence.before_input` (it refuses once the person holds the browser, and the release is
  the input that must get through), and it never raises: a keyup that could not be confirmed is reported as such.
- What was released and why is queued per session (`held_input._note`) and appended to the next result by
  `held_input.result_notice`, a result filter that also adds "still held: ..." to any tool's result while the active tab
  holds something, since a held key changes what every later tool does. Steps in `workflow_run` and `batch_actions` call
  the functions directly and skip filters, so the tools of this module add the same text themselves (`held_input.suffix`).
- One rule for every way a `workflow_run` stops (a failure, a pause, repeat_until's time limit, the 2000 executed-step
  limit): nothing is released, because held input is meant to outlive a call, and the reply names what is held
  (`[held input, still held: ...]`). The limit used to raise, so the run lost its vars and resume point and, with
  `stop_on_error=False`, would have failed every later step; it is now a stop with `stopped_by: "step_limit"`, `failed_at`
  and `resume_with`. Never write the words "still held" into a result's own text: `result_notice` and `suffix` read them as
  "already said" and add nothing (the first limit hint did, and the reply listed no key). `key_down` and `mouse_down` take
  `if_not_held=True` to make an already held key or button a no-op that says so; the default stays a refusal.
- A navigation does not release: the key stays down in this server's state. `server_status` does not list it; the result
  text of any tool on the tab does.

## Capture buffers

- Capture buffers pass between snapshot and restore **by reference, never copied**: a CDP handler binds its sink when
  capture is armed, so a copy orphans it, and later events land in a list nobody reads while the one the user reads
  stops growing.
- Handlers bind their sink at arm time and never read `BrowserState.console_logs` at event time, which would file
  instance A's messages under whichever instance is current.
- Re-arming clears buffers **in place**: a fresh list leaves the installed handler writing to the old one (a second
  `network_start()` stopped capturing silently).
- Capture buffers are ring buffers (`CAPTURE_MAX_EVENTS`, `CAPTURE_MAX_INDEXED`, both env-tunable).
- `console_start`, `network_start`, `wait_for_network_idle` and `wait_for_request` return an error when their domain
  cannot be enabled: no event will come, and carrying on turns the failure into a quiet page. `console.clear()` fires a
  `consoleAPICalled` of type `clear`, which is not a message; keeping it left one in the buffer `console_clear` had just
  emptied.
- Subscribe before the action: a fast request finishes before `click` returns, so `click_and_wait` arms its watch first.
  CDP does not list requests already running; one started before arming is seen only through its later events, the
  stated limit of `wait_for_network_idle`.

## console_stop and what a page can tell (Chrome 159, nodriver 0.48.1 and 0.50.x)

- `console_stop` removes exactly the closures `console_start` bound (`monitoring._CONSOLE_CAPTURES`, per tab, with the
  `Page.frameNavigated` re-enable handler too) and then sends `Runtime.disable`. Handlers first: on nodriver 0.48.1 a
  handler for a Runtime event makes the next `send` enable the domain again, and removing the handler does not send a
  disable (it only forgets the domain). nodriver 0.50 does neither. Neither version enables Runtime on its own: the
  only `Runtime.enable` in `src/` is in `console_start`. Nothing else depends on Runtime events: every `Runtime.evaluate`,
  `callFunctionOn`, `getProperties` and the isolated worlds (`Page.createIsolatedWorld`, context ids) work with the domain
  off (`test_3_other_tools_still_work_after_stop`: snapshot, click, evaluate, text, screenshot).
- After a stop, `console_get` and `get_page_errors` carry `stopped_at` and say "not monitored since <time>"; the buffers
  stay and are labelled `messages_are` / `errors_are` "captured before console_stop". The stop time is per tab
  (`server._CONSOLE_STOPPED_TABS`), cleared by the next `console_start`.
- The detection claim is measured, not assumed (`test_console_stop_e2e.py`, Chrome 159.0.8154.60): `Error.prepareStackTrace`
  set while an `Error` goes to `console.debug` fires once after `console_start` and never before it, after
  `console_stop`, or on a new page after the stop. A getter on the Error's own `stack` does NOT fire on this Chrome (0 in
  all four states), nor does a getter on a plain object. So the prepareStackTrace trick works here; the stack getter does not.
- `console_start(errors_only)` was tried and not shipped. Listeners in an isolated world see none of the main world's
  uncaught errors or unhandled rejections (0 of 4, while a main-world listener on the same page saw 4): Chrome dispatches
  the error event in the world of the script that threw. The `Log` domain gives no entry for an uncaught exception or a
  rejection either. An error listener in the main world would work but is page-visible, which defeats the point.

### Quiet console capture (`console_quiet.py`, `console_start(mode="quiet")`, the default)

- Measured on Chrome 159.0.8154.60 headless (`tests/test_console_probe_e2e.py` prints the numbers): with Runtime enabled,
  `Error.prepareStackTrace` fires for `console.log`, `debug`, `table`, `info`, `warn`, `error`, `dir`, for a getter on
  `Error.prepareStackTrace`, and also for an error the page throws or an unhandled rejection (Runtime.exceptionThrown).
  Getters on an Error's `stack` or on a logged object never fired. Public detectors do not catch any of it.
- `Console.enable` (deprecated, still works) delivers `messageAdded` with `level`, `source` and a formatted `text`
  ("Error: q", "[object Object]", "hello 1"), and none of the probes fires. `Log.enable` gives nothing for console API
  calls (only browser entries such as a failed load). Neither domain reports an uncaught exception or an unhandled
  rejection, so quiet mode installs a document-start script (`Page.addScriptToEvaluateOnNewDocument` plus one
  `Runtime.evaluate` for the open document; neither needs the Runtime domain on) that listens for `error` and
  `unhandledrejection` and writes one `console.debug` line with a secret per-process prefix, read back from
  `messageAdded` and filed under `get_page_errors`.
- The script must not do anything a page can observe: no `JSON.stringify` or string methods (a page can replace
  them, or define `Object.prototype.toJSON`, later), no getter of the event looked up at fire time (references are
  taken at document start), and above all no read of `error.stack`: that runs the page's `prepareStackTrace` for an
  error it never read, and the probe fires (mutation-checked: `thrown_pst` and `thrown_stack_getter` went to 1).
- What quiet mode cannot see: object contents (text only), stacks, errors thrown before the script was installed on
  the open document, a frame in another process (Console is per target), messages of a frame loaded before a
  `console_start` that the init script did not reach. The reply and `console_get` (`mode`, `mode_note`) say which mode ran.
- A main-world wrapper of `console.*` was not built or measured: the Console domain already gives the text, and a
  wrapper is visible to `toString` and property checks.

## Response bodies

- Chrome forgets a response body when the document that loaded it goes (a 324-byte JSON reply read after a navigation
  answered "No resource with given identifier found"), and reading bodies eagerly at `loadingFinished` lost the same
  race on a page that navigates as its fetch resolves (Chrome 157). Keeping bodies is opt-in, settled by the developer:
  `network_start(keep_bodies=True)` turns on durable messages with `Network.configureDurableMessages`
  (`CAPTURE_BODY_BUFFER_BYTES`, 64 MB, the oldest dropped; `CAPTURE_BODY_MAX_BYTES`, 10 MB), which answers, so the
  result says "keeps" and states the cost. A Chrome without that command gets `Network.enable(enableDurableMessages)`,
  and the result says it asked but Chrome did not confirm.
- A plain `network_start` sends the plain `Network.enable` origin/main sent and keeps nothing; on a tab that kept bodies
  before, it sends `configureDurableMessages({})` so new ones stop being kept. A body lost to a navigation then reads
  "the page navigated ... network_start(keep_bodies=True) keeps bodies" (the request's `loaderId` against the tab's
  current main-frame document), not the raw CDP error.
- Kept bodies survive a same-site and a cross-site navigation, a later plain `Network.enable` from another tool does not
  turn keeping off, and 300 fetches loaded no slower (0.18 to 0.20 s kept, 0.17 to 0.25 s not, two runs each, two
  sessions). On Chrome 157 nothing drops bodies already kept: not `configureDurableMessages({})` (it only stops keeping
  new ones), not smaller sizes, not `Network.disable`. They belong to the tab's DevTools session: another session cannot
  read them (measured), and Chrome holds them until that session ends (tab or browser closed; that the memory is then
  freed is not measured).
- Every `network_start` forgets the request ids, so an old body cannot be looked up later, and bumps
  `_NETWORK_GENERATION`: a `network_get` still waiting on Chrome across a restart returns an error, not a body from
  before it.
- `network_get(fields=)` picks after the masking (`_only_fields`), so a path into a body never reaches a value the whole body
  would have hidden, and it reads the body whole before cutting: a field past `max_body_bytes` was not findable otherwise.
- `network_get` never slices its JSON (`[:50000]` cut a body in half and returned text that did not parse): past 50,000
  characters it returns `{entries, omitted, note}` with the oldest left out, the whole envelope counted. With
  reveal_values="body" the warning is `reveal_note`, so the size `note` never replaces it (it did). URLs longer than
  `max_url_len` (200) are cut after masking, with `url_cut` saying how much and how to get it whole; `list_frames` does
  the same.

## Response bodies to files (`network_start(save_bodies=...)`)

- Saving runs on a CDP connection of its own per browser (`body_saver.py`, thread `mcp-stealth-bodies`), not the
  tab's session: a popup that opens the API URL itself has its body in its first document response, which only a
  client holding the new target until `Network.enable` is in place sees; the tab's own capture (`network_get`,
  `keep_bodies`, `intercept_log`, `export_har`) is left as it is; and kept bodies belong to the session that asked.
  It holds pages (browser level) and out-of-process iframes (page and frame sessions), not workers, with the hold
  and release rules of `adblock.md`; the release over a new connection is shared (`target_release.py`).
- Its page and frame sessions still auto-attach dedicated workers, only to run and detach them. With an iframe-only
  filter Chrome paused each worker for that `waitForDebuggerOnStart` all the same and nobody ran it: a page's
  worker never started while saving ran (measured, Chrome 158, 0.32.1 and 0.33.0;
  `test_workers_of_held_pages_and_frames_still_run`). A filter does not exempt a target from a client's hold.
- On a held target `Network.enable` with buffer sizes answers in 10 to 14 ms and `configureDurableMessages` in 3 to 4
  (Chrome 157). The hold cost, median of 20, two rounds: `tab_new` 128 ms without saving, 129.5 with; a
  `window.open` popup's first request 15.2 ms without, 18.4 with.
- Durable messages are what keep the bodies, not reading at `loadingFinished` on our own session: without them and
  the buffer sizes, the page that navigates as its fetch resolves lost its body ("No resource with given identifier
  found", counted `body_gone`) in 2 of 2 runs of the 12-page test; with them 12 of 12.
- Memory, measured twice: 48 MB of bodies raised Chrome's total RSS by 50 to 52 MB over the same run unsaved
  (none of it in the browser process), and stopping (the saver detaches every session) gave 46 MB back.
- A plain `network_start()` never stops saving, settled by the developer: agents call it again out of habit, and a run
  that stopped there unseen at page 9 of 50 is what the feature exists to prevent. It says `body saving continues`.
  Saving ends only on `save_bodies=[]`, a new non-empty `save_bodies` (the old run's final counts stay under
  `previous`), a close of the browser (`_ensure_browser_dead` stops it first, so finished bodies are written), the
  browser going away, the server's exit (`body_saver.shutdown()` in `_stop_all_browsers`) and the watchdog. An end by
  itself (watchdog, connection lost while the browser lives) is said once on the session's next tool result.
- Every matched response is settled exactly once (`_settle_locked` pops it): saved, or a counted reason, and
  `matched == saved + pending + not_saved` holds in every status. A line is checked, written and counted under one
  gate that `_end` also takes, so a body is never both written and counted `stopped`. A body being read when its tab
  closes is left to its read. CORS preflights are not counted. "Matched" is decided at `requestWillBeSent`, so a
  redirect is one request, and one whose later hop matches counts.
- The files are masked as `network_get` shows them; the status masks URLs whatever mode the files were written in,
  since it lands in the transcript. `auth` is itself a secret name: every value under it is hidden, its `user` too.
- Refused in the person's own browser (the launcher's, or `attach_to_chrome`): saving reads every tab. Filtering to
  `owned_targets` is the open alternative.
- `helpers.append_private_line`: two `openat(O_CREAT)` of one new name at once fail now and then with ENOENT on macOS
  although the folder is open (22 of 600 opens, 4 threads; a plain path open never did), so the open is tried again.

## Cancelled calls

- A client's cancellation reaches the tool as `CancelledError` in the request task. Anything that waits on a separate
  task with `asyncio.wait` (the dialog guard in `_app`, `_dispatch_input`) must cancel or stop that task itself, or it
  runs on unseen; see "workflow_status, run ids and cancellation" in honest-reporting.md for the measurements.
- Run records (`workflow_status.py`) are per MCP session, 30 kept, a running run never dropped, and are plain data:
  nothing there holds a tab or a browser, so a closed browser needs no cleanup.

