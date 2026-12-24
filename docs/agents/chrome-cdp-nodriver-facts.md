# Chrome, CDP and nodriver facts

Part of the agent guide: [AGENTS.md](../../AGENTS.md) says when to read this. Its rules bind like the rest of the guide. Add what you learn about this topic here, not to AGENTS.md.

Platform truths, not preferences. Each one cost a release.

## Chrome 158 cookie key and the move to `v11`

- Chrome 158 on macOS encrypts with another key outside its default user-data folder, so in every profile this server
  opens: `KeychainKeyProviderUserDataDirProtection` (new in 158, `ENABLED_BY_DEFAULT`, Chromium CL 8603400) makes
  `browser_process_impl.cc` mark `v10` unavailable and write `v11` (same "Chrome Safe Storage" item, salt "pepper").
  Beta 158 read none of Chrome 157's `v10` cookies and deleted them (1172 to 0 rows, copy of a real profile); the kill
  switch `--disable-features=KeychainKeyProviderUserDataDirProtection` kept them. Chrome 157 reads only `v10`. Not the
  Keychain ACL (lists `com.google.Chrome.beta`, no dialog). `applies` reads the major from Info.plist (free), not the
  framework (1 to 2.4 s; 157.0.8103.39 names the feature nowhere, 158.0.8127.18 twice). Stable 158 due 17 Nov 2026,
  feature on at its branch tip, no field trial.
- `cookie_migration` moves cookies to `v11` when Chrome 158+ on macOS opens a profile outside Chrome's default folders
  whose launched sub-profile holds a `v10` cookie, in this order:
  1. `_prepare_cookie_move` never opens or writes the profile: it copies its cookie databases and journals to
     `storage-states/pre-v11-migration-*-db` (source unchanged across the copy, `integrity_check` on it, every file and
     folder fsynced); a headless Chrome with the flag (`_cookie_flag_arg`, via `_disable_features_arg` so nodriver's
     list survives) reads every cookie from a temporary user-data folder holding only the copy's `v10` rows (5 of 5: the
     Keychain key does not depend on the folder); the backup goes through `write_durable` (O_EXCL and O_NOFOLLOW
     temporary file, fsync, rename, folder fsync) and is read back; the databases must still match the decision's
     fingerprint.
  2. `_cookie_preflight`, read only.
  3. `_commit_cookie_move`: the marker, durably (`.mcp-stealth-v11-migration.json`, `pending`, `version` 2, the profile
     folder's real path, the sub-profile, the backup's sha256 and count); then `strip` deletes the `v10` rows beside the
     `v11` ones: every database checked first, then each in a `BEGIN IMMEDIATE` transaction rechecking that each row is
     in the backup by key and is the copy's very row (digest of every column but `last_access_utc`).
  4. Only now the vertical tabs and brave_lean settings (in `browser_launch`), `clean_profile_state`, the window-state
     wipe and mkdir, so a refusal writes nothing in the profile. Chrome
     starts without the flag; `_finish_cookie_move` sets the cookies (`Storage.setCookies`) and compares keys and sha256
     digests of value, flags and partition, and expiry (within a second, or capped by Chrome's 400 days). All equal is
     `done`; else an error naming the keys, never a value, and it stays `pending`.
- The order is the guarantee (`test_a_crash_at_any_step_of_a_mixed_move_loses_no_cookie`: a `BaseException` at ten
  points, then the next launch ends with every cookie; also a real-Chrome kill after the marker). A crash before the
  marker leaves the profile as it was. After it, the next launch resumes if the backup matches the marker's digest and
  count and holds every loaded `v10` row still in the profile by name, host, path and partition (counted: two
  partitioned cookies of one name are two); else it moves again, carrying over rows only the pending backup holds (a
  half-done strip took them out).
- A pending marker is used only if it is version 2 and names this profile folder and the launched sub-profile (a move of
  Default resumed for Profile 1 set Default's cookies there). Refused: one for another sub-profile, until that one is
  launched; one from v0.16.1 or earlier (no digest, count or binding); one whose backup is missing or not the recorded
  file, which never starts a new move either, since part of the profile may be stripped already. Each refusal names the
  database copy, whether it passes `integrity_check`, and the steps to put it back.
- A failure while preparing: the flag if the profile holds no `v11` cookie (nothing touched, so the launch's own check
  passes), else a refusal. `v10` again after a `done` by the same major means this Chrome writes `v10` there (kill
  switch turned on remotely): the flag and no move, instead of a move on every launch.
- The flag is not a safe default (Beta 159, real Keychain): three `v11` cookies opened with it read 0 and left 0 rows; 5
  `v10` and 2 `v11` of one host read 0 and left 0 with and without it, while the `v10` rows alone read 5 with it and the
  `v11` rows alone 2 without. So the flag only for a profile read to hold no `v11` (`Plan.v11`); a mixed store is split
  (the reading Chrome gets a copy with only the `v10` rows, the launch the profile with only the `v11` rows once every
  `v10` cookie is in the backup); a database not read with certainty refuses the launch (`refuse`), nothing started or
  written. The refusal says what to do: close every Chrome on the profile and launch again, clone_chrome_profile to work
  meanwhile, restore a damaged database from a backup; persistent=False does not keep these logins.
- A decision holds only until something else touches the profile. `Plan.fingerprint` records the launched sub-profile's
  cookie databases and companions (`cookie_db.fingerprint`, absent files included; other sub-profiles do not matter).
  `_cookie_preflight`, right before the commit, refuses on a Chrome holding the lock or any change, since then neither
  the flag nor its absence is known safe; the server writes nothing in the profile before it, and a row written between
  it and the strip stops the strip. The lock is read three ways (`state.chrome_lock_state`): a `SingletonLock` naming no
  readable PID is unknown and refuses, never free. After the commit (fingerprint re-taken after its own strip) and
  `clean_profile_state`, `_cookie_preflight` runs again just before `_start_chrome`. Known limit: about half a second
  from that look to Chrome taking the lock, which no lock Chrome honours can span.
- A move unfinished after Chrome started (`_finish_cookie_move` false, or comparing or writing the done marker raised)
  closes that browser (`_close_after_cookie_failure`) and `spawn_browser` does not register it: left running, the next
  launch reused it and never resumed the move.
- Never read or write through a sub-profile, `Network` folder or marker that is a link (`candidate_databases`,
  `all_databases`, `read_marker`).
- A backup holds every cookie value in plain text. `cookie_migration.expire_backups` (at server start on a thread, and
  after each finished move) removes a backup and its `-db` copy once the marker says `done` (every cookie read back) and
  `finished_at` is older than `MCP_STEALTH_MIGRATION_BACKUP_DAYS` (14); at start `expire_backups` also removes one
  nothing refers to (no marker in its profile, or a done marker naming a later backup) past the retention. Nothing of a
  pending move goes: a retry carries cookies over from the backup before, and a damaged newest one leaves the older as
  the only copy. What stays is made 0600. Under a test it refuses the person's own folder, and `tests/conftest.py`
  points `server.STORAGE_STATE_DIR` at a temporary folder for every in-process test (a fake Chrome 158 in
  `test_profile_version` once wrote database copies into the real `~/.mcp-stealth/storage-states`).
- `remove_reader_leftovers` removes `mcp-stealth-reader-*` folders a killed server left in the temporary folder (older
  than an hour, named by no process; unknown keeps them).
- Beta never opens a profile with data (`beta_verdict`), so it never migrates. Tests use Beta 158 or newer as Chrome 158
  via a `chrome` script on the server's PATH, shorter than Google Chrome's path because nodriver takes the shortest
  candidate.
- Saved passwords are not moved (`cookie_migration` moves cookies only), so a cloned or server profile loses them to
  Chrome or Brave 158 unless they are moved too. Measured only with `--use-mock-keychain` (the mechanism, not real
  Keychain behaviour): a profile Brave 157 wrote outside its default folder, one `v10` login and one `v10` cookie,
  opened by Brave Beta 158.1.101.47: `passwordsPrivate.getSavedPasswordList` lists 0 (Brave 157 on a copy: 1), the
  `Login Data` row stays `v10` and unread, the cookie row is deleted. With
  `--disable-features=KeychainKeyProviderUserDataDirProtection` both read.

## Cookies on disk

- Cookie databases are SQLite with a rollback journal, not a WAL (Chrome 157, Beta 159: header says rollback,
  `Cookies-journal` beside it); a Beta 159 killed after setting cookies left a hot journal of 12,824 bytes.
  `mode=ro&immutable=1` reads the file as it lies (a killed transaction that deleted 40 `v10` rows read as 0 rows; a row
  only in a `-wal` went unseen); `mode=ro` refuses a hot journal (rolling back writes). So every decision reads through
  `cookie_db.read`: database, `-journal` and `-wal` copied to a private 0700 folder, opened normally so SQLite rolls
  back or replays there, `integrity_check` ok, each file's size, times and inode unchanged across the copy.
- Cookies are at `Default/Cookies` on older profiles, `Default/Network/Cookies` on newer ones (Beta 159 moved them
  between two starts); counting only the first makes a busy profile look empty.
- Chromium locks the **user-data root**, not `Default`/`Profile N`; checking a sub-profile reports every profile free
  while the browser runs.
- SQLite's `Connection.backup()` (not nodriver's CDP calls) on a database a live browser writes blocks inside C, ignores
  signals and hangs indefinitely: copy the file with its `-wal`/`-shm` companions and integrity-check the copy.
- `Network.deleteCookies` reports success whether or not anything matched and matches the exact stored domain, path and
  partition, so `cookie_delete` reads what exists, deletes those, and reads back.
- curl_cffi names a cookie given without a domain after the request host, and a host with no dot becomes
  `localhost.local`, so it was never sent on `localhost`; one put in the jar with the host itself (`localhost`, `::1`)
  is. libcurl also speaks `file://`, which `http_request` refuses.

## Identity and launch flags

- `Network.setUserAgentOverride` needs `user_agent_metadata`, or `navigator.userAgentData.brands` comes back EMPTY (no
  real Chrome's does), and a UA even to change only the language. Identity defaults to the real browser and machine in
  every mode; `_apply_fingerprint_to_tab` derives the hints from the UA in force. Never invent a default identity: a
  random OS or Chrome version over a real engine contradicts itself. Overrides are per launch, through `fingerprint`.
- The brand list's order comes from the major version: Chromium puts GREASE, Chromium and the product at positions
  `order[0]`, `order[1]`, `order[2]` of the permutation `major % 6`. `identity.brand_list` read the entries in that
  order instead, which is the same list only when the permutation is its own inverse: 157 and 158 matched, and every
  pinned identity on Chrome 159 sent Chromium, Google Chrome, Not/A)Brand where a real 159 sends Google Chrome,
  Not/A)Brand, Chromium (measured 17 Dec 2026, macOS, no override). A list a real Chrome never sends is a tell.
- The override's `userAgentMetadata` carries every field Chrome itself answers, not only the brands. Left out,
  `form_factors` read `[]` from `getHighEntropyValues(['formFactors'])` on the page and in each worker, and the
  `Sec-CH-UA-Form-Factors` header was missing, where plain Chrome 159 (headed and headless alike, macOS) answers
  `["Desktop"]` and `"Desktop"` (measured 17 Dec 2026, 170 values compared; `wow64` is false there). `ua_metadata_fields`
  sets `form_factors: ["Desktop"]` and `wow64: False`; `device_ua_metadata_fields` sets `["Mobile"]` for an Android
  phone UA and `["Tablet"]` for one without `Mobile` (the client hints spec values; the Pixel preset was measured over
  the page and the header, no real phone was). Both nodriver 0.48.1 and 0.50 have the two fields; `_ua_metadata_param`
  drops a field a nodriver does not know and logs which, rather than failing the override (brands would go empty).
  Chrome sends the high-entropy headers only after the page's `Accept-CH`, so a header test needs a page that asks.
- `Network.setUserAgentOverride(acceptLanguage)` is split on commas for `navigator.languages` and generates the weighted
  header: pass bare tags (`id-ID,id;q=0.9` reports a language named `id;q=0.9`). Weights Chrome would not generate go
  through `setExtraHTTPHeaders`.
- An override set over CDP reaches the page and not everything a page can compare it with (Chrome 158, measured
  8 Dec 2026). Accept-Language: page de-DE, dedicated worker en-US. hardwareConcurrency: page 8, worker 10.
  Timezone: page and worker Europe/Berlin, a cross-site iframe the machine's Asia/Jakarta. So a pinned or launch
  identity does not rely on them alone: the language goes into the profile (`identity_prefs`: `intl.accept_languages`
  and `intl.selected_languages`, which page, frame and worker all read), the timezone into the Chrome process as `TZ`
  (`patches.CHROME_ENV`, set only around `_start_chrome`'s `nodriver.start`, which has no `env` argument; not on
  Windows, which reads `TZ` in another format and was not measured). Zone names are checked with zoneinfo, and only
  by shape where Python has no zone database (Windows without tzdata, which is not a dependency). The CDP
  overrides are still sent: they cover `fingerprint_rotate` on a running tab, whose result says what they miss.
  hardwareConcurrency is not offered at all. `Emulation.setLocaleOverride` was left out: Intl keeps the UI language
  everywhere, as a person with an English Chrome shows, while the override would reach some contexts only.
- `identity_prefs.apply` keeps each value it replaced in `.mcp-stealth-identity.json` beside Preferences, and a later
  launch that no longer asks for it puts it back, unless the value changed since (the person's own setting then
  stays). `lang` on a launch takes the same path, so a one-off language does not stick to the profile.
- WebRTC: `--force-webrtc-ip-handling-policy` changed no candidate a page saw; the preference
  `webrtc.ip_handling_policy` did (`disable_non_proxied_udp` gave no candidate at all without a proxy).
- Do Not Track is the profile's `enable_do_not_track` (measured: page `navigator.doNotTrack` "1", request header
  `DNT: 1`; a worker has no doNotTrack in real Chrome either). A pinned `screen` goes into headless `--screen-info`
  (`_headless_screen_arg(pinned=...)`). A visible browser does not take it and the launch result says so: an emulated
  screen over a real display was not measured.
- `Emulation.setGeolocationOverride` survives navigations in its tab and is sent to every new tab with the rest of the
  identity. No permission is granted: in headless the page's request is refused, in a visible browser the person is
  asked. Granting it silently would hand every site the location.
- `identity_pin(geo_match=True)` sends one request to ipinfo.io through the pinned proxy (curl_cffi), a third party
  the result names. A failed lookup or one without a valid IANA zone writes nothing; a pool or `{session}` proxy is
  refused. `MCP_STEALTH_GEOIP_URL` points the tests at a local stand-in reached through a local stand-in proxy.
- nodriver 0.50 does not pass `Config.lang` on, its `add_argument` refuses `--lang`, and macOS Chrome ignores the flag
  anyway: a `lang` other than en-US goes through the Accept-Language override, as a fingerprint does.
- Headless Chrome reports an 800x600 screen whatever `--window-size` says, smaller than the default 1280x800 window,
  which no machine shows. `_headless_screen_arg` passes only `--screen-info`: the main display's size and work area
  (`NSScreen` on macOS), or the smallest common size holding the window; `devicePixelRatio` stays 1 and `colorDepth` 24,
  as headless reports. Headed is untouched, a caller's own `--screen-info` wins, and `fingerprint_audit` warns on a
  window larger than its screen.
- Chrome 157 on macOS lists 199 speech voices, 180 local and 19 "Google ..." from its Network Speech component
  extension, headless or not, even with no CDP client. They arrive in two steps (the first `voiceschanged` may hold only
  the 19): read the list once it settles. `--disable-component-extensions-with-background-pages` saves about 0.27 GB but
  leaves the 180 local voices and no Google one, which pages can read: light mode only, and `fingerprint_audit` warns on
  it. No `--disable-features` name was found that turns off Gemini or Hangouts alone.
- Chrome honours only the last `--disable-features`, and nodriver puts its own (`IsolateOrigins,site-per-process`)
  first, so a second one silently drops nodriver's list: build one with `_disable_features_arg`.
- Site isolation is on in every browser this server starts. nodriver 0.48 and 0.50 pass
  `--disable-features=IsolateOrigins,site-per-process`, but `site-per-process` is a switch, not a feature
  (`SitePerProcess` is), so Chrome ignores it. Chrome 157 and Brave 157, fresh profiles, a page with a cross-site and a
  same-site iframe: with or without the flag the cross-site iframe is its own `iframe` target, same renderer count
  (Chrome 10, Brave 4); only `--disable-site-isolation-trials` or `--disable-features=SitePerProcess` put it in process
  (8 and 2). The full E2E suite passed on both with the flag removed, no failure caused by it. It stays:
  `IsolateOrigins` with an origin list can come from a field trial on a profile with a variations seed, which no
  headless test profile fetched, so removing it is not proven to change nothing there. Refs, the frame walk and hit
  tests are built for out-of-process frames.
- Every launch adds `--disable-default-apps`: otherwise a new profile installs Google Docs Offline and Web Store
  Payments (two more renderers, about 0.2 GB), paid on every `persistent=False` launch.
  `--disable-background-networking` saved the same but also stops Safe Browsing and variations updates: light mode only.
- Google Chrome 158 ignores `--load-extension` and logs "--load-extension is not allowed in Google Chrome, ignoring",
  even with `--disable-features=DisableLoadExtensionCommandLineSwitch`; Brave 158 still loads it. `Extensions.loadUnpacked`
  works on both over the ordinary websocket with no flag (nodriver's docstring says it needs `--remote-debugging-pipe`
  and `--enable-unsafe-extension-debugging`; measured 10 Dec 2026 on Chrome 158.0.8127 and Brave 158.1.100: it returns
  the id and the service worker runs). Errors: "File path cannot be resolved", "Manifest file is missing or
  unreadable". So any local process holding the DevTools port can load an extension too (the known limit of the port).
  `extensions.py` uses it for the `extensions` setting, after the start and before the first navigation.
- The first document after startup loads images despite `--blink-settings=imagesEnabled=false` (later ones obey), so
  light and testing modes go through `about:blank` first.

## Shared and service worker client hints

- On Chrome 158, a process `--user-agent` switch (headless default, any fingerprint UA) plus a page
  `Network.setUserAgentOverride` left `getHighEntropyValues(['fullVersionList', 'platformVersion'])` empty in
  shared and service workers, while pages and dedicated workers returned the full values. Worker requests carry no
  `sec-ch-ua` in plain Chrome either, so that part is not a leak.
- `worker_identity.py` fixes it on its own browser connection: `Target.setAutoAttach(waitForDebuggerOnStart, flatten)`,
  the same UA and metadata on each shared and service worker before `Runtime.runIfWaitingForDebugger`. Setup has a
  deadline and fails open; every held target is released on error, timeout, connection end and shutdown.
- The worker identity, adblock and body saving watchdogs judge a heartbeat only on time the rest of the process ran
  (`process_pause.py`: a ticker thread notes the end of each pause; a silence counts from the later of the last
  beat and that end, and from now when the ticker has not run since). A C call holding the GIL (the first
  `import cv2` after an install: 3.7 s) stopped every heartbeat at once, and the worker identity watchdog turned
  the identity off for a connection that was fine.
- The worker's session stays attached for its life: `Target.detachFromTarget` right after the run dropped the override
  and the values read empty again (measured, Chrome 158).
- Except the service workers of Chrome's own extensions (`target_release.BUILT_IN_EXTENSIONS`): an attached session keeps a worker
  awake, and these three processes, about 220 MB, stayed for the life of every browser. Plain Chrome 159 had none left
  50 s after its start; ours had three until they were run and detached (22 Dec 2026). A person's extension is held.
- Let an extension's worker go only once it has started (`target_release.let_go_when_started`: it answers an
  evaluate, then 10 s). Detached in the moment it was run, it never registered Chrome's "Google" speech voices, which
  any page can list: missing in 4 of 7 launches of 0.44.2, and in 5 of 13 with block_ads alone in every release before
  (0 of 20 since, and the three processes still end). One launch that lists them proves nothing here: repeat it.
- `release_targets` leaves those workers out: attaching starts a sleeping one, 0.3 to 1 s each, and the exit with
  block_ads took 1.6 to 3.4 s for them (0.3 to 0.7 s without, 16 exits). Safe, because a service worker held by a
  connection that went away runs at once by itself (Chrome 158, 2 of 2); a popup does not.
- nodriver before 0.50 on Python 3.11: its listener could not be cancelled while messages came in, as 3.11's
  `asyncio.wait_for` returns the message and drops the cancellation. At stdin EOF the server then never reached
  `_stop_all_browsers`, 6 of 24 exits beside a loading page. `patches._patch_listener_can_be_cancelled`,
  `tests/test_listener_cancel.py`.
- How a new page waits (Chrome 158). A popup that can script its opener (`canAccessOpener`) is paused while any client
  auto-attaches with `waitForDebuggerOnStart`, even one whose filter leaves pages out (with pages filtered out it froze
  with its opener, `test_a_browser_whose_tabs_are_all_its_own_behaves_as_before`), and goes on at the first
  `runIfWaitingForDebugger` from any client. Any other new page, a `target=_blank` tab for one, waits for each attached
  client's own run: detached without it, the tab never loaded and a suite hung for hours on it.
- So pages are attached only to be run and detached. Every page is run, except a scriptable popup while block_ads or
  body saving runs on this browser (`_page_holder`): run here first, it sent its requests before their Fetch rules were
  in place (4 of their E2E tests). Each of them runs pages itself after its setup and on its failure paths.
- A clean close does not rescan targets over a fresh connection: that spent its whole 5 s budget on every close
  (0.7 s became 5.7 s). The fresh-connection release runs only when the own release failed.

## Tabs, navigation and evaluate

- Chrome lists page targets in neither tab nor creation order: keep tab order by the server's own list. Chrome 157, tabs
  opened A, B, C, D, then C activated: `Target.getTargets` gave C, B, D, A, `/json/list` C, D, B, A (by last activity),
  nodriver's `browser.tabs` A, B, C, D. A page that failed to load reads `chrome-error://chromewebdata/` as
  `location.href` but keeps the failed URL in `TargetInfo.url`, so a saved tab list keeps it.
- `patches._patch_tab_get_keeps_session` replaces `Tab.get` on 0.48 and 0.50: `Page.navigate` answers once the
  navigation has committed, and a URL that already matches is not waited on. Up to 0.48 `Tab.get` ends in `await self`,
  a half-second sleep, on every navigation; our earlier 0.50 patch waited up to half a second for the URL to change,
  always paid when reopening the current URL. Up to 0.48 the class refuses plain assignment (`type.__setattr__`) and
  `Tab.target` is read-only (`_target`).
- `Tab.wait(t)` is only `sleep(t)`: `wait_for_navigation` slept its whole timeout and said `navigated`. Use
  `_wait_load_complete`.
- `tab.evaluate` returns `ExceptionDetails` when the script throws instead of raising: check for it (`_eval_checked`),
  or the error reads as the value. `tab.evaluate(expr, return_by_value=True)` can STILL return a `RemoteObject`: unwrap
  via `v.value if hasattr(v, "value") ...` before casting. Its deep serialization leaves `value` empty for any object or
  array, so the `evaluate` tool calls `Runtime.evaluate` itself. Without `await_promise=True` every async expression
  returns `null`, silently.
- Top-level `await` in `evaluate` and `frame_evaluate` uses `Runtime.evaluate` `replMode` (what the DevTools console
  uses), but never as the default. Measured on Chrome 158 through nodriver 0.48.1 and 0.50.99, the same: it gives the
  top-level await and the last expression's value, and it changes three things a caller relies on. A promise or
  thenable as the last expression is not awaited by `awaitPromise` (`Promise.resolve(7)` came back as `{}`, an async
  IIFE too); `let`/`const`/`class` of a name an earlier plain evaluation declared is refused ("already been
  declared"); only names declared in replMode itself can be re-declared. Exceptions, plain values, `this`, function
  declarations and syntax errors read the same. So `top_level_await.py` runs the text as before, and only when
  Chrome refuses it at compile time with "await is only valid in async functions" (nothing ran, so a second run
  repeats no side effect) runs it again in replMode, asking for the value by reference: a promise result is
  settled with `Runtime.awaitPromise`, an object is read with `callFunctionOn(function(){return this})`. Do not
  switch replMode on for every call. In a same-origin frame `contentWindow.eval` has the same refusal, and its
  SyntaxError belongs to the frame's realm (`e.name`, not `instanceof`): `await expr` runs as `return (expr)` in the
  frame's own `AsyncFunction`, several statements go to the isolated world in replMode. `wait_for_function` wraps
  its expression as `await (expr)` in an async function, so `await` already works there and statements do not.
- The 120 s "moved to a background task" on a long `evaluate` is the MCP client (Claude Code's default 120 s tool
  timeout), not this server: `timeout_ms=180000` with a 130 s page script returned its value after 130.0 s over
  stdio. The server's own cap is 600000 ms, then a timeout error that says the script was not cancelled.
- Chrome omits CDP fields it used to send, which nodriver indexes directly: a missing `sameParty` (cookies) or
  `privateNetworkRequestPolicy` (`ClientSecurityState`) raises KeyError **inside the event listener**, killing it, so
  captures come back empty instead of erroring. `patches.py` fills the documented defaults; `patches.status()` reports
  what applied.
- Save localStorage and its origin in one isolated evaluation. On restore, compare the receiving document's origin before writing in that same evaluation. Neither operation falls back to the page world.

## Keys, mouse and page input

- A key event with only `key` fires keydown but no keypress, so Enter never submits. `key_event_params` fills `code`,
  the virtual key code and `text`, and leaves out `nativeVirtualKeyCode`: with it, `Input.dispatchKeyEvent` on a key the
  page does not consume holds every later mouse event for 5 seconds on macOS, until the next navigation (a Chrome shared
  between test scenarios hides it: the stall survives `reload`).
- `send_keys` types character by character: `Element.send_keys` sends only `char` events (a keypress with an empty
  `key`, no keydown; no keyboard does that), and a newline sent so adds nothing. `_type_keys` presses real keys; macOS
  select-all also needs `commands=["selectAll"]`. `fill` presses Enter between lines only in a textarea or
  contenteditable, since in a single-line field Enter submits the form.
- Held input (`held_input.py`), measured on Chrome 158 headless over CDP: a single `keyDown` reaches the page once, however
  long the key stays down (`repeat=False` in `key_down`; 1 keydown in 0.9 s). Chrome repeats nothing by itself, so a held
  key repeats the way a keyboard does: `keyDown` with `autoRepeat=true` after 500 ms and then every 33 ms, from a task per
  key, never for a modifier key (`repeat=True` is the default). A key held 1.5 s sent 29 repeats, the first at 501 ms.
  `press_key(hold_ms=400)` gave keydown and keyup 401 ms apart. `mouseReleased` needs the `buttons` mask that remains
  (0 for the only button): a middle release sent with buttons=2 lost its pointerup (mutation check). A `mousePressed` with
  buttons=0 still gave the right button pointerdown with buttons 2 (Chrome derives it from `button`), so the press mask is
  sent for correctness, not because anything broke without it (mutation check, nothing failed). Right gave pointerdown
  (buttons 2), mousedown, contextmenu, pointerup (buttons 0), mouseup, all trusted. A `mouseMoved` with `buttons=1` is a pointermove with buttons 1: `move_pointer`
  reads the held state for it, so a drag move is never a hover. With Shift held a letter's key and text are the capital
  (`held_input._shifted`); digits and punctuation are not changed, since that depends on the layout. Modifier keys on their
  own (Shift, Control, Alt, Meta) are in `identity._NAMED_KEYS` with the codes ShiftLeft, ControlLeft, AltLeft, MetaLeft.
- A sparse drag is not a drag to many pages. On `tests/fixtures/drag_detectors.html` (four detectors: 5 pointermoves,
  3 moves each within 10 px of the one before, a move within 6 px of the press, 4 positions seen by
  `requestAnimationFrame`) two moves 25 px apart, what `mouse_drag_path` sent for three points, passed none; 8 moves of
  6.4 px passed all; 6 moves of 8.5 px failed the dead zone. `humanize.fill_stroke` adds moves on the line between
  the given points so none jumps more than `max_step_px` (5); the given points stay exact. A move costs Chrome about
  16 ms to dispatch (20 steps asked for in 24 ms took 320 ms), so a long stroke runs no faster than that, and the
  default duration (12 ms a move, 150 ms at least) is a floor on pacing, not a promise of speed. 150 ms: a time detector
  (gesture at least 100 ms) also ignored 2 moves in 24 ms.
- A gesture runs inside `_dispatch_input`, which gives up after `TOOL_ACTION_TIMEOUT` (30 s), so `drag_and_drop` and
  `mouse_drag_path` refuse a stroke that would take longer than that less 5 s before sending anything.
- Do not call `Tab.mouse_move`: it interpolates from (0,0), not the cursor, sweeping a diagonal that fires hover
  handlers, then sends a `mouseReleased` the page sees as a stray mouseup. Use `move_pointer`, or `humanized_move` for a
  path.
- `DOM.getNodeForLocation` takes document coordinates, every other CDP position here is viewport-relative: add the
  scroll offset, or a scrolled page is hit-tested at the wrong spot.
- `window.devicePixelRatio` includes zoom, which a persistent profile remembers per host (a host once zoomed to 90%
  reports 0.9); a clip still rasterises at CSS size. E2E tests use `persistent=False` for this, and to stay out of the
  real profile.
- `Element.select_option()` takes no argument and selects the `<option>` it is called on, so on a `<select>` with a
  value it raises (the `select_option` tool did). CDP input wants `MouseButton`, not a string.
- `Input.dispatchMouseEvent` `buttons` is the bitmask of buttons HELD (left 1, right 2, middle 4, back 8, forward 16):
  the press carries the pressed button's bit, the release 0. nodriver's `Tab.mouse_click` defaulted `buttons=1` for every
  button and sent it on the release too. A right press then claimed the left button was down: Chrome sent mousedown,
  contextmenu, mouseup, auxclick (`buttons` 3 then 1) and no pointerdown or pointerup, so a game on `pointerup` never
  reacted and the sequence looked like a bot. `patches._click_with_button_masks` replaces the body of `Tab.mouse_click`
  and `humanize.button_mask` is the one place the mask comes from. Measured in headless Chrome 159, macOS (17 Dec 2026),
  type:button:buttons per event: left `pointerdown:0:1 mousedown:0:1 pointerup:0:0 mouseup:0:0 click:0:0`; right
  `pointerdown:2:2 mousedown:2:2 contextmenu:2:2 pointerup:2:0 mouseup:2:0 auxclick:2:0` (contextmenu on the press, as on
  macOS); middle `pointerdown:1:4 mousedown:1:4 pointerup:1:0 mouseup:1:0 auxclick:1:0`. `pointerType` is "mouse" on
  pointer events, click and auxclick, and empty on mousedown and mouseup. In a headed window an unprevented
  `contextmenu` opens Chrome's own menu, as for a person; headless has no menu. `tests/test_click_point_e2e.py` pins it.
- `DOM.getContentQuads` returns four points ordered by the ELEMENT'S own corners (its top-left, top-right, bottom-right,
  bottom-left), and the order turns with `rotate()`. nodriver's `Position` unpacks them as a rectangle (point 0 as
  top-left, point 2 minus point 0 as the size), so under `rotate(270deg)` a 145 px tile at left 641 pressed at x + width
  (the visual right edge). `quad.QuadPosition` (installed over `Element.get_position`) keeps the points: left, top, width,
  height are the bounding rectangle, `centre` is where the diagonals of the four points cross (equal to the mean, and to the bounding rectangle's
  centre, for any affine transform; under `perspective` the mean is off by 3 to 12 px, measured on cards turned 35 to 70
  degrees), `point(fx, fy)` is a fraction of the element's own box through its transform (a projective map of the four
  corners, exact under perspective). The quad of an element partly or wholly behind the viewer is not a convex
  quadrilateral (its corners cross), so the centre falls back to the mean and only a hit test says whether it is on the element.
- Events do not cross a document boundary: a capture listener on the top window sees nothing of a click inside an
  iframe, same-origin or not. `trace_events` therefore installs its listeners in the target frame's isolated world
  (`refs.evaluate_in_frame_world`); a cross-origin iframe is its own target with its own connection (`_frame_conn`), found
  from a point by `DOM.getNodeForLocation` (it returns the owner `<iframe>`, then the point is asked again in the frame's
  own coordinates). getBoxModel
  answers in the element's own document coordinates: a frame's border box takes its offset from the content quad.
- Hover before pressing: menus and overlays that render only on hover (Canva, Figma, Notion) are unreachable with a bare
  `mouse_click_xy`, hence `move_first=True` by default.
- `navigator.clipboard.writeText` needs BOTH a trusted gesture (`mouse_click_xy` gives one, a JS `.click()` does not)
  and OS window focus (even a real click is refused when the window is not frontmost: `tab_focus()` first).
- `Element.text_all` is `textContent`-based and includes `<script>` bodies: use innerText semantics for what a human
  reads.
- `:has-text()` is a Playwright-ism, not valid CSS: `querySelector` throws on it (it surfaced as a bare "DOM Error while
  querying").

## Cloudflare, Turnstile and search pages

- `auto_verify` looks once after load (`_cf_first_look`) and returns at once on "none". It keeps the old 0.6 s second
  look only when a challenge may still be coming: the page is not `complete`, an inline script or `link` names
  Turnstile, or a request to `challenges.cloudflare.com` was already made. A widget a bundled script injects after load
  without those traces is no longer waited for; the old wait covered only its first 0.6 s and cost every navigation 0.6
  s.
- `Tab.verify_cf` clicks the best template match however poor, so on a page with no widget it clicked something and
  reported success. `_cf_template_click` applies a threshold; a challenge click reports what `_cf_after_click` observes.
- A Turnstile checkbox vanishing after the click is not a pass: it goes while the page submits (`?__cf_chl_tk=...`),
  before verification and the redirect. So `solve_turnstile_oscursor` keeps its fixed 8 s of scoring until a pass signal
  holds on any site, not just one demo page's look. It takes about 16 to 20 s standalone, 45 to 50 s in the MCP server
  (native steps run slower there); 35 s timed out during scoring, hence the default of 50.
- SERP scraping soft-blocks on datacenter IPs and cold headless profiles: Google and Bing bot-wall a fresh profile, a
  warm persistent one in a real browser passes, and `engine="brave"` gives the richest results, with relative dates. An
  empty SERP is usually the environment, not the code.

## Windows

- `os.kill(pid, 0)` is no liveness probe on Windows (0 is `CTRL_C_EVENT`, sent via `GenerateConsoleCtrlEvent`;
  `signal.SIGKILL` does not exist): every close reported Chrome still running. Probe through `_process_exists`
  (`OpenProcess`/`GetExitCodeProcess`, `state._win_pid_alive`), never `os.kill(pid, 0)`. Two probes missed
  it until 0.26.1: `presence._pid_alive`, whose Ctrl+C stopped the Windows fast test job a few seconds into
  the overlay tests in every run since at least 0.25.12, and `browser_recover`'s. A test now fails on any
  `os.kill(x, 0)` in the package without a `win32` branch before it (`test_focus_restore.py`).
- Nothing on the event loop may shell out to `ps` on Windows: a person's machine has none, the runner's is Git Bash's.
  `_process_command` ran it at every close, blocking the loop 1.1 s up to its 3 s timeout. Command lines come from
  `state.process_table()`.
- nodriver 0.48 starts `update_targets()` as tasks nobody awaits, on every target event and in `Browser.wait` and
  `Tab.sleep`. On a closing browser each fails, asyncio logs "Task exception was never retrieved", and FastMCP's Rich
  handler renders the traceback on the event loop: 1.1 to 1.3 s each on the Windows runner, five per close, which the
  idle reaper took for idleness, closing an instance just spawned. `patches._patch_background_target_refresh` ends those
  tasks quietly; an awaited `update_targets` still raises.
- A module-level import of POSIX-only `fcntl` kept the server from starting on Windows, unnoticed with no test there.
  CI's Windows jobs guard it; `test_smoke` imports the server with `fcntl` hidden.
- Windows keeps no POSIX mode bits (files read back `0o666`): tests of `0600` skip there, and
  `http_transport.load_or_create_token` refuses its own token file from the second `--http` start (open).
- Windows CI (Google Chrome 156, system install): a profile outside the default user-data folder gets none of its
  cookies back on the next launch, though they are written (`v10`, DPAPI key intact in `Local State`) and not deleted;
  nodriver alone does the same, so it is Chrome. App-Bound reports `SupportLevel` 4 (not the default folder). Open;
  Linux and macOS pass the round trip (`test_cookie_close_e2e.py`).
- Windows CI: a server process's first screenshot (`screenshot`, or `click_turnstile`'s template match) does not answer
  within 60 s (150 s in a probe); later ones take 1.2 s. Not the `cv2` import. Open; an `xfail` in
  `test_protocol_e2e.py` records it.

## Downloads (Chrome 158, macOS headless)

- `Browser.setDownloadBehavior` accepts `default`, `allow` and `allowAndName`; `allow` and `allowAndName` require
  `downloadPath`. With `eventsEnabled=true`, the browser connection receives `Browser.downloadWillBegin` followed by
  `Browser.downloadProgress`; with it false, no events were delivered. The progress sequence ended in `state=completed`
  with `receivedBytes=totalBytes` and `filePath` on the final event.
- `default` still downloaded in headless Chrome, but used Chrome's existing Downloads folder rather than the supplied
  path. `allow` used the supplied path and the suggested filename; `allowAndName` used the supplied path but the file
  name was the download GUID. The behavior and events remained active after the setting CDP connection was no longer
  used, so they are browser/context state rather than a client-socket setting. The setting applies to the default
  browser context when `browserContextId` is omitted; separate contexts can be configured independently.
- A blocked/dangerous-file result is represented by a terminal `downloadProgress` state of `canceled` (the event does not
  itself include a human-readable reason). A download permission denial or a link that never starts emits no download
  events. The server must therefore report the observed terminal state and not infer a reason that Chrome did not expose.
- Two same-name downloads under `allow` use Chrome's collision suffixes. Server-managed downloads (headless, and a visible
  throwaway profile, whose files otherwise land in the person's Downloads) use
  `allowAndName`, then publish a sanitized suggested name through a no-follow, no-overwrite rename inside the managed
  folder so path components in a suggestion cannot escape it.

## A list that opens under a resting pointer (jQuery UI 1.12.1, Dec 2026)

- Its menu holds back the first `mouseover` and applies it at the next `mousemove`, wherever that is, with no new `mouseover`
  inside the target: a click on the third item chose the one the pointer had rested on, with one move or two on the
  target. `server._arrive` first moves one pixel where the pointer already is (`humanize.resting_at`), then goes there.

## FedCM account chooser

- Chrome's `FedCm` CDP domain works in headless Chrome 157: `FedCm.dialogShown` carries a dialog id, type, title, subtitle and accounts; `selectAccount` makes the page receive its assertion token and `dismissDialog` rejects the page request with `NetworkError`.
- `FedCm.enable` belongs to the tab session that calls the Identity API. This server enables it only on owned tabs, except tabs already open when `attach_to_chrome` connected; use `tab_new` to open that page. Later server tabs and owned popups are watched, and no `disable_rejection_delay` is sent. nodriver enables a CDP domain when a handler for one of its events is added.

## A top-level let or const stays for the page

- `Runtime.evaluate` outside replMode keeps a top-level `let`, `const` or `class` as a global lexical declaration
  for the whole page, so `evaluate("const L = 1")` then `evaluate("const L = 2")` fails with "Identifier 'L' has
  already been declared". Measured on Chrome 158 with v0.39.0 and the same on later builds: it is not new with top-level
  await. `evaluate` adds one line to that error (`top_level_await.redeclared_hint`): wrap the code as an async
  arrow function called at once, put it in a block, or use another name. Evaluation itself is not changed.

## nodriver's screenshot helpers sleep first (measured, 0.48.1 and 0.50.99, 22 Dec 2026)

- `Tab.save_screenshot` and `Element.save_screenshot` start with `Tab.sleep()`: 1 s plus `update_targets`. `screenshot()`
  took 1.13 s and the vision tools 1.05 s a picture; `Page.captureScreenshot` itself takes about 0.1 s. Use
  `image_output.capture_tab` / `capture_clip`; `tests/test_capture_path.py` holds it.
- That sleep also refreshed `Tab.url`. From 0.50 nothing else does after a link click, and a region capture (raw CDP all
  along) named the page the tab had left. A reply that names the URL calls `image_output.refresh_target_info` first.
- `Tab.wait_for` sleeps 0.5 s after each poll, also after the poll that found the element: something that appears
  100 ms in is reported after 1.1 s. The `wait_for` tool polls `query_selector` itself every 0.1 s.

## One element without the whole tree (measured, 22 Dec 2026)

- `Tab.query_selector` calls `DOM.getDocument(-1, pierce)` on every lookup: 153 ms on a page of 6,000 elements, 691 ms
  on 30,000, and `fill` with it 848 ms. `patches._patch_query_selector_without_the_tree` sends a selector lookup through
  `refs.select_one` (`document.querySelector` in the isolated world, then `DOM.describeNode`): 7 ms on both, `fill` 69 ms.
- It also turned the DOM domain off after a failure, so of two calls on one tab at the same time one lost its node
  ("Could not find node with given id", "DOM agent hasn't been enabled"). With that gone two fills sent together typed
  into one field, mixed, so the tools that type or press take turns per tab (`_app.tab_turn`), also as steps of
  `workflow_run` and `batch_actions`. Readers in `_TAB_SERIALIZED_TOOLS` queue the same way instead of answering "busy".

## Pixels on the server: `visual.py`, `wait_for_pixel`, `screenshot_burst`, `find_by_image(timeout_ms=)`

Measured on a local page with a 60 Hz canvas animation, headless, median of 40 (17 Dec 2026):

- `Page.captureScreenshot` with a `clip`: 35 to 100 ms a frame, in steps of about 16 ms (it waits for the next compositor
  frame; the size of the clip, PNG against JPEG and `optimizeForSpeed` made no difference). `fromSurface=False`: 300 ms.
- `Page.startScreencast`: a frame every 16.5 ms (JPEG or PNG alike), 15 ms from start to the first frame, under 1 ms to
  decode 1000x700. It sends a frame when the screen changes: a still page sends exactly one and then none. So the newest
  frame is what the screen shows, a wait for a change that never comes ends by timeout (and says it saw 1 frame), and
  the gaps between frames of a slow screen are not the source's speed (`FrameSource.ms_per_frame` takes the gaps under
  100 ms and is None without two of them).
- At `devicePixelRatio` 2 a clip of 200x100 CSS px captures 400x200 px, but a screencast frame stays at CSS size
  (1000x700) whatever `max_width` asks. The ratio is read off each image, never assumed; a template from a screenshot
  is in device pixels and `fit_template` scales it to the frame.
- A screencast frame carries `metadata.timestamp`, when Chrome made it. After an input a frame is taken only when it was
  made after the input was handled (`next(after=)`): one that arrived after the move but was made before it shows the
  screen without its effect. `tests/test_visual.py` holds the guard.
- One screencast per tab, shared (`visual.ScreencastHub`): the first `FrameSource` on a tab starts it, the others join, the
  last one out stops it. A frame is acknowledged once and decoded once and goes to every source, which crops its own region;
  a source that joins late is given the newest frame already received (a still screen sends no more). A long-running
  consumer (a rhythm or streaming wait) is one more source: `FrameSource(...).open()`, `next()`, `close()`. Not while
  `record_start` runs on the browser (`recording.active_for`), and not for a zoomed page (the capture is used then and the
  result says so). The hub is keyed by the target id and dropped with the tab (`_clear_tab_scoped_state` ->
  `visual.forget_tabs`), so nothing of a closed browser answers for a new one.
- Clipped `Page.captureScreenshot` calls on one tab must not overlap (measured, Chrome 159, headless): two that
  overlap leave the tab's view at the size of one clip (80x80) for good. Every screencast frame after it is that size, and
  only a navigation of the tab resets it (`Emulation.clearDeviceMetricsOverride`, a restarted screencast and set-then-clear
  do not). A single capture during a screencast only makes the frames that size while it runs and then they recover.
  `patches._patch_serial_captures` puts every `Page.captureScreenshot` of a target behind one lock (`patches.capture_lock`),
  so no tool can overlap them. Four `wait_for_pixel` calls at once on one tab used to do this (each fell back to clipped
  captures while the first held the screencast), and the frames of the first came out 80x80 or 32x32.
  The loss of the CDP transport seen with it was not reproduced here (headless, 4 to 12 overlapping waits).
- A capture whose caller gave up (a time limit, a cancelled call) goes on in Chrome. The lock used to be
  let go with the caller, so the next capture overlapped it, and with clips of one size the view then stays shifted by the
  clip's corner at its NORMAL size: no size check sees it, a navigation in the same tab does not repair it, and every later
  picture and coordinate is off (8 of 8 fresh tabs, Chrome 159 headless; 0 of 8 since). `patches._capture_alone` holds the
  lock until Chrome answers, at most 20 s. Never send `captureScreenshot` past `Connection.send`.
- A screencast frame is taken only when its size is the viewport's at CSS size or at device size (`scale_ok`), its width and
  height scale alike, and it is the size of the source's first valid frame. Anything else (80x80, 32x32, 1662x1626, a
  proportional frame at a scale the page cannot have) is dropped and counted. Frames of the wrong size for the whole first
  second end the screencast for that call, with the sizes and "navigating the tab resets it" in the note. A first frame that
  is one flat colour over the whole viewport is checked once per hub against one capture of the region: when the capture
  shows content the screencast is not trusted for that call.
- `wait_for_pixel` on timeout: on a still screen the newest frame is old (`frame_age_ms` 2000 and more) and is also
  current, because no change means no frame. The reply says so when the age is over 500 ms.
- A clipped capture is checked against its clip: one whose size is not the clip's size at the page's pixel ratio is retried
  once and then refused (`shot_region.size_mismatch`, `visual.FrameSource._capture`). No such check on `screenshot()` of the
  whole viewport: it compared the saved size with `innerWidth x dpr`, which a mobile emulation breaks (a 393 px screen with a
  980 px layout viewport), and was removed. A region capture of a stuck tab came out the right size when measured; only
  screencast frames showed the stuck view.
- `screenshot_burst` caps: 300 frames, 120 s (count x interval), a contact sheet of 100 frames at most 4096 px a side,
  60 loose PNGs, 4 million pixels a frame. Lighten and darken keep one image, so their memory does not grow with count.
- Frame time (17 Dec 2026, headless, 60 Hz canvas, measured against the page's own draw times): a screencast frame
  reaches the server 23 to 67 ms (median 27) after the page drew it, the first frames of a new screencast later (34 to
  70 ms). `metadata.timestamp` is not the draw time: it was a constant 33 ms after it, and up to 8 ms after the frame had
  arrived, so an age from it goes negative. `Frame.when` is the arrival (epoch seconds) and `frame_age_ms` counts from it;
  the picture is older by the draw-to-arrival time, which the tool cannot know per call and says so.
- `wait_for_pixel(then_key=, then_click=, press_after_ms=)` goes through `_dispatch_input` (the same path as `press_key`
  and `mouse_click_xy`): that path's own work runs before the event is made, a few ms, so `sent_ms_after_frame` reads
  a few ms over `press_after_ms` and says so. A click hovers (one move) before the wait, not after it.
- Objects (`visual.split_objects`): 8-connected, so two squares that touch by a corner are one object. A 4x4 px square
  of pure red on `#222` falls under JPEG's chroma blur at tolerance 40 (the screencast is JPEG q90): use 90 for specks.
  `Tracker` pairs nearest centroids greedily, so objects that pass within one frame's travel of each other swap ids
  (`tests/test_visual.py` holds the case); velocity is the slope of the last 6 samples against the frames' arrival times.
- A region over `MAX_REGION_PIXELS` in device pixels (a whole 1440x813 viewport at devicePixelRatio 2 is 2880x1626; the tester's
  headed Retina launch refused it) but under it in CSS pixels is looked at with 1 image px per CSS px: `FrameSource.css_res`
  asks the screencast for CSS size (`max_width` of the viewport, not times DPR), shrinks a device-size frame that arrives anyway,
  and takes a capture with `scale=1/dpr`. The reply says so (`resolution: "css"`, a note). A region over the limit even in CSS px
  is still refused. Headless with emulated DPR sends CSS-size frames anyway, so only the unit test covers the shrink.
- A screencast frame whose size is not the first frame's, or whose width and height scale differently (a resize, a scrollbar, a frame
  from before an emulation change; seen once as 1662x1626 for 1440x813) is dropped, counted (`dropped_frames`, with the sizes) and the
  next one is used. Only a first frame of that kind still raises, which makes `open()` fall back to captures.
- `wait_for_pixel` judges the newest frame already received (`has_unseen`) before giving up at the deadline, and `waited_ms` ends at
  the detection (a press after it is in `pressed`). `timeout_ms` counts from the call: opening the source and the first frame
  count in it, and the reply says when `waited_ms` is over it. A still screen sends one frame per screencast, so a fresh call reads
  that one (`answered_from: held_frame`) and never waits for a second.
- `Tracker` reports `crossings()`: frames where two tracks' boxes touched, where a track with no object was last inside another's box
  (they were one object to the mask), and where a new id began beside a track that had. Ids may be swapped after each.
- `condition="gone"` holds at once for a colour that was never on the screen, so the reply says `was_seen` and a note. A still
  screen sends no frame, so the wait wakes itself when a box's count is due (`_watch_pixels`).
- Stream mode (`wait_for_pixel(duration_ms=)`, `pixel_stream.py` `stream_wait` and `StreamRun`, presses in `pixel_press.py`, rules in `visual.LaneState`): one `FrameSource`
  on the tab's hub, every lane judged on every frame, each press a task on the server's clock so a lane's `press_after_ms` or
  hold never blocks another. The per-call way (`regions[i].then_key` in a `repeat_until`) presses once per call and has no memory
  between calls: a note in view for 175 ms was found again by the next call and pressed twice, and any sleep that stopped that
  blocked every lane. Rules that came out of building it: a lane's state before the first frame is false (a lane already lit is an
  edge); a cooldown counts from the frame's arrival; `edge="level"` also acts on a timer for a lane that still holds, because a
  still screen sends no frame and a note that is simply there would otherwise be seen once; the gap before the second frame is
  not counted (a still screen at the start sends none); the longest gap is between frames the loop judged, which is what it saw,
  and `frames.not_judged` counts frames that arrived and were skipped because a newer one was there. A held key goes through
  `held_input.hold_key(repeat=False)`, so the Take over watcher also lets go of it, and the stream lets go of its own keys in a
  `finally` (cancellation, Take over, end); `released_by` says which came first. The run is bounded to 120 s like a burst.
- A press timed from the frame is late by the distance the note still has to fall: a note first seen low in a tall box is
  pressed `press_after_ms` after the frame, wherever it is. `hit_y` with `velocity_px_s` or `velocity="measure"` plans the
  press at `frame + (hit_y - leading edge) / speed` (`visual.plan_press`). The speed is measured on the leading edge (bottom for a
  note moving down), never the centre: a note entering the box grows from its edge, which moves the centre at half the speed.
  Frames where the leading edge is cut by the box's own edge are left out (`visual.note_speed`). A lane keeps the speeds of
  its last five notes (fitted when the note ends, three frames at least) and uses their median at once; a first note waits for a
  second frame (350 ms at most) and, failing that, is pressed at once and says `speed_source: "unmeasured"`. Put `hit_y` inside
  the box: a note whose edge is cut by the box bottom is reported `detected_y_clipped`. Headless, 4 seeds (85 notes) shown at
  heights 130 to 290 of a 220 px box, 400 px/s: a fixed `press_after_ms` 250 hit 46 (mean error 49.3 ms), `hit_y` with the speed
  given 83 (12.7 ms), `hit_y` with `measure` 80 (12.7 ms; the 5 misses were not analysed).
- A press row has `over_plan_ms` (sent minus planned time) and is `late` over 25 ms, with the biggest of three causes named:
  the task started late, the wait woke late, or the input path took long before sending. A wait that woke late is the event loop
  busy; a late press near the longest frame gap is that, not the page.
- The press log of a stream is a private file under the exports folder by default (`write_private`); a stream reply at the
  old 88 KB was cut by the client and `output="failures"` cuts a saved value at 2000 characters, so the log was lost.
  Tests patch `tools.visual.EXPORT_DIR`: a stream test that does not writes into the real `~/.mcp-stealth/exports`.
- The first screencast of a tab sends its first frame 94 to 160 ms after `startScreencast` (headless, measured; later ones, also after
  a navigation, 8 to 20 ms; a clipped capture 30 to 48 ms). That is Chrome's, not the hub's. A source that joins a running hub gets
  its newest frame in 0.1 ms. `screenshot_burst` reports `first_frame_after_ms` from the call's start and `screencast_was_running`.
- Tests on a canvas that restarts (`go()`) wait 150 ms after the restart: the first frame of a screencast can show the
  state before it, and then the page's record has no row for it.
- The tests write into a temporary folder: patch `tools.visual.SCREENSHOT_DIR`, never the real `~/.mcp-stealth`.
- `screenshot_burst(drag=)` (`sweep.py`), measured headless on a canvas panorama 2400 px round, 900x500 window, a
  400 px drag with glide (23 Dec 2026): 453.8 px of turn a drag, found at frame 5 with 68.07 degrees a drag against
  68.06 worked from the page's own offsets; 6 frames took 7.4 s with 34 moves a drag paced by sleeping 16 ms after each
  (now paced against the clock). One drag can move the view by more than half of it, so no strip is shared with the
  frame before at the centre: the shift is also looked for with narrow strips near both edges.
  On synthetic perspective views of a cylinder (field of view 75 to 110 degrees, 25 to 70 degrees a drag) a wide strip
  and a full-picture overlap test refused true turns, narrow strips beside the centre did not: within 0.3 degrees
  where found. At 110 degrees with steps that do not divide 360 the shift was not measured and no turn is claimed.
  Only the first return of the strip may be claimed: without that, a return that could not be placed was followed by a
  claim five turns later, a turn five times too large.
- `Tracker` pairs by distance up to `max_jump` (a third of the region), so a car leaving at the right edge can hand
  its id to one appearing there in another lane (seen on the e2e road page). `Tracker.passes` cuts a track where it
  jumps across its motion or turns back; `tracks`, its velocity and `positions` do not.

## Page.reload answers before the old document is gone (measured, 23 Dec 2026)

- `Page.reload` answered in 3 to 27 ms while the new document committed after 67 to 532 ms. A `document.readyState` read in
  between is held by Chrome until the commit, or answered "complete" by the old document when it gets in first (5 of 20
  on one site, load wait over after 4 to 26 ms). `reload` waits until the main frame's loader id has changed.

## Keys on a page condition: `timed_keys.py`

- The wait runs in the page, so the only delay left is the answer's way to the server and the key's way back. Keys read
  ahead are timed from `Date.now()` in the page, which is this machine's clock, so a slow answer does not shift them.
- They do not go through `_dispatch_input`: its time limit is for one gesture. The person's Take over and an open dialog
  are looked for before each key and every 100 ms instead.
- The loop waits for a frame or 50 ms, whichever comes first: a hidden tab gets no frames.

## Humanized drags and reaction delay

- Chrome takes about 16 ms to dispatch a move over CDP whatever pause follows, so a drag of many moves has intervals of
  16 ms plus the pause. A humanized stroke needs a wide spread of pauses (`human_delays(spread=0.5)`) or its interval
  variation (coefficient of variation) stays near a fast drag's 0.05 to 0.18. Measured: fast 0.05 to 0.18, humanized 0.33 to 0.54.
- `humanize_stroke` never moves a point the caller gave; added points move sideways by at most 12% of `max_step_px`,
  so the step bound the drag detectors need (`tests/fixtures/drag_detectors.html`) holds.
- `wait_and_click(reaction_ms=...)` waits to see the target, moves the pointer onto it along `bezier_plan`'s curve
  (`humanized_travel`), polls once more and presses at the second poll's point (a short correction move when the target
  moved, and the delay used is what was measured, so it can pass the range). The move takes Fitts' law time, Shannon
  form `a + b * log2(D / W + 1)` with MacKenzie's mouse constants a = 230 ms, b = 166 ms/bit, times 0.85 to 1.15, held
  to 0.12 to 1.8 s; W is the smaller side of the target (24 px for a point). Drags travel to their start the same way:
  one jump from the old position to the start was the mark of a script (measured 1 move; now 18 to 37 moves).
- A humanized click holds the button `humanize.hold_seconds()`: log-normal, median 95 ms, 45 to 260 ms hard limits.
  `Tab.mouse_click(x, y, hold_ms=...)` (the patched one, `patches._click_with_button_masks`) does it and always sends the
  release, also when cancelled. The plain press stays 1 ms apart. No pointer jitter while held: not measured against a drag
  threshold, so left out.
- `move_pointer` records the pointer in `BrowserState.last_mouse_xy`, which is where a travel starts from.
- A `scroll(top | bottom)` jump uses `behavior: 'instant'`: on a page with `scroll-behavior: smooth` the animation was still
  moving when the position was read, and "bottom" stopped 2 px short (or hundreds of px with a longer page). The position
  is read at once and again one frame later only when it is not exactly where it was sent (or is claimed to be at the end), and "at the end of the page" is said only for a gap under 1 px
  (`scrollHeight - (scrollTop + clientHeight)`, fractional at a fractional DPR; measured scrollY 1886.4 at DPR 1.25).
- A target with a 0x0 box (a transform-placed game target drawn by children) is pressed at the centre of the union of its visible
  descendants' rects; `getBoundingClientRect` already includes the transform.


## Formatted paste into a rich editor (`paste_text(html=...)`, `rich_paste.py`)

Measured on Chrome 159 headless, macOS, local editors (`tests/fixtures/rich_editors.html`; a real ProseMirror build was
not vendored, the fixture reads `clipboardData` html and keeps a schema the way it does).

- A synthetic `ClipboardEvent('paste')` is untrusted and an editor may ignore it. `Input.dispatchKeyEvent` with
  `commands=["paste"]` gives a trusted paste, but with an empty clipboard its `clipboardData` holds no types.
- The clipboard is filled without `navigator.clipboard.write`, which needs focus emulation (headless gave "Document is not
  focused") and a user gesture: a one-shot capturing `copy` listener on the window sets `text/html` and `text/plain` on the
  event, and `dispatchKeyEvent` with `commands=["copy"]` runs it. No permission grant, no focus emulation. The page's
  own copy handlers never run (`stopImmediatePropagation`). Then `commands=["paste"]` gives a trusted paste event whose
  types are `text/plain, text/html` (Chrome wraps the html in `<html><head></head><body>`).
- Headless Chrome kept that clipboard in the process: `pbpaste` was unchanged before and after. A headed browser
  writes the person's system clipboard, so `paste_text` refuses the clipboard way there (and on an attached browser,
  whose `current_headless` is false). Other platforms were not measured.
- `Input.dispatchDragEvent` (dragEnter, dragOver, drop) with `DragData` holding `text/html` and `text/plain` gives a
  trusted `drop` with `insertFromDrop` and keeps the html, with no clipboard and no setInterceptDrags. It inserts at the
  point and cannot replace the content, so it is the headed way.
- `Input.insertText` is trusted (`insertText` beforeinput) but plain text only.
- The result is read back from the editor: asked tags (counted from the html, minus p, div, span, br) against the tags the
  editor gained. A lost tag is an error: the text landed, the formatting did not.

## Typing on a clock: `typing_rhythm.py`, `key_schedule.py`, `typing_support.py`

Measured on Chrome 158 headless, a loopback page recording each key event's `timeStamp` (`tests/test_typing_rhythm_e2e.py`).

- The old humanize loop awaited keyDown, keyUp and a sleep per key. Its delay was `max(0.02, gauss(mean, 0.08))`, whose mean is
  about 0.05 s whatever `mean_delay` says (17 keys a second where 0.02 asked for 50) and 10% of the delays sat at the 20 ms floor.
  `key_schedule.run` sends each `Input.dispatchKeyEvent` at its planned time on `time.monotonic` and collects the replies afterwards.
  CDP answers in order and Chrome handles input in order: the page saw every key in the planned order, trusted. Page intervals
  against the plan: mean error 0.55 ms, p95 1.1 ms, max 1.3 ms (60 keys at 150 wpm); `mean_delay=0.02` gave 50.0 keys a second.
  nodriver 0.48 starts the websocket write as a task per `send`, 0.50 writes under a lock after taking its id: both keep the
  order of calls made one after another without awaiting, which is what the scheduler relies on.
- `humanize=True` without a profile uses the same plan with wpm = 12 / mean_delay; the fast path (no humanize) is still key by key,
  keyup 1 ms after keydown. Humanized dwell: median 67 ms at 140 wpm (40 to 98), rollover on 42% of keys; at 240 wpm 68%.
- Intervals are log-normal (Dhakal et al. 2018 fit an ex-Gaussian), never a Gaussian with a floor. Measured at the default
  `mean_delay=0.12`: 0.8% of gaps within 5 ms of the minimum (0.41.0: about 10%), mean gap after a space 1.6 times the other
  keys, after , and . 2.8 times. Digraph model: alternate hands quicker, same finger slower, common pairs quicker (Salthouse 1986,
  Gentner 1983). Monkeytype's `kogasa(cov) = 100 * (1 - tanh(cov + cov^3/3 + cov^5/5))` (packages/util/src/numbers.ts) is what
  `typing_rhythm.rhythm_stats` computes: at a 140 target the page read 140.0 wpm, a per-second peak of 180 (1.29 times), consistency
  81% and key consistency 43%.
- `bound_speed` keeps every 1 s window to 1.5 times the target. At 140 wpm the plan alone rarely reaches it, at 60 wpm it does
  (peaks of 96 wpm without the bound, 84 with): the unit test uses 60 wpm for that reason.
- `stop_when` is asked by `StopWatcher` every 100 ms in its own task and the schedule only reads a flag, so a slow check never
  delays a key. It stops at a clean step (no typo waiting to be deleted), after the keyUp of every key already down. Measured: 0 keys
  after the page's condition held, the last key 30 ms before it (a 100 ms check plus the interval to the next key).
- nodriver's `Tab.evaluate` returns the exception details instead of raising for a script error: `evaluate_bool` uses
  `Runtime.evaluate` and reads the exception itself, or `stop_when="js:("` would read as false and type everything.
- Shift (humanized typing only; the fast path sends none): a capital or a shifted symbol gets a real `Shift` rawKeyDown 35 to 70 ms
  before the key (modifiers 8, `location` 1 for ShiftLeft, 2 for ShiftRight, the hand opposite the key) and a keyUp 20 to 60 ms after
  it; keys typed within 150 ms of the last shifted key share one hold. A shifted symbol carries its base key's code (`!` is Digit1)
  and modifiers 8. Shift steps are `kind="shift"` in `key_schedule`: they never count as typed characters or as a clean boundary, and
  a stop lets go of a Shift still down. The page recorder saw ShiftLeft or ShiftRight keydown before each capital's keydown and the
  keyup after it, all trusted, and the text exact.
- What the fast path costs: the after-typing report is one field read, folded beside the focus check before typing, and says "page settle
  not measured (fast typing)". A frame wait plus two page fingerprints cost +19 ms (14 to 33 ms for `type_text("hello")`), which broke
  the no-slower rule. Now, alternating rounds of 5 on the same page: 0.41.0 medians 12, 13, 54, 10 ms, this tree 57, 13, 14, 13 ms (a
  call is 10 to 14 ms or a 55 ms step, in both). The full settle window (up to four readings 60 ms apart) is only for humanize, a profile
  and stop_when.
- `start_delay_ms` and `char_lag_ms` (24 Dec 2026, headless Chrome 158, after v0.51.0). `start_delay_ms` sleeps on the server
  with every guard already armed, so a focus moved during the wait or a `stop_when` already met reports without a key going out;
  the page sees the gap through its own event timestamps. `char_lag_ms` splits each printable key into a `rawKeyDown` without
  text, a `char` event with the text after the lag (which fires `beforeinput` and `input`), and a `keyUp`. Default: keyDown with
  text in one CDP call, which fires `input` about 0.5 ms after `keydown`; with `char_lag_ms=5` the gap reads 5-8 ms on the page.
  `Enter`, `Tab`, `Backspace`, Shift and lone `char` events are not split (`_splittable`): they either fire no `input` event or
  cannot carry a real `rawKeyDown`. The plain path adds about 0.3 ms per call; the humanized path adds about 1 ms (measured, 120
  keys, median). A list is seeded from the typing_profile seed; a fixed int is returned as is.
- `wpm` holds inside one call only (24 Dec 2026, 180 characters, headless): targets 205, 265, 278 read 205.0, 265.0, 278.0 in one
  call and 192.7, 243.3, 254.1 in six, 0.14 s for each further call. A report of a "miscalibrated" speed was this; do not correct the
  tempo for it. Counting the keys (`typing_focus`) costs about 1 ms on the fast path (11.7 to 12.6 ms for `type_text("hello")`).
- Core tool list: the docstring keeps to how to call it; the detail is here. Core grew 535 bytes for type_text (60,682 to 61,217).
- Accented text. A non-ASCII character used to go out as a lone `Input.dispatchKeyEvent` of type `char`: the page got `keypress` and
  `beforeinput`/`input` (one `insertText` each, in order, nothing lost or doubled) but no `keydown` and no `keyup`. A typing test that
  counts keydowns saw none of the accented characters (a 245-character Spanish, French and German text gave 245 inputs and keydowns
  for the spaces only). Printable BMP characters now go out as `keyDown` with `key` and `text` set to the character, then `keyUp`
  (`_typed_as_key`, no code, virtual key 0): the page sees keydown (key "é"), keypress, beforeinput, input, keyup. Measured on
  é è ê à â î ô ù ç ñ í ü œ ß ¿ ¡ É Ñ plus a Spanish, French and German sentence, 245 characters: 245 keydowns, 245 keypresses,
  245 inputs of `insertText` with exactly that character, field equal to the text, fast path, humanized, and humanized at 50 keys a
  second alike. It is not a dead-key sequence (no `Dead` keydown, no composition events), which a layout with dead keys would
  send for é. Characters outside the BMP (emoji) and control characters still go as a lone `char` event.
- `type_text(selector=, ref=)` resolves like `fill` (`resolve_ref`, else `query_selector`) and focuses with `this.focus()`; focus that
  an earlier `evaluate` call set is not relied on. Not found is an error before any key.
- A page that rewrites the field while typing (10fastfingers clears its textarea on each space) is not a failure: every key was
  delivered and acknowledged, so `type_text` is ok and says `differs: the page changed the field while typing (it holds the last N
  characters typed / it is empty)`. Failed or unanswered keys remain errors (`KeyDeliveryError`).
- Tempo (word-level speed, `typing_rhythm._word_tempo`, `_thinking_pause`; profiles "natural" and "careful" and an object unless
  `tempo` is given; "fast" is 0.3; plain `humanize=True` is 0). A constant rhythm reads flatter than people type: Monkeytype's per-second
  consistency (`kogasa`, packages/util/src/numbers.ts; the linear 100 x (1 - sd/mean) gave the same whole number) was 78 to 86% at 70 to
  180 wpm. Thinking pauses at 11% of word boundaries (3% of 2.4 to 6.4 mean intervals, 8% of 0.96 to 2.16, which is 0.24 to 0.64 s and
  0.1 to 0.22 s at 120 wpm) and per-word speed factors (25% at 0.6 to 0.8, 50% at 1, 25% at 1.4 to 2) give, 40 seeds, per-second / key
  consistency: 70 wpm 70/37, 120 wpm 73/35, 140 wpm 74/35, 180 wpm 77/35, net wpm within 3%, worst 1 s peak 1.37 to 1.5 times the target.
  The first tempo version used fixed seconds (8% of 0.3 to 0.8 s, 10% of 0.12 to 0.27 s): per-second 70, key 9 on average, and key
  consistency fell with speed (43, 29, 24, 15% at 70, 120, 140, 180 wpm) because a fixed pause is several intervals long at 180 wpm. The pauses
  now scale with the interval. They keep their length against the renormalising of the other intervals, so wpm stays the net speed.

## A page that cannot answer (measured, 22 Dec 2026)

- Up to nodriver 0.48 `Connection.send` first enables every domain that has handlers and waits for each answer, inside
  `try/except: .../finally: continue`, which swallows a cancellation. On a crashed tab or one in `while (true) {}`
  `asyncio.wait_for` around any command therefore never returned: click and navigate gave nothing after 250 s.
  `patches._patch_enabling_a_domain_never_blocks` sends the enable ahead and reads its answer later. 0.50 has no such step.
- `Page.navigate` and `Page.reload` need no page and answer in 0.05 s on a crashed tab; a reload of a page stuck in its
  own script does not, until `Runtime.terminateExecution` ends that script (`page_watch.refusal`, before the openers).
- `Target.targetCrashed` arrives on the browser's connection. `page_watch.Watch` looks while a tool runs: a crash stops
  it at once, and a page silent for 15 s stops it (not `evaluate` and the others in `_OWN_PACE`).
- A page is just as silent while its tab waits for a server (Chrome holds `Runtime.evaluate` and `Page.getFrameTree` until
  the next page arrives), so silence alone is no proof: the watch stopped `navigate`, `click` and `wait_for` after 18 s on
  a server that answered after 24 s. `page_watch._follow` counts the tab as waiting from `Page.frameStartedNavigating` to
  `Page.frameNavigated` or `frameStoppedLoading`; a page stuck in its own script has already sent `frameNavigated`.
- `history.back()` needs a page that answers and does nothing at the end of the history. `go_back` and `go_forward` use
  `Page.navigateToHistoryEntry` and wait until Chrome shows that entry.
- A download and a 204 both end a navigation as `net::ERR_ABORTED`; `_explain_no_page` tells them from a failure.

## Refused requests, and what a dedicated worker fetched (`refused.py`, Chrome 159, measured 23 Dec 2026)

- A page session reports nothing of a dedicated worker's fetches: no Network event, no `Log.entryAdded`. Attached to
  the worker afterwards, `Network`, `Log` and `Console` replay nothing either. The worker's own
  `performance.getEntriesByType('resource')` lists them with `responseStatus`, so it is read with `Runtime.evaluate`
  (no `Runtime.enable`, no pause, nothing at worker start). It has no response headers, so no `cf-mitigated`. Page
  code that replaced `getEntriesByType` in its worker would see the read: a worker has no isolated world.
- A dedicated worker attached with `Target.attachToTarget` from the browser connection never answered an evaluate.
  Attach a session to the page and `Target.setAutoAttach` on it (no `waitForDebuggerOnStart`): those sessions answer
  in 1 ms. Blob: workers are there too. A worker started by another worker is not: it is
  listed only by auto-attach on its parent worker's session, so that is set on each worker read.
- A page kept in the back/forward cache keeps its workers: `Target.getTargets` and auto-attach list them under the
  same frame id as the current page's, and they answer. Only `performance.timeOrigin` older than the page's tells
  them apart. A document restored from that cache (`Page.frameNavigated` type `BackForwardCacheRestore`) is older
  than the workers of pages left since, so no worker is read there.
- On real sites a worker left with an earlier page did not answer at all (15 sites in one tab: every later page
  waited 1 s and said a worker "could not be read", one with no worker too). A dedicated worker's target id is the
  `requestId` of its script request on the page session (no "." in it, blob: too; the event carries no `loaderId`), so
  each new main document marks the ids before it as old: those are not asked, and only one asked for by the current
  document is reported as unread. A nested worker's script is not requested by the page session: busy, it is not said.
- nodriver (0.48 and 0.50) parses every event it receives, handler or not; a synchronous handler adds 0.4 us a
  response, against 3 us of parsing.
- `Page.captureScreenshot` with `captureBeyondViewport` lays the page out in another size for the capture: the page gets `resize`
  with an innerWidth of 1, then the old size again. A page that reads its own size in that handler and whose height follows the
  viewport is clamped (scrollY 2300 became 2001; neal.fun L46 1900 to 810), so the coordinates of the reply were wrong when it
  arrived. A `clip` without that flag is page space too, gives the same pixels at every scale, and sends the page no event
  (measured on Chrome 159 headless). `image_output.capture` is the one way to take a clipped or full-page picture: it asks for the flag
  only when the clip reaches outside the viewport, and puts the position back or says that it could not.
- Chrome 159 answers an unencrypted http:// site with a warning page (HTTPS-First balanced mode; `HttpsFirstBalancedMode` or
  `HttpsFirstBalancedModeAutoEnable` off lifts it, `HttpsUpgrades` off does not). localhost and 127.0.0.1 open. CDP reports
  net::ERR_BLOCKED_BY_CLIENT, or no failure when an https page sent itself to http:// (neverssl.com: "Navigated: chrome-error://",
  status 200). Headless the warning is an empty document, and `certificateErrorPageController.proceed()` does nothing there. That
  object exists on every error page, so it marks nothing: `error_page.look` tells a dead address by `#main-frame-error` and
  a bad certificate by `loadTimeDataRaw.errorCode`. The address is in Page.getNavigationHistory. Not checked headed or in Brave.
- A caller's `--disable-features` replaced nodriver's list (`IsolateOrigins,site-per-process`), since Chrome honours the last
  one only; `_keep_disabled_features` joins them.
- After a login with a password from a known leak Chrome opens a "Change your password" window, headless too. While it is
  up no click or key reaches the page and the page shows nothing. saucedemo.com, fresh profiles, a press 7 s after the login:
  0 of 4 arrived, and 4 of 4 with `profile.password_manager_leak_detection` false. Written only into throwaway profiles
  (`chrome_prompts.THROWAWAY_PREFERENCES`): in a kept profile the warning is for the person. Checked headless, not in Brave.
- jQuery UI ignores the first mouse move after a menu opened, so that a list opening under a resting pointer selects
  nothing, and then takes its first item. A plain click arrives with two moves one pixel apart (`server._arrive`).
- A page may make its file input in script at the click. `Page.setInterceptFileChooserDialog(true)`, a real click,
  `Page.fileChooserOpened` and `DOM.setFileInputFiles` on its backendNodeId give it the file with no picker window. Always switch
  the interception off again, or the person's own click opens no picker. `showOpenFilePicker` gives no node to fill.
