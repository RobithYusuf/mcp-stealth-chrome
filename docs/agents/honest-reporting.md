# Honest reporting

Part of the agent guide: [AGENTS.md](../../AGENTS.md) says when to read this. Its rules bind like the rest of the guide. Add what you learn about this topic here, not to AGENTS.md.

This is the spine of the project. A tool that reports a rosier state than reality is the worst
failure mode for an agent: the caller cannot tell, so a wrong "success" spreads into wrong
conclusions. Each rule below replaced a real lie.

## Before a click

- A click result must reflect what happened. `click`, `click_text` and `click_role` hit-test the target first
  (`elementFromPoint` on its own root node: a shadow root answers for itself, `document` stops at the host) and refuse,
  naming the blocker, if the point belongs to something else.
- An empty `_click_probe` is an unanswered question, not a pass: `_blocked_reason({})` refuses. `humanize=True` presses
  a random spot rather than the tested centre, so that spot gets its own hit test first.
- Never call nodriver's `Element.click()`: it is a JS `el.click()` (`isTrusted=false`) after `flash()`, which inserts a
  node into the page. `_click_and_report` sends real input at the settled position; a JS click happens only with
  `js_fallback=True`, and the result says so.
- Hit-test only once the element stops moving: `scroll_to` is smooth by default, and a target measured mid-scroll
  passes, then is clicked where it no longer is.
- An element that never stops (an animation) is read again just before the press and led by its own speed
  (`moving_target.py`, `_press_at`): the human-like approach takes 300 ms, and at 300 px/s 10 of 10 presses missed the
  button and read "clicked; page changed", since such a page always changes. One equal reading is not rest: a button that
  swings is back in its place for a moment, so `restless` positions are always led and verified. Listeners in the isolated world say what
  the press reached; a miss is an error (`MISSED`), and a landing that could not be read is said to be unread.
  Measured on a 90 px button at 100, 300 and 600 px/s (10 each, 22 Dec 2026): 10, 10 and 7 hit, the other 3 said so.
- `hover`, `click_element_offset` and `click_at_corner` use `_prepare_target` like a click; without it they reported
  `hovered` and `clicked` outside the viewport and on covered elements.
- `mouse_click_xy` does not refuse a covered point (coordinates are the caller's choice) but reports what is there just
  before the press, from the isolated world (`_what_is_at`): tag, id, name, some text; for an iframe, the URL of the
  frame it shows (`DOM.describeNode` frameId matched in `all_frames`, so a form-posted frame with no `src` is named) and
  the point inside it. Frame URLs are navigation URLs, not masked. A 25 px layout shift once sent a click into the next
  field, reported only as "clicked (x,y)".
- Refusing is not enough (on github.com the first match for "Issues" is a hidden marketing `<span>`): before giving up,
  `click_text` looks for another reachable element with the same text, scrolling it into view if that is all it needs.
  The result says another element was clicked ("the first text match was unreachable (why), so a reachable element with
  the same text was clicked"), except when it was the first match, only out of view, and the one reachable element found
  (out-of-view ones count): then just "(scrolled into view)", since the old "used a visible one of 1 candidates" read as
  a different element. `found` counts reachable candidates only: a hidden decoy plus the real control is found == 1 and
  still needs explaining.

- The twin `click_text` takes is the one a person could press, and the result names the ones it passed over
  (neal.fun, 17 Dec 2026: "Main lagi" matched a button in a share card at y=-576 first, and another match sat
  in a container with `opacity:0`; the scan then scrolled to the card button's neighbour and clicked an invisible
  element, reporting "(scrolled into view)"). `_CLICK_TEXT_RESCUE_JS` first drops what no scrolling fixes, each
  with its reason: hidden by display or visibility, `opacity:0` on the element or any ancestor (`getComputedStyle`
  does not inherit it, so the ancestors are walked; the click probe does the same), `pointer-events:none`, disabled,
  zero size, a fixed box off the screen, a box above or left of the page start (scrolling cannot go there), a box
  clipped by an ancestor with `overflow:hidden` or `clip`. Then it tries the candidates already on screen, and only
  when none can be pressed does it scroll to one; a scan that clicked nothing puts the scroll position back. The
  result says `passed over N other match(es): <button#x> (reason), ...` (up to 6, then a count), also on the error
  path. `found` counts the candidates that survived the first drop, `seen` all matches.

- `click_role` never clicks another role's element. It fell back to a text search, and on PXP's country list (rows
  with no ARIA role) `click_role(role="option", name="United Kingdom")` clicked the search field and said
  "clicked" (12 Dec 2026). With no element of that role it refuses, names a text match if there is one, and points
  to `click_text` and the snapshot's `role=option?` rows.
- `fill` types; it does not choose. On a field that searches a list (an option-like entry with the typed text in the
  field's wrapper, three levels up, or in what aria-controls or aria-owns names; or role=combobox or
  aria-autocomplete) the result says typing may not choose the entry and how to pick it. PXP's field read "United
  Kingdom" after fill while the page said "Please select country", and that page keeps the old error until the
  field loses focus, so an agent took a pick that worked for one that failed and typed again, undoing it
  (28 calls). `fill` focuses from JS, which does not open a list that opens on a click.

- The point a click presses is the point it hit-tested: the visual centre of the element (where the diagonals of its
  quad cross; the mean of the four points was 3 to 12 px off a card under `perspective`, and equals it for any affine
  transform), tested with `_point_is_on` at those exact numbers, not at a fraction of the bounding rectangle. For a turned
  or skewed element the probe's own centre test is not enough (it tests the bounding rectangle's centre), so
  `_prepare_target` tests the quad's centre too. `click_element_offset` and `click_at_corner` take fractions of the
  element's OWN box through its transform: (0, 0) is its own top-left corner wherever a rotation put it, and the
  docstrings say so,
  through a projective map of the four corners (`QuadPosition.point`; bilinear missed by up to 10 px under perspective).
- Under a 3D context (`perspective`, `preserve-3d` or `backface-visibility: hidden` on the element or an ancestor) the
  hit test accepts only the element or something inside it. Elsewhere an ancestor on top still counts (a label around
  a hidden input), and that leniency pressed a card showing its hidden back face, and one behind the viewer, at a point
  where the stage answered, with the click reported as made (`click` said "clicked" and the page got nothing).
  Chrome's own hit test under perspective can cover less than the painted card (a `preserve-3d` card answered over its
  left 100 px of 175), and Chrome's quad of an element partly behind the viewer is not a convex quadrilateral; the click
  is refused when the page would not deliver it to the element, whatever the paint shows.
- A press within 2 px of the target's border box (its rotated outline when transformed, from `DOM.getBoxModel`) says
  `EDGE CLICK` and how far, in `click`, `click_element_offset`, `click_at_corner` and `mouse_click_xy`. It is a
  statement about where the press went, not a failure: nothing is refused.
- `trace_events=True` on `click` and `mouse_click_xy` lists the DOM events the page received during the press. It reads
  capture-phase listeners that live in the isolated world (`click_trace.EventTrace`), so the page's own scripts, a patched
  `addEventListener` included, never see them, and they are removed right after the press. A press into a frame is traced
  in that frame's own isolated world (`refs.evaluate_in_frame_world`): the frame of a ref's element, or the frame under
  a `mouse_click_xy` point (`refs.frame_at_point`, which follows a cross-origin iframe into its own target). Listeners
  in the main frame see nothing of it, since events never cross a document boundary (measured on a same-origin and a
  cross-origin iframe), and the result names the frame (`(frame http://127.0.0.1:...)`). A frame that cannot be
  reached says `events were not traced`, not an empty list; a dialog that blocks the page, a navigation or an unusable isolated world each say
  that the events were not read, never an empty list.

## After a click

- With `verify=True` (default) a fingerprint before and after decides; no change says
  `clicked but NO page change detected within 450ms`. It includes the element's own tree and state (else an iframe, shadow tree or
  checkbox change reads as none) and `_page_sig` hashes the body HTML (by length alone, a counter going from 1 to 2 read
  as `NO page change` and an agent clicked again).
- Focus counts only when it lands on another element: a real click focuses its own target, and clicking anything
  unfocusable leaves focus on `<body>`.
- Text the page changes by itself is no evidence (`self_changes.py`). A dead button beside a one-second clock read "page
  changed", F8 beside it too, and `click_and_wait` took the tick for the click's effect (0.50.1). A MutationObserver in
  the top document's isolated world, put there with the world (`refs._new_world`), counts an element as changing by
  itself after three changes with no input event in between, each over 500 ms after the last one. The reading before the
  action remembers those elements and the ones after it leave the same ones out (`since=before["mark"]`, `_since`): a
  reading that leaves out others compares two different things, so every reading after an action passes it on, 0 when the
  one before was plain. Three changes, not two: "Saving…" then "Saved" after a click is two.
- Left as evidence on purpose: an element around the pressed control (its re-render may be the answer), `<body>`, one
  with over 30 elements inside, one that stopped ticking. Not covered: a clock inside an iframe, one that ticks slower
  than the caller acts (a minute clock), and `wait_and_click(expression=)`, whose poll runs in the page's own world.
- So a change is named (`<p#total> "3" → "4"`, two at most, 40 characters each): with a clock nobody had seen tick yet
  the caller can still tell. On a page a mask applies to only the element is named, since the net knows a masked text by
  what it says now, not by what it said before. `click_and_wait` says `unsure` when only text changed on a page watched
  for less than 3.5 s.
- `_click_outcome` runs only with `verify=True`; an empty fingerprint on either side (`_page_sig` gives `{}` for an
  unreadable page) says `the outcome could NOT be verified`, never a bare `clicked`.
- A click that opens a tab changes nothing on its own page: `_page_sig(pages=True)` lists the tabs and `_click_outcome`
  names the new one, or a working popup button reads as dead and gets clicked again.
- Reads come at 0, 50, 120, 220, 330 and 450 ms (`_VERIFY_PAUSES`) and stop at the first that differs, plus one 60 ms
  later to name a navigation or new tab that follows. Handlers change the page before the click is acknowledged, so the
  old fixed 350 ms was wasted on every working click. Only "NO page change" waits the whole time, longer than before on
  purpose (a handler reacting after 300 ms sat at the old edge): do not shorten the last pause to speed up dead clicks.
- `_page_sig` reads page and element in two calls, and an Enter-submitted form can replace the document in between: old
  URL, empty element half. `press_key` called that "the focused element changed" on macOS CI (37 of 100 presses when
  forced locally). An empty element half over an unchanged page is no answer yet (`key_outcome.element_unread`; `active`
  left out, since a blur before submit leaves focus on `<body>`); the next read shows the navigation. The tab list is a
  third call, read last, so on such a read it already has the new address: comparing it made the read look whole, and a
  page that sets `location.href` about 50 ms after Enter was misreported in 76 of 130 presses. Only a new tab counts there.
  `_sig_after_action` applies the same rule within `_VERIFY_PAUSES`; a click still torn at the end says the element
  could not be read. `key_outcome.watch` ends at `settle_ms` plus `READ_LIMIT` (5 s) even if a read never answers,
  calling the effect unknown; no change still waits `settle_ms`.

## wait_and_click

- A target that lives under a second (a whack-a-mole page, 600 ms) was gone by the time `batch_actions[wait, click]`
  reached it: 0 of 10 caught in `tests/test_wait_and_click_e2e.py`, against 10 of 10 for `wait_and_click`. The wait and
  the click are two trips, and `click` adds `scroll_to`, a hover and a settle. `wait_and_click` polls inside the page
  (isolated world for a selector, the page's own for an `expression`), hit-tests the centre of the bounding rect in the
  poll that finds it, and the same call presses that point with no move, scroll or settle first.
- The hit test is the poll's own, a CDP round trip before the press, so the result says so: what it found at the point,
  and how many ms passed between that hit test and the press (`pressed Nms after that poll's hit test ... not read
  again before the press`). Nothing is re-read just before the press; a re-read would be another trip.
- Most of that gap is Chrome delivering the poll's answer, not our code (press 0.1 ms after the reply reached Python):
  about 1 ms when the first poll found the target, 15 to 50 ms when a later poll did, with other Chromes running.
  Do not report the gap as smaller than it was measured, and do not promise an upper bound.
- A target not clickable at timeout is an error naming why the last poll refused (no match, no size, hidden, outside the
  viewport, covered by `<x>`) and says nothing was pressed. Only the main document is searched.
- Page-side `buttons` on `mouseup` reads 0 whatever `buttons` the release carries (Chrome keeps its own state), so only
  `humanize.button_mask` has a test for the release value, not the E2E page.
- `batch_actions` lines end with ` (N ms)` and `workflow_run` steps carry `ms`: the tool call alone, the tripwire
  checkpoint and the report building left out. A slow step shows.

## What a key press changed, and Enter in a field

- A key's "page changed" is a change of words, structure, form state, focus or URL, never of HTML alone. `_page_sig`
  carries `tlen`/`thash` (the page's text), `shape` (hash of the tag sequence) and `form` (hash of input, textarea
  and select values and checked states) beside `hash`, which also moves with an attribute. I'm Not a Robot level 3
  read "page changed" after Enter in a field the game does not handle: only an animated WebGL node's attributes had
  moved (`key_outcome.classify`, kind `attrs`). The focused element's own `len` (its tree's HTML length) is left out
  of the comparison for the same reason, and `element_unread` leaves `hash` and `len` out when the typed fields are
  there, or a torn read on an animating page would read as "the focused element changed".
- An attribute-only change is held back (`watch`): when the HTML keeps taking new values read after read the page
  is animating by itself, the result says `NO meaningful page change` and that the attributes kept changing, and
  `after["attr_churn"]` is set; when it settles on one new value (three equal reads) it is reported as
  "only element attributes changed", the weakest kind. Not a baseline read before the key: a second `_page_sig` before
  the press would shift the read numbering that `test_enter_reports_navigation_when_the_document_goes_between_two_reads`
  relies on, and costs time on every key. Known limit: an animation that stops by itself after the key reads as a
  settled attribute change.
- Enter in an `<input>` or `<select>` says what happened to the form (`key_outcome.enter_sentence`): a submit event
  fired (on which form, cancelled by the page or not), the browser refused the form (`invalid` events counted), or
  `Enter reached <input#q name="q">; no submit event and no navigation` (also "which is in no form"). Listeners are
  capture listeners on the isolated world's window, installed just before the key and removed when read
  (`evaluate_isolated(..., allow_page_world=False)`: unlike `apply_isolated` it never falls back to the page's world,
  where the page could see them). They are read right after the key is acknowledged, but a form that navigates on a
  fast server can take the old document first (seen in about 1 of 3 runs on localhost). So `Page.frameRequestedNavigation`
  is armed too (`arm_form_navigation`, removed with `_drop_handlers`, never `remove_handler`): a `formSubmission*` reason
  is Chrome's own note that the form was submitted, and the sentence then says the submit event was not read. A key in an iframe
  or a textarea is not watched (no sentence).

- "No submit event" is certain only when nothing else changed. A page that does its work in a keydown handler and
  cancels the key gets no implicit submit, and the old sentence ("no submit event and no navigation; page changed")
  read as if nothing had happened and the page changed by itself (Human Benchmark Number Memory). With a page change
  the sentence is now `submit not observed (the watch saw no submit or invalid event; the page reacted to the key, ...)`
  (`enter_sentence(reacted=True)`). A React form whose onSubmit cancels the event and swaps the view IS seen
  (`tests/fixtures/key_react_form.html`): React's delegated handler does not hide the event from the capture listener.
- `type_text` into a focused element that is not a text field (a `div tabindex` that listens for keydown) sends the
  key events and says nothing can be read back; newline and tab are refused there, and body or nothing focused is
  still refused. `fill(humanize=True)` uses `type_text`'s delays.
- `type_text` counts where its keys went (`typing_focus`: a passive keydown listener in the isolated world, removed after
  each call). When the focus moved it says "of 17 keys, 5 to <input#a>, 12 to <input#b>" and no longer compares: it read
  whichever field had the focus at the end and called the difference "the page's doing". Keys to no field, or into a frame,
  are an error; keys to another field are not (OTP boxes hand the focus on). Keys the page did not hear count as "into
  <iframe>" only while a frame has the focus: a page that stops the event before our listener still takes the key.
  A field drawn again under the same id is the same field.
- `type_text` ends with what the field reads (`typing_support.compare_field`: matches, contains, formatted, differs;
  differs is reported, not an error, since every key was acknowledged: it is the page's doing; a password shows a length) and whether the page settled (`settle_note`, the click path's
  `_page_sig` and `_click_change`: "still changing" for an animated page; unhumanized typing reads twice one frame apart and says
  it waited no longer). A key event that failed or got no
  reply within 8 s makes `type_text` and `fill` an error naming how many keys were sent of how many (`KeyDeliveryError`);
  it never reads as typed. With `stop_when` the result says it stopped, after how many of how many characters, and
  that the check runs every 100 ms; a condition already true before the first key types nothing and says so; one
  that cannot be evaluated is an error before any key.

## A canvas the DOM cannot see

- When the point of an action lies over a `<canvas>` or `<video>` (`elementsFromPoint`, so one under a transparent
  drag catcher counts, as pannellum has; open shadow roots too), `canvas_pixels` captures that region small
  (`Page.captureScreenshot` with a clip, at most 96 px on the long side, PNG) before and after, and the outcome says
  `canvas pixels changed`, `canvas pixels did not change` or that it was not measured and why. A pannellum drag that
  turned the view 46 to 65 degrees was reported "NO page change detected" for every `drag_and_drop`.
- The measure is the share of pixels whose grey value moved by more than 12 of 255, changed from 0.2% of the region
  and at least 3 pixels. A mean difference would hide a small bright patch moving. PNG, not JPEG: JPEG noise reads as
  change. Limits, all said in the module: a change under about 1/96 of the canvas side can vanish in the downscale;
  the capture is what the screen shows over the canvas, so something drawn on top counts; a canvas inside an iframe is
  reported as not measured, not as unchanged.
- Two samples are taken before the action, 80 ms apart. A canvas that differs between them draws by itself, and the
  result says `already changing before the action, so its change proves nothing`, whatever it did afterwards. A canvas
  that only animates now and then can still pass as still.
- The after sample waits two animation frames (a hidden tab gets 0.3 s of patience, then samples anyway) and, if
  nothing moved and the wait was short, looks once more 120 ms later. A canvas change with no DOM change is not
  worded "NO page change detected" (`_click_outcome`); with one it is appended to the change.
- A page may refuse a click with a shake and no words (neal.fun's Verify). `_ELEMENT_SIG_JS` lists the animations on the
  clicked element and its ancestors in the isolated world, and `_started_animations` keeps those that began after the read
  before the click, over every read: a 300 ms shake is over by the last one. Left out: transitions (hover and `:active`
  start one on most buttons) and descendants (a ripple). `mouse_click_xy` reads the
  element at the point at once, and 60 ms later on a control. That second read is left out in `workflow_run` and
  `batch_actions` (it took a click from 16 to 114 ms), so there a handler that shakes the button later is not seen.
- `mouse_drag_path` takes the same check (`verify=True`, the canvas under its first point). The end point is not
  sampled: a stroke acts where it starts, and a second canvas would add 200 ms for a case no page showed. Cost
  measured headless: +535 ms off a canvas with a still DOM (the 450 ms wait for a reaction), +735 ms over one.
  batch_actions keeps 160 characters of a step's result, so the result puts the verdict early (a long detail
  pushed "canvas pixels changed" out of the line).
- A drag the page drops is not always ours. pannellum's `onDocumentMouseDown` returns while `!loaded`, and
  `loaded` turns true when the panorama image is in; a drag pressed before that reads "NO page change detected"
  and the next one works (reproduced with pannellum 2.5.6 on a local page whose image took 2 s: the press reached
  the page, yaw stayed 0, `isLoaded()` was false; after the load the same drag turned it 34 degrees). On the real
  pannellum.org home page three first drags after `navigate` all turned the view. No workaround: a person's drag
  at that moment is ignored the same way. The honest line is the right one; wait for the page's ready signal.
- Cost, headless, local page, median of 5: 1 ms off a canvas (one `elementsFromPoint`), about 160 ms before and 40 ms
  after on one (the 80 ms gap and four captures). `drag_and_drop` passes its start point; an element click reaches it
  when the element is itself a canvas or video (the element fingerprint reports its centre). `mouse_click_xy` has no
  verification of its own, so it reports no canvas outcome.

## Isolated worlds

- The hit test, fingerprints and challenge look run in the frame's isolated world (`refs.apply_isolated`,
  `refs.evaluate_isolated`): in the page's world a page can replace and watch `getBoundingClientRect`,
  `elementFromPoint`, `getComputedStyle` or `querySelector` (one click made 37 such calls). The DOM is shared, so
  answers match; page globals are not (`window.turnstile` is undefined there). Both helpers fall back to the page's
  world when the isolated one is unusable. New DOM-only probes go there too.
- The media look on every navigation (`media_probe`, 0.42.3) lists media in the isolated world too: in the page's world it
  called `querySelectorAll` twice per navigate, which a page can watch. Only when a media element has failed does a
  ranged `fetch` run, and that one runs in the page's world (it needs the page's cookies and a promise).
- A kept context usually fails once after a navigation and is remade, but context ids are unique only per renderer
  process: after a cross-site navigation the kept id named an about:blank ad iframe, navigate said
  `final_url: about:blank` for a loaded page (8 of 8 cross-site runs; same-site 0 of 9), and the fingerprint and
  `_what_is_at` read that iframe. So each world `refs` makes holds a random mark in its global (`_new_world`), and
  scripts in a kept one go through `refs.guard` or `guard_function`, which throw `STALE_WORLD` without the mark so the
  caller remakes the world. A new caller of `_world_context` must do the same.

- `click_and_wait(expect="auto")` reports success only after a positive signal: navigation/URL change, a matching request, a DOM mutation, or a declared target. Network idle with zero requests is not evidence that a click took effect; the result is an error that names what was watched and how long, and includes native form validity when the clicked control belongs to a form. A DOM observer is armed before the click, and auto uses one total timeout budget rather than restarting it for each fallback.
- A request after the click is evidence only if the page did not send it on its own. On a page that polls (a POST
  heartbeat, GraphQL polling), a dead button was reported as success because the next heartbeat came after the click
  (12 Dec 2026). The watch remembers each URL path requested between arming and the click, and seeds that memory with
  the page's resource timing from the last 5 s (`performance.getEntriesByType('resource')`), since a poll slower than
  the few ms of arming is never seen live; a request in the arming window is never a match. A request after the
  click to a remembered path is not counted, and when only such requests came the result is `"not verified"`, names
  them (`requests_not_counted`, URLs masked) and says the click may or may not have acted: a Save button that POSTs
  to the polled URL looks exactly like the poll. A full resource timing buffer (250 entries by default) means the
  history was not measured: no request alone counts, and one after the click reads `"not verified"` naming the buffer.
  So is a page younger than 2 s (`_YOUNG_PAGE_MS`, from `performance.now()` at arming): navigate, then an immediate
  click, and the page's first heartbeat came 42 ms after the click with nothing yet to compare it with (benchmark,
  12 Dec 2026). A page 3 s old has already shown a 100 ms or 1 s poll, so the threshold is not the 5 s lookback: at 5 s
  a POST with no DOM change on a quiet page read "not verified" too. The history rule applies only to a request that
  would count; a GET without a DOM change keeps its own verdict.
- Auto watches the request, the URL and the DOM at once (`_auto_race`) and returns on the first. It waited for a
  request first, so every click whose only effect was a DOM change or a navigation without a counted request took
  the whole timeout: 8 s for a spinner seen after 92 ms (benchmark, 12 Dec 2026). When two are there at one look, a
  request is named before a navigation and a navigation before a DOM change. Network idle is not an effect in auto:
  the page's own polling is traffic too.
  The limit that remains: a page's first request to a URL, if it lands just after the click, cannot be told from the
  click's own. Auto names a request before a navigation seen at the same look, so on a polling page a link click can
  succeed with a heartbeat as its evidence (the outcome is right, the evidence is not; review, 12 Dec 2026). A GET with no DOM change is not evidence either. A 5 ms poll in
  `test_click_and_wait_auto_does_not_take_the_pages_own_polling_for_the_click` is what puts a request inside the
  arming window; at 100 ms the arming-window mutation passed every test.
- A 3-D Secure challenge opens seconds after a Pay click, in an `<iframe>` with no `src` (its document arrives by form POST),
  and auto returned on the token request ~280 ms in, so two agents slept blind and found it with `list_frames` (12 Dec 2026).
  `click_and_wait(expect="frame")` waits for a child frame that was not in the pre-click set to get a document (frame ids from
  `refs.all_frames`, so out-of-process frames count; about:blank does not) and says how long after the click; none in `timeout`
  is an error, and a pre-click listing that failed refuses before clicking. Auto does not list frames: walking
  every frame, out-of-process ones included, added ~300 ms per call on a news page with 60 ad frames. `describe_page` lists
  `iframes` (rendered ones, largest first, at most five, current document URL from CDP, not `src`; two CDP calls, the frame
  tree and the browser's iframe targets, not a connection per frame, which took ~380 ms there) and leaves the key out when
  there are none.
- Auto-handled native dialogs are named in click and key outcomes with their type, short message, and action, so a dismissed alert is not mistaken for a dead control.
## Dialogs

- A native dialog blocks the renderer, so input is never acknowledged (a click on an `alert()` button hung forever).
  `_dispatch_input`, used by pointer moves too (`onmousemove` can open one before any press), stops waiting once
  `_watch_dialogs` sees a dialog, and names it. The watch is armed before input, since `Page.enable` needs the renderer
  too; `dialog_handle` answers one already open.
- Giving up the wait leaves the gesture's task running (a press blocked on mousedown must still release) but marks it
  stopped (`humanize.CURRENT_GESTURE`, bound in that task only), so `move_pointer` and `check_gesture` send nothing
  more. Before, 7 to 11 leftover moves reached the next page after the tool returned and opened its alert under another
  tool, which the guard in `_app` then stopped (now and then, macOS and Windows runners). A dialog from the path means
  `NOT clicked`: path and press are separate input (`humanize_click` said "clicked" with its press queued behind the
  dialog). Chrome drops input sent while a dialog is open.
- Anything else needing the renderer waits forever under a dialog, timeout or not: `_app._run_unless_a_dialog_blocks`
  refuses or stops it and names the dialog. A new tool that does not touch the page goes in `_RUNS_DESPITE_DIALOG`. A
  dialog counts only once `_watch_dialogs` armed that tab, so one on a tab no tool touched is unseen.
- `Transaction` in nodriver up to 0.48 is a Future: a reply after `wait_for` cancelled it raised inside the CDP listener
  and killed it, hanging every later call on that tab. `patches._patch_transaction_late_reply` closes that.

- `describe_page(wait_stable=True)` calls the state `quiet`, not `stable`: a quiet DOM is only a measured interval of no mutations. Without `ready_text` or `ready_selector`, the result explicitly says readiness was not checked. With either condition, it reports whether the condition was met before the timeout; native validity errors from a refused form submission are included in `errors`, while untouched required fields are not.
## Empty, failed or not measured

- `fingerprint_audit`: an empty full version list or platform version opposite a populated page is a disagreement. An unavailable field is not a match. The loopback tab gets the normal new-tab identity before navigation, then proves it against the selected page before testing local frames and the service worker. A tab-only override can make that comparison impossible. Never register a worker on the selected site. Cookie counts are not proof of login, and a saved location lookup is not the current exit.

- An empty result must differ from "not measured": `console_get` returns
  `{attached, capturing, since, total, messages}`, `intercept_log` reports `active` and `stop_reason`, and
  `storage_snapshot` marks each area `measured` and lists failures in `errors` (a snapshot that silently failed on
  cookies makes `storage_diff` blame the action under test).
- Absence of evidence is not evidence: `_ensure_browser_dead()` sets `verified` only when a process was positively
  observed gone; with no PID and no profile to scan it stays false, and no clean close may be claimed.
  `_close_incomplete` does not count that as a failure, so every result built on such a report adds `_kill_note`
  ("stop was requested, but no process could be checked to confirm it ended"): `browser_close`, and the failure
  paths of `browser_launch` after the start, where the cookie path says "asked to stop", not "was closed". A kept
  handle's note says to call browser_close to try again, never that it will end the browser.
- A cookie refusal says "the profile was not changed" only where that holds. The last `_cookie_preflight` of
  `browser_launch` comes after the commit, the vertical tabs and lean writes and the tidy-up, so it is passed what
  this launch had written (`_launch_written`) and says "Nothing was started; this launch had already written ...".
  Only what was written is said as written; the tidy-up (`clean_profile_state`, the window-state wipe) can change
  nothing, so it is said as run ("run its tidy-up of stale locks and window state"). The first look keeps Chrome's
  text byte for byte. Known gap: a refusal of `_commit_cookie_move` itself still says
  "not changed" after its marker was written (shared with spawn_browser).
- A launch cut short by `browser_recover` is an error that says so, never the success of a step it had
  reached: "browser_launch of instance 'main' did not finish. browser_recover asked this launch to stop
  while it ran. Its browser was ended." It says the recover asked it to stop, not that the recover reset
  anything: the recover marks the launch before it waits, and may then find another pair and reset
  nothing; its own result says whether it reset. An error the step had already reached stays first, with
  that sentence after it; a cut after the cookie commit says what the launch had written. A launch the
  recover had to cancel says so ("it was cancelled at the step it was waiting on"), and that its browser
  was asked to stop without a checked end. A tool refused during a launch says it was not done and to
  call it again once the launch has returned, nothing about when.
  A `browser_recover` whose instance stopped being the current one, or came to hold another browser, while
  it ran resets nothing and is an error saying which ("browser_recover did not reset: instance 'main'
  stopped being the current one while this recover ran, ..."), then what it did; never "recovered".
- `fill_form` fails when a field fails, and then does not click submit. `batch_actions` counts failures by the `Error:`
  prefix, so a failure reported through `ok()` counts as success. Non-list or empty input is an error, not
  `0 actions OK`; a non-object item is a counted failure.
- A cut preview says it was cut. A `workflow_run` step's `result` was `text[:500]` with no mark, often mid-key
  (`redirect_c`), and read as the whole result. `workflow._preview` ends a longer one at the last line break or `, `
  in the final 80 characters (else at 500) and appends ` ... [+N chars; ...]`; a short result is unchanged.
- `server_status` measures `os_cursor` on a thread started with the server and says `still being measured`
  (`available: null`) until done: a cold Quartz and AppKit import takes seconds while profile_gc and the Dock check run,
  and a timed wait answered `not measured (TimeoutError)` on the first call.
- `server_status` exposes `compat_patches`: a patch that fails to apply crashes nothing but kills the CDP listener at
  the first mismatched payload, so captures come back empty and look like a quiet page.
- A page change is weak evidence that a person finished. Without the overlay's Done and without a selector or URL,
  `wait_for_human` counts one only `HANDOFF_GRACE` (5 s) after `request_human_help` or the call, the baseline
  following the page until then, and once it held `HANDOFF_SETTLE` (2 s): a new URL once the URL held, since a page
  that keeps drawing would never count, and then the result says the content did not. It never says completed: it names
  what changed (the URL from what to what, or the content's counts), says the page may have done it, and leaves the
  request pending, as a timeout does. Dropping it made the next wait say request_human_help had not been called.
  Only the bar's answer, the selector or the URL close a request.

## A site's verification page (the anti-bot tripwire)

- A navigation that reached a site's verification page is never a success. With `antibot_tripwire` on pause (the
  default) its result is an error that starts `antibot_paused:`, the status right after "Error: ", so a workflow, a
  batch and an agent all count it the same way. It says "not the page asked for" and replaces the navigation's body,
  whose redirect chain held the 2 KB tracking URL; with expect_url or expect_status given the pause is the answer and
  the mismatch is not added.
- A launch (`browser_launch`, `spawn_browser`) that reached one says in its first line that the browser is running and
  stays open on that page: an agent that reads "Error:" from a launch tends to launch again.
- A pause in `workflow_run` or `batch_actions` is not a failure: no `failed_at`, not in `failed_count`. It stops the run
  whatever stop_on_error or continue_on_error say, opens no page after it, and is named with `paused_at`,
  `paused_path`, `resume_with` and the whole vars. resume_with runs again a navigation that reached the page, and
  starts after a click that did (the click is not repeated).
- A click or key that led to one did happen, so its result stays no error: one line goes first. In warn mode the line
  goes first too, after "Error: " for an error, so counting by that prefix still counts it.
- A page said before on the same tab (host and path) is said in one line; a workflow's or batch's report says it
  whole, since that report is read alone.
- Unknown is not clean: a look whose page read failed withdraws nothing and says nothing. A look that raised leaves the
  tool's own result as it was before the tripwire existed.
- It hands over, it does not judge the answer. After Done the next look checks the page again; still on it means
  asked again, and the result says the earlier request was answered, so it does not read as a failed Done.
- The tripwire withdraws only a request it made itself (`_HUMAN_HELP[...]["by"] == "tripwire"`), when a later look
  finds the tab elsewhere, and says so in the next result. A request made with request_human_help is never withdrawn
  or replaced by it.
- No rule fires on a word alone in a URL: a built-in rule names a host, and a page's words are read only on a host
  whose rule asks for them. A Cloudflare challenge counts only with the challenge page's own marks, which do not depend
  on the page's language (its inline `_cf_chl_opt` script, its `/cdn-cgi/challenge-platform/.../orchestrate/` script,
  a `__cf_chl_f_tk` form), and with its widget not solved; a site served through Cloudflare (its `jsd` script) or a
  Turnstile in a login form never fires. The English title "Just a moment..." counts only with an unsolved widget.
  Known limit: a challenge page without those marks (a Cloudflare redesign) is missed, which is the old behaviour; a
  false stop of a long run is not acceptable.
- The challenge phrases ("just a moment", "checking your browser", "verify you are human") are also what a page ABOUT
  Cloudflare says. A product landing page quoting them, with no widget, made auto_verify wait 2 s and say "CF detected
  but no clickable widget found" (field report, 21 Nov 2026). `_CF_CHALLENGE_PROBE_INITIAL_JS` (auto_verify's first
  look) counts them only with the challenge page's own marks; the widget's own DOM marks count as before. The ACTIVE
  probe still counts the phrases alone (open item).
- Probe solver aktif masih memakai frasa halaman untuk memutuskan apakah tantangan tetap ada. Hasil solver bukan bukti lolos; caller harus membaca halaman atau meminta bukti manusia sebelum menyimpulkan verifikasi selesai.
- The page line cuts the query and says how much and that get_url gives it whole: navigation URLs are never masked, and
  the cut is for length only.

## FedCM

- `fedcm_dialog(action="list")` distinguishes an open chooser, no open chooser, and a tab where watching was not measured. It lists account names and emails, never assertion tokens.
- Selecting an account is reported as the CDP command and observed dialog/page facts; it never claims that the site signed the user in. Selection is only allowed with an explicit account index or exact email, and only after the user asked for that sign-in.
- Dismissing reports whether the dialog closed and whether cooldown was requested; it does not infer what the site did afterward. Action results carry a short FedCM note while the chooser remains open.

## Held keys and buttons

- `key_down`, `mouse_down` and their results say "the page's reaction was not checked": nothing here read the page. Every
  result of the held-input tools lists what is still held ("still held: ArrowUp, mouse left"), and `key_up` / `mouse_up`
  of something not held says so and sends nothing, rather than reporting a release that did not happen.
- `press_key(hold_ms)` reports the time it was really held (`held 401 ms (asked 400)`) and the repeat keydowns sent, and does
  not verify an effect: a hold is not a press whose page change can be compared.
- A keyup or mouse release that could not be confirmed is said so ("not confirmed"); the server still drops the key from its
  held state, because a page that does not answer cannot be asked again.

## Pictures from workflow_run and batch_actions, and a data: URL cut at '#'

- A screenshot step with `output_mode="inline_image"` inside `workflow_run` or `batch_actions` was returned as a
  path only: the step text is cut, and the reply was one text block, so the picture never reached the model
  (neal.fun, 17 Dec 2026). Both tools now collect those pictures (`image_output.ReplyImages`, offered in the
  workflow's `dispatch` and in the batch loop) and return `ImagesResult`: the text, then image blocks. The
  structured content still carries `{"result": text}`, and `_app` keeps the pictures when a result filter turns
  the text into a plain string. A step that did not ask for inline (artifact, path, base64, or an inline copy that
  did not fit and became a link) adds nothing.
- Bound: 4 pictures and 2,000,000 base64 characters per reply. A client puts every image of a reply in front of
  the model, and a run of 121 screenshot steps would hand it 121. One picture may be 1.4 MB of base64
  (`INLINE_IMAGE_B64_LIMIT`), so a second large one still fits and four small crops are never cut by size. The
  first pictures win; the rest are named by path, in the JSON key `inline_images` (`attached`, `not_attached`,
  `note`) for workflow_run and in a last `inline pictures:` line for batch_actions. A run that fails or pauses
  still brings the pictures it took. A paused batch's text is bounded to 1 KB, so it carries no such line.
- A data: URL holding a raw `#` is cut there: Chrome reads the rest as the fragment (`<style>a{color:#000}`
  lost the whole page after `color:`). `navigate`, `tab_new` (so `navigate_and_snapshot` and the batch and
  workflow forms) and, in `_app`, `browser_launch` and `spawn_browser` add a WARNING line with the number of
  characters after the `#` and the `%23` fix (`helpers.data_url_fragment_note`). The URL is never changed: a `#`
  can be meant as a fragment, and an opt-in encoding argument would only repeat what writing `%23` does.

## repeat_until and a scaled region

- A `workflow_run` `repeat_until` loop that reaches `max_iterations` or `max_seconds` before its condition holds
  is a failed step ("the condition was never met"), not a finished loop: a loop that ran 100 rounds and gave up
  must not read as one that got there. Its entry says `rounds`, `repeat_until` (the reason) and `ms`. The step's own
  `"bound_ok": true` ("for 60 s, or until ...") makes it ok; the reason and a note stay in the entry. A bound
  outside the range (1000 rounds, 300 s) is refused, never clamped, because a clamped loop would report a limit
  the caller did not set. The time limit is tested between rounds: one round is never cut off, since cutting a
  tool call in half would leave the page in a state no result describes. An inner step that failed is counted
  once (its own entry); the loop entry is marked `inner` and stays out of `failed_paths`. The condition is
  `workflow.condition`, the function `if` uses: do not write a second evaluator.
- `screenshot(scale=)` applies to a region only and is refused without one (a silently ignored option is a lie).
  The result names the scale and the output size, and says when `max_dimension` shrank the enlarged capture.
  The bounds (0.1 to 4) are `image_output.check_scale`, shared with `screenshot_element`.

## workflow_run values and click gaps

- Text that is not JSON is saved as the tool returned it, spaces at either end included. It used to be stripped:
  a typing test's chunk `"word1 word2 "` from `evaluate` was typed without its last space, so the next chunk was
  glued to the word before it and every word after shifted. JSON and bare scalars are still read after a strip.
- `step_value` turns a tool's bare scalar text into a number only when it round-trips (`_plain_scalar`: no leading or
  trailing zeros, no exponent, within 2^53). `"1"` from `wait_for_function` is 1; a 20-digit id stays the string the
  tool returned, because Python's int kept it exact in `vars` but JavaScript-side callers read it as a double. Objects
  and arrays are parsed as before (`${p.x}`). A number that reaches a text parameter through `${name}` is passed as its
  digits (`workflow.coerce_to_schema`, applied in `workflow_run`'s dispatch from the advertised schema): `type_text`
  failed on an int.
- `output="failures"` on a run that did not fail returns `saved` (the save_as values, 2000 characters each and 10000
  together, a cut one is `{"cut": true, "characters": n, "head": ...}`) and `last_result`. It returned nothing, and the
  score read last in the page was lost.
- Chrome delivers every `Input.dispatchMouseEvent` pair, also 4 ms apart (50 clicks at four gaps, 50 of 50 with all five
  events each time). A page that ignores input while a tile flips drops them (a 8 ms busy window took 21 of 66 at 4 ms
  apart, 66 of 66 at 50 ms apart): that is the page. `min_gap_ms` on `workflow_run` and `batch_actions` (0 to 5000)
  spaces the steps and the workflow result says how long it waited. A gap alone is not enough when the page ignores
  input after its own animation: on Human Benchmark's Visual Memory (about 100 ms after the tiles turn, tester's run on
  0.41.0) no gap stalled at level 9, `min_gap_ms=50` at level 11 (its first click was ignored), and a 300 ms sleep step
  before the first click passed levels 1 to 16 (168 clicks). So the docstring names the pause before the first click
  and no gap that "lost none".

## workflow_run: bounds, failures, keys and press_key in loops

- `continue_on_error` is `run.forgiving`, a count of the enclosing steps that carry it, not a check in one place.
  It used to cover only a tool step whose text began `Error:`: an unknown tool, a `${p.bbox.x}` that could not be
  read, a raised dispatch error, a bad condition or an inner step of a block stopped the whole run. Every failure
  under it is now a counted, `ignored` entry with its message, also inside a foreach, repeat_until or if that
  carries the flag (the flag on a block covers its inner steps, and a loop goes on to its next round). A pause or the
  step limit is never ignorable.
- Step keys are checked before the run (`check_step_keys`, `STEP_KEYS`): `on_error`, `max_rounds` and `timeout_ms`
  on a repeat_until were read as nothing, and the loop ran with its defaults. Add a key a step reads to `STEP_KEYS`
  in the same change, or the run refuses it.
- repeat_until's time bound is `max_seconds`, default 60, at most 600 (it was 300; one song in neal.fun's Din Don
  Dan takes about 150 s). A bound that ended the loop names itself: `time limit (max_seconds 60, at most 600)`.
- `${rows[${i}].x}`: one level of `${name}` inside brackets, holding a whole number, is read as data
  (`workflow._resolve_indexes`). It used to leave the text `${rows[0].x}` unresolved and pass it on. Any deeper
  nesting is an error naming the supported form.
- A condition error carries a working example (`{"value": "${n}", "gte": 3}`) and the operator list; `{"js": ...}`
  is not a condition and the message says to save a value and test it.
- `press_key` verifies by watching the page for `settle_ms` (1000). Measured on a local page, headless, 10 presses:
  100 to 110 ms where the DOM reacts, 1040 to 1060 ms where nothing changes the DOM (a canvas game), 2 to 3 ms with
  `verify=False`. Inside a `repeat_until` body `workflow_run` sends `verify=False` unless the step names `verify`, and
  appends `; not verified: inside repeat_until (verify=True checks it)` to the result, so a reader is never told a
  key had an effect it was not checked for. Outside a repeat_until (a plain step, a foreach) nothing changes.
  `wait_and_click` is handled the same way (`workflow.LOOP_UNVERIFIED_TOOLS`): its default check costs about 90 to
  110 ms a click (measured 110 ms outside a loop, 2 ms inside one without the check, headless, a button that
  changes its label), and a loop of clicks follows a game in real time. Any other tool is not touched: a loop of
  `click`s keeps its own checks.
- Outside a `repeat_until` the check stays on, and its cost stays visible: a run with at least 5 checked
  `press_key`/`wait_and_click` calls taking 2 s together carries `timing_hint`, naming the count and the time
  (#51: a `foreach` of key presses waited about 1 s a key without a word). A loop stopped by a bound names
  both bounds and their most (1000 rounds, 600 s): a worker that thought 100 was the cap stacked seven loops.

## click_text and a match nodriver cannot read

- `tab.find` raised "'NoneType' object has no attribute 'text_all'" for the whole call when one of its matches
  had no parent in nodriver's tree (text inside a nested iframe: an iframe whose srcdoc holds another iframe;
  also a node a re-render removed between the search and the read). `click_text` catches that, goes on to its
  scan for a reachable twin, and says in the result that the page search could not read one of its matches. With
  no twin the error says a match went away or cannot be read and that nothing was pressed. It never reads as
  "no element with text" because an element did match.
- `paste_text(method="drop", replace=True)` empties the editor first through `_clear_editor` (real select-all and
  Backspace, read back; the same as `fill`), then drops. It never touches the system clipboard. When it cannot
  empty the editor nothing is dropped and the error says the editor may be partly emptied; any error after the
  emptying says it was emptied. A drop result says a page that listens only for paste events does not see it.

## Reading text from several frames (`vision_ocr(frames=N)`)

- Text that wobbles or turns in 3D was misread from one screenshot ("wwugyq" for WVUGYQ; "1FLA9N" for IFVA6N on five
  reads). `vision_ocr(frames=N, interval_ms, region)` takes N frames (2 to 9, one provider call each, three in flight)
  through `visual.FrameSource` and combines the reads in `ocr_vote.py`, with no model in the combination. A contact
  sheet in one call was not shipped: it cannot say which frame disagreed, its cells shrink the text, and the
  stub provider cannot measure a model's accuracy either way, so there was no measurement to prefer it by.
- The vote is per character position, case sensitive, among the reads of the most common length; a read of another
  length is listed, not mixed in. A vote of reads is not a check against the page: when a wrong letter wins in every
  frame nothing shows it, and the result says so whenever the reads differ.
- A failed read is listed with its error and the text is from the others; all failing is an error. Frames that are the
  same picture (under 0.2% of pixels moved) are read once and the result says so; a region of one flat colour is never
  sent to the provider (`provider_calls: 0`). A model answer of NO TEXT is outvoted, not voted as a string.
- A slow provider (neal.fun, 3D canvas: 7 frames took over 120 s, 3 reads timed out) is bounded per read: `read_timeout_s`
  (2 to 60, default 25) wraps each read in `asyncio.wait_for`, since httpx's own timeout only bounds each wait for bytes.
  Frames are captured first, then read three at a time, so the reads take at most ceil(frames / 3) x read_timeout_s. A
  timed-out read is an error entry, not a vote, and the result starts with `provider_timeouts: "provider timed out on N
  of M reads"`; all timing out is an error that says so. The single-screenshot path (frames=1, no region) keeps 60 s.

## Media that did not load (`media_probe.py`)

- A video or audio file behind Cloudflare can be answered with a challenge (403, `cf-mitigated: challenge`, "Just a
  moment") until its URL is opened once in a tab; the page only stalls. `describe_page` (`media_failed`, `media_note`)
  and `navigate` (a `MEDIA:` line) name it. One evaluate lists elements with error code 4, network state 3, or
  (describe_page only) ready state 0 after 5 s; a page with no media pays only that. For at most three URLs a one-byte
  ranged GET from the page (its cookies) shows what the element got. A probe the page cannot make (CORS) says "not
  measured", never "no challenge"; a failure with a plain 404 is listed and not called a challenge. `navigate` looks
  once, right after load, so an element that fails later is seen by `describe_page`. URLs go through `mask_url`.

## screenshot(region="changed" / "content" / "mark")

- The baseline is the last picture the tab returned, kept as the encoded bytes the capture already made (decoded only when
  a comparison runs), so a plain screenshot pays one viewport measurement (no difference measurable: 3.7 ms against 5.2 ms
  median for a region shot, headless). It is dropped by a full-page shot and when the tab closes (`_clear_tab_scoped_state`).
  After a changed shot it is the whole compared area as of that call; after "no change" it is kept, so the age keeps counting.
- A region screenshot as baseline compares that region only. The result says "Only the baseline's area ... was compared":
  "no change" there is not "no change on the screen". `region="mark"` is how to record the whole viewport.
- A JPEG baseline differs from a lossless capture by up to 130 of 255 at sharp edges (415 pixels over 48 on a text page at
  q80), so the comparison would read every glyph as changed. Chrome's JPEG and OpenCV's give identical pixels at the same
  quality (max diff 0 at 60, 80, 90), so the capture is put through the baseline's quality first. A screencast frame is a
  JPEG too: `screenshot_burst` takes one lossless capture of its region at the end instead of keeping the last frame.
- Scroll, viewport size and device pixel ratio are checked before pixels: a scrolled page reads as changed everywhere, so the
  answer is the whole viewport with the reason, not a diff. Comparing by page coordinates was not done: fixed headers and
  sticky bars would read as changes.
- A change smaller than 40 CSS px squared (a caret is 18 to 36) is ignored but counted in the sentence; changed pixels within
  12 CSS px of each other are one group, so the letters of one word are not each judged alone. Several groups: one box around
  all, each of the largest listed, since one picture was asked for.
- The size of a group is weighted by how much of each pixel changed (diff over the group's 90th percentile, at most 1). Counted
  pixel by pixel, a 2x18 CSS px caret at emulate_device("iphone-15") (page scale 0.4, 1.2 image px per CSS px) was 69 pixels
  against a limit of 58, because Chrome draws it 3x23 with anti-aliased edges, and it was a real change whenever the baseline
  and the later shot caught it in different blink states (about half the runs; it looked like load, and like a wrong page
  scale: the scale was 0.401 in every run, measured, and the box and the caret showed up in one crop). Weighted it is 52.
- `scale=` is honoured by capturing the compared area at the baseline's own scale and cropping; if `scale` differs from it the
  crop box is captured again at `scale`.

## workflow_status, run ids and cancellation

- Measured on stdio and `--http` (Chrome 159, mcp 1.27): a tool call is answered while `workflow_run` is in flight
  (`server_status` 0.28 s, `get_url` 0.06 s, `workflow_status` 40 to 60 ms over HTTP), each request has its own task. So
  `workflow_status` is a tool and no progress file is kept; a file would be a second record that can disagree.
- A client's `notifications/cancelled` used to be a lie: the client heard "Request cancelled" at once, but
  `_app._run_unless_a_dialog_blocks` and `server._dispatch_input` wait with `asyncio.wait`, which on cancellation
  leaves the awaited task running. A cancelled `workflow_run` went on through every remaining step (a 30 s sleep ran its
  30 s, then the steps after it), and a cancelled 20 s drag went on to its end. Both now stop what they wait for:
  the tool's task is cancelled, and a gesture is marked stopped (its next move sees it and its own `finally` lets go of
  the button; a press blocked on mousedown is never cancelled outright, see the dialog stop in `_dispatch_input`).
  `test_workflow_status_e2e.py` fails when either goes back (mutation-checked).
- Cancelling lets go of nothing held: a key from `key_down` stays down and `workflow_status` reports it live in `held`
  (the active tab only; another tab's keys are not read, and it says so when no browser is up). A run's `vars` are lost
  on a cancel, so the status says to resume from `cut_off_step` with the caller's own vars. The step cut off may already
  have acted: the status says it is not known, never that it did not.
- A run's `state` is one of running, finished, failed, paused, stopped, cancelled, errored; `stopped` is
  `workflow_status(stop=True)` or the step limit. A stop is checked before each tool step: a long `sleep` or wait in
  flight runs to its end, and the reply says only that the stop was asked for. The run's own result then carries
  `stopped_by: "stop_requested"`, `failed_at`, `resume_with` and the whole vars, like the step limit.
- Cost: the record is one attribute store before a step and one short slice after it, 1.1 us a step measured over 1500
  steps (`test_the_record_costs_next_to_nothing_per_step`). Last result lines are cut at 200 characters and say so.

## app_state

- It reports what it found and what it could not: no framework is `found: false` with the reason, never an empty
  success, and the text says it is not proof that nothing is there. Angular, Svelte and Preact markers are named, not read.
- Reading is read-only by construction: a getter is shown as `[getter, not called]` (Vue 2's own reactive accessors and
  Vue 3 refs are the exceptions, read from the raw target), a computed ref as `[computed, not evaluated]`
  (`window.computedRuns` stays 0 in the test). A hook is never called and no setter is touched.
- Credentials are hidden by the key names on the way to a value (`helpers.mask_json_value`), the same rule as the capture
  tools, also in the overview's previews; a React hook array holds no key names, so a secret there is found only by the
  names around it (`auth`, `token`). `reveal_values` is shared with the capture tools. A credential under an
  innocent name is not recognized: said in the docstring.

## wait_for_pixel and workflow_run, after the neal.fun runs (18 Dec 2026)

- A miss with `on_timeout="result"` is `{met: false, timed_out: true, most_seen, waited_ms, ...}`, a success of the call that says nothing
  was found; the default stays an error string. A workflow `if` on `${g.met}` needs the result form.
- `waited_ms` is until the condition was found, never including a press after it. When it is over `timeout_ms` the reply says by how
  much and that opening the source counts. `answered_from` says whether the frame was held or waited for.
- A frame dropped for its size is counted in the reply, never silently skipped; a search at CSS resolution says so in `notes`.
- `workflow_run` refuses a bad literal step before step 1 and names every one; `${...}` steps are checked by name only.

## scroll, clicks by coordinates, region="changed" and workflow reports (second neal.fun round, 18 Dec 2026)

- A wheel that moves nothing is not "did not move" alone. When the window is not at that end, `scroll` reads, at the wheel point
  (the viewport centre, the same point `_SCROLL_STATE_JS` describes; instant mode used a fixed 500,400 before): the element there, whether
  html or body has `overflow-y: hidden/clip` (a wheel cannot move it, `scrollTo` can), the non-passive wheel listeners on the pointer's
  chain, the document and the window (`DOMDebugger.getEventListeners`; it proves the listener exists, never that it calls
  `preventDefault`, and the text says so), and the scrollable element (nearest ancestor, else the largest on the page) with a selector and
  an `evaluate(...scrollBy)` call. A synthetic wheel event to test the cancel was rejected: it runs the page's handlers (a map zooms).
- Scroll position per tab lives in `scroll_track.py`: `scroll`, `scroll_to`, a `screenshot` and an `evaluate` whose text scrolls record it, a
  navigation drops it (`performance.timeOrigin` changed), and `mouse_click_xy` reads it only for a tracked tab and says once when it
  moved (L46: 1113.5 to 807 between calls, eight clicks seven rows high). Other coordinate tools do not read it yet.
- The animation note reads the element that was pressed, not the point again (`_animations_at(pressed=True)`): a refused button that
  takes no pointer while it shakes gave the point to its parent, and `mouse_click_xy` named the shake 0 of 4 times. The element is kept
  as a `WeakRef` in the isolated world, never in the page's own. `click_text`'s own search has no element handle and uses the same read.
- A drag that began beside a canvas and crossed it is said even when the page "changed": one `cursor` style on the canvas is a change.
- `scroll` re-reads once after the diagnosis: a page that handles the wheel 600 ms late moved during it, and the report then waits for the
  position to hold and says it moved late. A move after the report is only caught by the next click's note.
- `screenshot(region="changed")`: `within` and `ignore_iframes` are said in the result (the box looked at, how many iframe boxes were left
  out), `ignore_iframes` leaves out cross-origin iframes only (a same-origin iframe is compared), and a group dropped for the minimum area is
  listed with its box. Both refuse any other region mode.
- `workflow_run`: `fields=[...]` on a tool step stores and reports only the dotted paths, names the size before and the paths the result
  did not have; a text result is kept whole and says so. A finished run's vars are capped at `REPORT_MAX_CHARS`: collected lists go to
  a private file first, then the largest values become `{cut, variable, characters, head, note}` and `vars_cut` lists them. A run that
  needs resume is never cut. The pre-run check also checks literal values against the advertised schema (`_app.invalid_values_error`):
  Literal or enum, and type, lax as FastMCP is (a numeric text for an integer, yes/no words for a boolean, a number for a text
  parameter, text for a list or object). Required keys, ranges and nested objects are not checked.

## wait_for_pixel stream mode (`duration_ms`, third neal.fun round, 18 Dec 2026)

- A stream press is never "verified": the row says `effect_checked: false`, and the page's own score is the check. A press that did not
  go out has `sent: false` and a reason (Take over, a dialog, a key already held, the stream ended first); `presses_failed` counts them
  and an edge on a box with no action is counted and marked "only counted".
- A press log is not a list of notes. A note that came and went between two frames judged is not in it, so the reply says the longest gap
  between frames and, with `note_dwell_ms`, how many gaps were longer than a note stays and names the loss ("never seen"). Without
  `note_dwell_ms` it says that a still screen sends no frames, so a gap is not itself a stall. Each row carries `gap_before_ms`: a press
  timed from a frame that came after a gap is late by up to that.
- The counts are exact (`edges`, `presses_sent`, `suppressed_by_cooldown`); only the row list is cut (1000 rows).
- A stream lifts only the keys it put down: a hold on a key already down (`key_down`) released that key at the end. A hold cut
  off by the end says `released_by: "stream_end"` and stays a sent press. Take over is looked for every 0.1 s whether or not
  frames arrive; the check was once reset by every loop turn, so a moving screen never ran it.
- A page that stalls its own screencast (display toggled on many elements, a layer created per note) showed gaps of about 205 ms on a
  60 Hz animation and read as a bad hit rate: look at `frames.longest_gaps` before blaming the loop.

## A target its scrolling box does not show

- A hit test that finds an ancestor on top is accepted (a label around a hidden input), except when a box between the
  two cuts the point off (`cut_off_by` in `_CLICK_PROBE_JS`): a button scrolled out of an `overflow: auto` list was
  "clicked" on `body` behind the list. Such a target is scrolled to first, and refused when that does not show it.
- `click_text` and `click_role` look again (up to three times) when the page redrew the element before the press.

## Shorter replies without losing a fact

- `_app.without_indentation` puts an indented JSON reply on one line at the boundary, so tools keep `indent=2` and tests
  that call them directly see it. What a page or a file holds (`_TEXT_AS_IT_IS`) is never touched, and neither is
  text that does not parse as JSON. A new tool that returns page text as it is goes into that set.
- A click that changes the page takes about 205 ms (headless, a local page, 22 Dec 2026). One that changes nothing takes
  about 650 ms, because "NO page change" waits its whole 450 ms window: do not shorten it to make clicks faster.
- `screenshot(region="changed")` leaves out a strip of at most 8 CSS px on the right or bottom edge with nothing changed
  beside it, and says so: an overlay scrollbar fades out about a second after a load or scroll, and a capture without
  nodriver's 1 s sleep catches it (an emulated phone read as changed over its whole height).

## A browser that is gone, a download, a loop that slowed (neal.fun, 23 Dec 2026)

- `BrowserState.not_running()` is the one text for "no browser": it names when and how the browser was closed when that is
  known. navigate, reload, the history and tab tools and the storage tools each had their own bare "not running", which
  hid that the person had closed the window. A new tool uses it, never a sentence of its own.
- `tab_new` on an address that downloads goes through `_explain_no_page`, as `navigate` does: it said "the page did not
  load" while a 7 MB file was saved. In a kept, visible profile the file is in Chrome's own download folder, and the reply says so.
- The shorter workflow reports list a step that succeeded when its text holds one of `workflow.CAUTION_MARKS`. Eight
  clicks on a page that had scrolled away read as eight clean clicks under `output="failures"`.
- `evaluate` records the scroll position when its code scrolls, as `scroll` does, so the next click by coordinates can
  say that the page scrolled on.
- `repeat_until` reports step times (`loop_timing.py`): a rhythm game's score fell from 90 to 79 percent on a busy
  computer, and only the page's own clock showed that the steps had become slower.
- A short workflow report must not count an action that did nothing as a plain ok: `no_page_change` counts them per tool
  and the first ones are shown (`workflow.NO_CHANGE_MARKS`). They have their own list: a loop of keys without a visible
  effect must not push out a scroll or animation warning. 25 "ok" drags that never landed cost a player a wrong theory.
- After a click on a disabled control the advice is `wait_for(selector="...:enabled")` (`server._way_out`), never a
  scroll, another point or a JS click: none of them presses it.
- A null is never written as the word "None" (`workflow.refuse_null`, `_takes_no_null`): `get_attribute` of a value a
  textarea does not have, then `fill(value="${txt}")`, was "2 ok, 0 failed" with `None` in the field.
- `smart_fill` brings a checkbox to the state asked for and never writes its value: it wrote "True" over "accepted".
- After a choice in a multiple select read `selectedOptions`: `value` is the first one only, so every second choice was
  reported as "The page changed it back".
- `click_text` checks what the found element says (`_TEXT_MATCH_JS`): nodriver's find also matches attribute values, and
  "Login" pressed `div.login_logo`. An item cut off by the box it scrolls in counts as covered (`clipped`), because the
  hit test accepted that box's own container and the press landed below the list.
- Whether an auto-answered dialog belongs to this action is settled where it is told, against
  `helpers.ACTION_STARTED`, set per call and per workflow or batch step. The handler runs in another task and cannot know.
- A tool that acts by script arms the dialog watch first (`_app._ACTS_BY_SCRIPT`); presses arm it themselves. In a
  `tab_new` tab an alert opened by `select_option` could be neither named nor answered.
- `get_text` of a form field is what the field shows (a password only as its length); innerText of one is "".
- A cut result says that it was cut and by how much (`batch._shown`).
- A press or key can reach no page at all: a window of the browser itself (the leaked-password warning, also headless)
  takes it, CDP acknowledges it, and click said "NO page change", fill blamed an input mask. `input_reach.py` counts
  trusted events in the isolated world and only a zero from the same document is an error ("NOT clicked", "NOT typed").
  Unknown stays silent: no isolated world, a point on an iframe, an element of another target, a player's own controls
  (they swallow the whole press, only the moves reach the page) and a key while a field's picker may be open. A test makes the state
  with `Input.setIgnoreInputEvents`. A new input tool with a before-fingerprint sets `before["reach"]`.
- `_page_sig` also reads open shadow roots (300,000 characters at most) and the value of every field: a "+" beside a
  number field and a star rating in a shadow root read as "NO page change". A change within 1 s of the load event is
  reported with "may be the page's own doing": a dead button read as one that works while a page was finishing.
- `press_key` names a tab it opened (`pages=True`), as click does.
- `evaluate` adds a reminder of `click` after an expression that pressed by script and gave no value (`PRESS_HINT`), to a
  direct call only: with a value, or in a workflow step, the text is data somebody parses.
- Clipping is judged per axis: `overflow-x: hidden` with `overflow-y: auto` is a list that scrolls down, and `click_text`
  called its lower items unreachable. Its own `scrollIntoView` is `behavior: 'instant'`, since a page's
  `scroll-behavior: smooth` leaves the item off screen while it is measured.
- `scroll(ref= / selector=)` that stops before the end and short of the pixels asked says ONLY how many. A scroller's
  height is compared as growth only while the window stood still: after it moved, another scroller is under the pointer.
- `click_text` never presses a container for a text that is in an item scrolled out of it, nor a `<select>` for one of its
  options: the middle of either is another item, and a non-exact search pressed Item3 for Item33. The search also returns
  the `<span>` inside Chrome's own shadow tree of an `<option>`; that is no match, the option is. An option of a closed
  dropdown has no box, and the refusal names `select_option`.
- `_click_change` says when a click wrote a form field besides moving the focus (a spinner), that an option is selected,
  and "only element attributes" when text, structure and form state are the same: an item that snapped back after a drag
  leaves an empty `style` behind, which read as "page changed (nodes 9→9)".
