---
name: stealth-chrome
description: Use the mcp-stealth-chrome MCP server (tools named mcp__stealth-chrome__* or mcp__<your server name>__*) when a task needs a browser that gets past bot checks - Cloudflare or other anti-bot pages, CAPTCHAs (reCAPTCHA, Turnstile, hCaptcha), sites that block automation, checkouts with 3-D Secure frames, or the agent's own logged-in browser profile - or when the user says stealth, stealth-chrome or /stealth-chrome. Read it before the first stealth-chrome tool call. For ordinary browsing another browser skill may fit better.
---

# stealth-chrome

A real Chrome (or Brave) driven over CDP, with a browserless HTTP client that has a real Chrome TLS fingerprint. Every tool result says what actually happened. Read the result before the next step: it is how you avoid acting on a page that did not change.

> A tool named in this skill may be hidden from the client's advertised list by the person's `tools` setting. If a needed tool is unavailable, tell the person to add its group with `mcp-stealth-chrome settings set tools core,<group>` and reconnect the MCP client.
> Tool descriptions are short. When one ends in `More: tool_help("name")` and you need limits, reply formats or a surprising result explained, call `tool_help`.

## Start

1. `server_status()` once per session: the version, `settings` (each with its source), `agent_overlay`, and whether a browser runs.
2. `browser_launch(...)`:
   - Default (`persistent` unset) opens the agent's own profile, where its logins live. Add `profile_conflict="fail"` whenever those logins matter: another Chrome holding the profile then refuses the launch instead of opening an empty fallback.
   - `persistent=False` for a clean, throwaway profile (tests, demos, one-off reads). `privacy=True` keeps nothing at all.
   - Keep `headless=False` on protected sites (they detect headless). The window opens behind the app in use and does not take the keyboard.
   - `browser="brave"` for Brave with its Shields. `keep_alive=True` leaves it running when the session ends.
   - Ads: `browser_launch(block_ads=True)` on a running browser turns the blocker on without a restart, `block_ads=False` turns it off. Open tabs keep what they loaded until reloaded.
   - Several accounts: one instance per account. `identity_pin(instance_id="shop1", proxy=..., geo_match=True)` once, then
     `spawn_browser(instance_id="shop1")`: its timezone, language and location match the proxy, and WebRTC stays on it.
     `geo_match` sends one request to ipinfo.io through that proxy. Canvas, WebGL and fonts stay this machine's.
   - A page that asks for the camera, microphone, location or notifications: `set_permission(name, "denied")` answers it, since the prompt cannot be clicked. Grant only when the person asked. For a camera test, launch with `extra_args=["--use-fake-device-for-media-stream", "--use-file-for-fake-video-capture=<absolute path>.y4m"]`, then `set_permission(name="camera", state="granted", origin=...)`; never `--use-fake-ui-for-media-stream`, which grants every page. The track label is the file's path. To show another picture, replace the file and reload the page: a page whose stream was swapped from JavaScript stopped reacting until reloaded.
   - A result that starts with `WARNING: EMPTY FALLBACK PROFILE` means your logins are not there. Stop and tell the user; never log in on the fallback.
3. `browser_close()` when done (`close_all_instances()` for every instance).

## Read before you act

- Text first: `get_text()`, `get_text(selector=...)`, `describe_page(wait_stable=True)`. Use `ready_text` or `ready_selector` when a late SPA marker identifies readiness; without one, `stability="quiet"` means only that the DOM was quiet, not that the page finished. Use `screenshot()` only when layout or an image matters.
- `browser_snapshot(...)` lists interactive elements with refs (`e0`, `e1`, ...). Every snapshot replaces all refs. Narrow it with `name_contains`, `role`, `container_selector`, `max_elements`.
- A `role=clickable?` row is an element with a pointer cursor and no role (a checkbox drawn as a `div`, the tiles of an image grid). Its ref clicks like any other; `role="clickable"` lists only those. Ad and tracker frames are one line and are not walked.
- Snapshots reach into iframes (cross-origin too, marked `frame=fN`) and closed shadow roots. Hosted card fields and 3-D Secure challenges are filled by ref.
- `frame_evaluate(frame_url_pattern, expression)` runs JS in a cross-origin frame. `list_frames()` lists them. `wait_for(frame_url=...)` waits for a frame such as a 3-D Secure challenge. After a Pay click, `click_and_wait(expect="frame")` waits for the challenge frame to open and reports its URL; the frame's `src` is often empty, so `describe_page` lists visible iframes by their current document.
- "Nothing matched ... not rendered yet" means a single-page app has not drawn yet: `wait_for(text=...)` or `wait_for(selector=...)`, then snapshot again.
- When the DOM lags behind a React or Vue app (a word list between renders, a table drawn from a store), `app_state(selector=...)` reads the app's own state: without `path` an overview with paths, then `path="react:0.hooks[3]"` for one value in full. `found: false` is not proof there is no state.
- Chrome's own account chooser is handled with `fedcm_dialog`; select an account only on the user's explicit request.

## Act

- Prefer `click(ref=...)`; `click_text(text)` when there is no ref. `mouse_click_xy(x, y)` for canvas and positions inside widgets (viewport CSS pixels).
- `fill(ref=..., value=...)` types real keys and reads the field back. "the page formatted it as ..." is fine (a card mask added spaces).
- A field that searches a list (a country picker): typing does not choose. Click the field to open the list, take a `browser_snapshot`, then `click(ref=...)` the entry (`role=option?` when the list has no ARIA roles). Some pages keep their old "Please select ..." error until focus leaves the field: click the next field before reading errors again, and do not type into the picked field again.
- `select_option`, `check`, `type_text`, `press_key`, `scroll` (real wheel events), `fill_form`.
- `fill` empties a rich editor (ProseMirror, TipTap, a contenteditable) before typing, and sets color, date, time and range inputs without opening the native picker; those events are untrusted and the result says so. Chrome's own colour picker popup shows in screenshots but cannot be clicked (a click closes it): use `fill`.
- `paste_text(html=...)` pastes formatted text into a rich editor (a trusted paste headless, a drop headed); the result names the tags the editor kept. `replace=True` empties the editor first; a page that listens only for paste does not see a drop.
- A target that shows for less than a second (a game, a short-lived button): `wait_and_click(selector=...)` polls in the page and presses in the same trip. `wait_for` and then `click` arrive too late. A target with no size of its own (a 0x0 element placed by a transform) is pressed at the centre of its visible children.
- Canvas games and drawing: `mouse_down`, `mouse_move`, `mouse_up` and `mouse_drag_path(points)` hold a mouse button; `key_down`, `key_up` and `press_key(key, hold_ms=...)` hold a key. Results list what is still held, and closing the tab or Take over lets go of everything. For real-time control put `key_down`, `wait_for_function(poll_ms=20)` (or `wait_for_pixel`, below) and `key_up` in one `workflow_run`, so no round trip sits between reading the page and the key; `key_down(if_not_held=True)` suits loops. `mouse_drag_path` fills in moves between your points (at most `max_step_px`, 5 px) so a game that counts pointer moves sees a drag, and reports whether the page or the canvas reacted (`verify=False` skips that check, about half a second).
- `type_text(selector=...)` or `ref=` focuses the field itself. `typing_profile="natural"` (or `"careful"`, `"fast"`, `{"wpm": 90, "typo_rate": 0.02}`) types at a human rhythm on a server clock: tempo varies by word, typos are fixed with Backspace and counted, and wpm is the net speed. For a timed typing test pass `stop_when="text:..."` or `"js:..."` rather than cutting the text. The result says what the field reads (a page that clears the field on space is named, not failed); a key that failed or got no reply is an error.
- `type_text` on a focused element that is not a text field (a game surface, a `div` with tabindex) sends key events only; nothing can be read back.
- `evaluate` and `frame_evaluate` take top-level `await`. An `evaluate` that runs for minutes may be moved to the background by your client after about 120 s: start long work in the page and poll it. A second top-level `const` or `let` of the same name fails, because the page keeps it: wrap the code in a block or an async arrow function.
- In a `data:` URL write `#` as `%23`: a raw `#` ends the document there (the result warns).
- `click(..., trace_events=True)` and `mouse_click_xy(..., trace_events=True)` list the events the page received (type, button, isTrusted) when a click seems to do nothing.
- Fast is not human: by default a press lands milliseconds after its target appears and typing runs at hundreds of words a minute. That is fine for games and pages that do not score input. On bot-protected sites add `humanize=True` (clicks, `type_text`, `fill`, `scroll`, `drag_and_drop`, `mouse_drag_path`) and `wait_and_click(reaction_ms=[180, 320])`; they cost tenths of a second to seconds. Humanized, a button is held 60 to 190 ms and the pointer travels along a curve, longer for a farther target.

## See the screen (canvas, animation, video)

Read what the screen shows instead of the page's JavaScript state. These run on the server, with no round trip to you per frame, and return positions in viewport CSS pixels that `mouse_click_xy` takes.

- When `scroll` moves nothing it says why (overflow hidden, wheel listeners, the scrollable element and an `evaluate` scrollBy that moves it). `mouse_click_xy` says when the page scrolled since it was last measured: look again before clicking. `screenshot(region="changed", within=[x, y, w, h], ignore_iframes=True)` keeps animated ads out; changes under 40 CSS px squared are listed, not lost.
- `wait_for_pixel(region, condition)` waits until a region changes, shows a colour (it returns the centroid x, y and a bounding box), loses one (`condition="gone"` with `color`, away for `stable_ms`: a clear road), or holds still. Frames arrive about every 16 ms. In `workflow_run`, `save_as` its result and use `${p.x}`.
- `wait_for_pixel(components=True)` lists each connected object (bbox, centroid, area, largest first) instead of one bbox that joins them; `regions=[...]` watches several boxes in one wait and says which met. No region means the whole viewport; on a Retina screen that is searched at 1 image px per CSS px, and the result says so. In a workflow, `on_timeout="result"` turns a miss into `met: false` that `if` and `repeat_until` can test (`${g.met}`).
- A timed press: `wait_for_pixel(..., then_key="ArrowLeft")` or `then_click=True` sends a real key or click on detection, with no round trip; `press_after_ms` counts from the frame's arrival. The picture is about `frame_age_ms` plus 25 to 70 ms old: lead by that. Measure the speed first with `screenshot_burst(track=True, color=..., interval_ms=40)` (`vx`, `vy` in CSS px per second). Ids can swap where objects touch: read `crossings` and do not trust an id across one. A rhythm or lane game is one call: `wait_for_pixel(regions=[{x, y, width, height, then_key, hold_ms?, press_after_ms?}, ...], condition="color", color=..., duration_ms=<game length, up to 120000>, note_dwell_ms=<how long a note stays in its box>)` presses each lane on its rising edge on the server (`cooldown_ms`, 80, stops a double press; `hold_ms` holds a long note). Do not loop single waits with then_key: a note seen over several frames is pressed each call (measured 0 hits), and a sleep blocks every lane. Make each box tall enough to hold a note for twice the longest frame gap and time the press with `press_after_ms`; read `frames.longest_gaps` and `gap_note`. Where notes are seen at varying heights of a tall box, give the box `hit_y` (the line) and `velocity_px_s`, or `velocity="measure"`, instead of one fixed `press_after_ms`. The reply is a summary (`late_total`, `slowest_presses`, a late press names its cause); the full log is in `press_log_file`, or `log="inline"`. The result is not a score: check the page's own. Several `wait_for_pixel` calls on one tab share one screencast; a note "navigating the tab resets it" means navigate or reload, then look again. On a still screen a timeout's large `frame_age_ms` is still current. `screenshot_burst` takes at most 60 frames with `combine="none"`, 100 as a sheet, otherwise 300 frames and 120 s. `vision_ocr(frames=3)` reads spinning symbols (reels, 3D letters) poorly; read a burst sheet instead. `read_timeout_s` bounds each read, and "provider timed out on N of M reads" means those frames were not voted. A burst's `first_frame_after_ms` is 90 to 160 ms on a tab's first screencast: use `source="capture"` when the first frame matters. A video or audio that stalls on a Cloudflare site is named by `describe_page` (`media_note`) or the `MEDIA:` line of `navigate`: open its URL once with `tab_new`, then reload. `workflow_run` checks every step's tool and argument names before step 1 and literal values against each tool's schema, and refuses the whole run naming them all. `fields=["met", "regions.pressed"]` on a step keeps only those paths in `save_as` and the report; a run's vars over 300,000 characters are exported or cut with a named marker. `screenshot_burst(max_dimension=N)` caps the frame size.
- Driving in a canvas game (parking a car, flying a ship): `steer(object={x, y, length, width, angle}, segments=[{"keys": ["ArrowUp", "ArrowLeft"], "until": {"angle": 300}}])` holds the keys until the screen shows the object turned or moved that far, and returns where it is. Do not time presses by hand. Plan a few segments, read the pose, correct in the next call. `jumped` means the game put it back, as after a crash.
- `find_by_image(template_path, region=..., timeout_ms=...)` waits until an image appears; `click_at_image` clicks it.
- `screenshot_burst(region, count, interval_ms, combine=...)` takes many frames in one call: `lighten` or `darken` stacks them (a flashlight sweep, with `points` to move the pointer), `sheet` lays them out to compare (blinking tiles, rotating text).
- `screenshot(region=..., scale=2)` enlarges a crop; `screenshot_element` takes `scale` too.
- After an action, `screenshot(region="changed")` returns only what changed since the tab's last picture, or says "no change" with no picture. The first call records a baseline; `region="mark"` records one without a picture, `region="content"` trims plain margins.
- Text that wobbles or turns (WebGL): `vision_ocr(frames=5, region=...)` reads several frames (one provider call each) and votes per character. Check `confidence` and `disagreed_frames`; treat a weak result as unread.
- A screenshot step with `output_mode="inline_image"` in `workflow_run` or `batch_actions` returns its picture (the first 4, about 2 MB); the rest are files named in the result.

## Record a tutorial

- `record_start()` before the first step, `record_stop()` at the end: the MP4 path is in the result. It records the tab active at the start, draws a ring at each click and a caption per step (never a password or a secret-named field), and the video shows whatever the page shows. A pause longer than `max_idle` (2 s by default, 0 keeps real time) is cut from the video; `duration_s` is the video and `session_s` the real time. Read the result's `notes` and `longest_gap_s`; with no frame it is an error and no file exists. `browser_close()` also saves a running recording and names the file.

## Research across many pages

Read a whole page per call, not one element per call. On a marketplace price check, agents that clicked and read one step at a time needed 34 to 82 calls where a scripted browser needed 11 to 19, and read a fraction of the listings.

- `extract_structured(container_selector, fields)` reads every card on a search or list page in one call: title, price, link (absolute) per card. Look at one card with `browser_snapshot` or `get_text` first to pick the selectors.
- `scrape_page(return_mode="markdown")` reads the open page's main content; `get_links()` lists its links.
- `smart_fetch(url)` reads a URL over HTTP with a Chrome fingerprint, without moving the tab, and uses the browser only when the site blocks it. `scrape_markdown(url)` is the HTTP-only form; `scrape_markdown(url, use_browser=True)` renders a JavaScript-heavy page in the tab.
- `workflow_run(steps)` runs many tool steps in one call, with `foreach` loops and earlier results (`save_as`, `${name}`): navigate to each search URL and `extract_structured` it, in one call. `batch_actions(actions)` runs a flat list.
- In a `foreach`, use `save_as: "pages[]"` to collect every parsed page result, then read `${pages[0].field}`. Vars above 200,000 characters are reported as large; successful collections above 1,000,000 characters are saved to a private export file, while failed runs retain vars whole for resume.
- `{"repeat_until": <condition>, "steps": [...]}` repeats until the condition holds (100 rounds and 60 s by default, `max_iterations` up to 1000 and `max_seconds` up to 600 for a long loop: one loop, not several stacked); a loop ended by a bound is a failed step. `contains` in a condition tests the elements of an array, a substring, or the keys of an object. `min_gap_ms` spaces the steps for a page that ignores input while it animates. A run stops after 2000 tool steps with `stopped_by: "step_limit"` and `resume_with`; held keys stay held after any stop. A saved "0" becomes the number 0, "007" stays text; `equals` takes a number and its text as one. And `output="failures"` still returns `saved` and `last_result`.
- Pace the pages in a workflow with a random pause step, `{"tool": "sleep", "args": {"min": 6, "max": 12}}`, and keep to one tab. It returns a summary by default; `output="full"` lists the steps up to 200 and counts the rest in `completed_omitted`.
- Sort a search by price where the site allows it, read the cards in one call, and open only the few listings you need to verify (variant, seller, stock).
- `web_search(query)` searches without a browser first; when that comes back empty it retries through the browser only if one is running. An empty result's `browser_escalation` says whether that happened. With no browser running, `browser_launch` first. `engine="brave"` needs a running browser.
- In `workflow_run`, a `repeat_until` condition reads saved values, such as `{"value": "${n}", "gte": 3}`, and `max_seconds` bounds it (up to 600). Unknown step keys are refused. `continue_on_error` on a step or block ignores every failure inside it. `${rows[${i}].x}` works one level deep. A `press_key` or `wait_and_click` inside a `repeat_until` is not verified unless you pass `verify=true` (that check costs about 100 ms to 1 s a press). Elsewhere, such as in a `foreach`, pass `verify=false` for real-time pages; a run with many checked presses says so in `timing_hint`. `wait_for_function` polls every 500 ms unless `poll_ms` is lower (20 to 50 for real time); `then_key` presses a key the moment it holds, and `press_value=true` presses a list of keys read ahead, `[{key, in_ms}]`, each at its time. A relaunch or new instance starts the page fresh: take refs, element handles and saved page values again.
- Give `workflow_run` a `run_id` when the call may run long: `workflow_status(run_id)` shows the step it is on, and `stop=True` stops it before its next step. A cancelled call releases nothing held: `key_up` or `mouse_up` after.

## Login walls and warm profiles

- Before a strict site's login, run `fingerprint_audit()` and read `next` and `not_checked`. The report does not predict access.

- A site can lock its search behind a login while its product or article pages stay open. Find those pages with `web_search(...)` and read them directly. Do not log in to get around a wall unless the user asked you to.
- The default profile keeps its cookies between sessions, and a site that walled a fresh profile may open for it later (seen with a marketplace search). `persistent=False` starts cold every time.

## What results mean

| Result says | Do this |
|---|---|
| `click_and_wait(expect="auto")` | The click landed, but no positive signal was observed. The result names the watched signals and timeout; do not retry blindly. For client-only updates use `expect="dom_change"`. `"not verified"` means the only requests went to URLs the page also polls, or the page had loaded less than 2 s before: read the page before acting again.
| `clicked but NO page change detected within 450ms` | The click landed, but no page change was observed in the verification window. Read the page before clicking again; `an animation started on <button>` names a shake or a flash, which some pages use to refuse a click; a later reaction is still possible. |
| `NOT clicked ... obscured by <x>` | Something covers the target. Close the cookie banner or modal named, then retry. |
| `NOT clicked ... pointer-events:none` | You hit a label inside a button. Click the button itself (its ref, or its position). |
| `EDGE CLICK: ...` | The press landed within 2 px of the target's edge. Check it hit what you meant, or click its ref. |
| `no DOM change, but canvas pixels changed` | A canvas or WebGL view reacted (a panorama turned, a stroke was drawn). The action worked. |
| `the canvas was already changing before the action` | The canvas animates by itself, so its change proves nothing. Read the page's state another way. |
| `Enter reached <input ...>; no submit event and no navigation` | The page does not submit on Enter. Click its submit button. |
| `Enter ... submit not observed ...; the page reacted to the key` | The page handled Enter in its own key handler. Not a failure: read the page. |
| `[viewport changed: ...]` | The window or viewport changed size. Coordinates measured before are stale: measure them again. |
| `still held: ...` | A key or mouse button you pressed with `key_down` or `mouse_down` is still down. Release it with `key_up` or `mouse_up` when done. |
| `passed over N other match(es): ...` | `click_text` skipped matches a person could not press (hidden, covered, disabled). Check it pressed the one you meant. |
| `the first text match was unreachable (...), so a reachable element with the same text was clicked` | Another element than the first match was clicked. Check it was the one you meant. |
| `the person took over this browser` | The person pressed Take over. Stop, say so in chat, and `wait_for_human()` or ask them. Do not carry on in another browser or over HTTP. |
| `[agent_overlay: the person holds this browser ...]` | A tool that works without the browser ran while they hold it. Go on only with what they asked for. |
| `[agent_overlay: the person pressed Done on the request for help ...]` | They finished what you asked. Read the page and go on; ask in chat if unsure. |
| `[agent_overlay: while the agent was idle the person clicked ...]` | They used the page while you were away. Read it again before acting. |
| `[agent_overlay: the person typed in the browser ...]` | Their keys reached the page too. Re-read the field before going on. |
| `auto-verify: ... challenge gone` | A Cloudflare widget was handled during the load. |
| `antibot_paused: ...` (or `status: antibot_paused` in a workflow) | The site answered with a verification page, and the run stopped there. Open no more pages of that site. Tell the user, `wait_for_human()` while the bar shows the request (a headless browser cannot show one: say so), then run `resume_with` or navigate again. `trigger:` says what fired, `get_url` gives the whole URL. Solve it only where the user is entitled to (see Bot checks). |
| `antibot_warning: ...` | The same, with the `antibot_tripwire` setting on warn, or after a click: nothing was stopped. Do not go on opening pages of that site. |

Click and key outcomes that say a native dialog was auto-handled include its type, short message, and action. A dismissed alert is not a dead click. `describe_page(wait_stable=True)` reports `stability="quiet"`; pass `ready_text` or `ready_selector` to check a late SPA readiness marker.

## Working with the person

With the overlay on (macOS, visible browser) the person sees a light, a bar and a lock while you work, and can press **Take over**. Tools are refused while they hold the browser.

- `request_human_help(message)` shows your request in the bar with a **Done** button; then `wait_for_human()`. Use it for anything a person should do: logging in with 2FA, a CAPTCHA you should not solve, confirming a payment.
- The person changes the overlay from its **...** menu or `mcp-stealth-chrome settings`. You do not need to.

## Bot checks and CAPTCHAs

Solve a challenge only where the user is entitled to: their own site or test keys, a demo page, or a site they asked you to use with a check they want you to pass. When in doubt, hand it to the person with `request_human_help`.

- **Cloudflare / Turnstile:** `browser_launch` and `navigate` handle the widget themselves (`auto_verify`). For a full-page "Just a moment..." challenge, `solve_turnstile_oscursor()` clicks with the real OS cursor; it takes over the mouse for up to 50 s, so tell the user first.
- **reCAPTCHA v2 (checkbox and image grid):** `solve_recaptcha_ai()`. It needs a vision-capable model that the user brings (BYOK): `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL` (any OpenAI-compatible provider) or `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` in the server's environment, or `provider`, `base_url`, `api_key`, `model` passed in the call. Environment keys are sent only to their paired environment address or provider default; a different `base_url` requires an explicit `api_key`. On "No vision provider configured", ask the user which provider to use. Never invent or guess a key, and never repeat one back. A checked box is not proof: confirm the page accepted it (its own success message or result).
- **reCAPTCHA v3:** nothing to click or solve. It scores the session from 0 to 1 by profile, IP and behaviour. A warm persistent profile scores better than a new throwaway one.
- **hCaptcha:** there is no built-in solver, and hCaptcha's terms forbid bots and AI that bypass its challenges. Use `request_human_help`. `solve_captcha(kind="hcaptcha", ...)` exists only for a solving service the user has a key for (`CAPSOLVER_KEY`).
- `detect_anti_bot()` names the protection on a page and the tools that fit it.
- `console_start()` is quiet by default: it reads console text and uncaught errors without the CDP domain a page can detect (the `Error.prepareStackTrace` probe), so it may stay on for protected sites. `mode="full"` adds stacks and object contents but is detectable: not on protected sites. `console_stop` turns either off, and does not undo what a page saw.

## Parts the person does not want read

- When the person says a part of a site must not be read (a balance, a sidebar, an ad column), add a mask before reading it: `page_mask(action="add", site="bank.example", selector="#balance", label="balance")`, or `box=[x, y, width, height]` for a fixed area; `path="/account/*"` narrows it. Masks last across sessions; you can add and list them, only the person removes them (`mcp-stealth-chrome settings`).
- On a masked page images come back with the part blacked out and text with `[masked: label]`; the reply counts the hidden parts. A mask that matches nothing makes whole-page reads refuse: tell the person, do not work around it.
- Scripts (`evaluate`), raw HTTP and readers that cannot be filtered (`console_get`, `network_get`, `intercept_log`, `export_har`, cookie, storage and IndexedDB reads, traces) refuse on a masked page or site. Do not retry with `allow_on_masked_page=True` unless the person says so.
- `web_search`, `deep_research`, `smart_fetch` and `scrape_markdown` leave out results on a masked site and say so. A frame of a masked site inside another page is masked too. In `wait_for_pixel` and `screenshot_burst` a masked part that moves can make frames drop; the reply says how many.

## Rules

- Do not log in, post, like, follow, comment, buy or submit real personal data on the user's accounts unless the user asked for that exact action.
- Never print cookie values, tokens or API keys. `cookie_list()` masks values unless `reveal_values=True`; use that only when the value itself is needed.
- One page at a time: read the result, then decide. Do not chain clicks on coordinates measured before the page changed.
- When a tool refuses, the reason is in its text. Fix the cause it names instead of repeating the call.
