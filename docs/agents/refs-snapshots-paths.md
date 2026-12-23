# Refs, snapshots and paths

Part of the agent guide: [AGENTS.md](../../AGENTS.md) says when to read this. Its rules bind like the rest of the guide. Add what you learn about this topic here, not to AGENTS.md.

- Nothing is written to the page. The snapshot runs in an isolated world and returns element handles, which `refs.py`
  maps to `backendNodeId` on the server. Any `MutationObserver` sees a `data-mcp-ref` attribute or a `flash()` dot, so
  do not reintroduce a marker to find an element again: hold a handle (`evaluate_parts`, `active_element`).
- A cross-origin iframe is its own CDP target even with nodriver's site-isolation flag, absent from the parent's
  `Page.getFrameTree`. Its quads are local to its own viewport; `RefElement.get_position` adds the owner `<iframe>`'s
  content box. The frame's own hit test cannot see an overlay the parent draws, which is what `outer_blocker` is for.
- `DOM.describeNode` keeps answering for a node from a previous document; staleness is proved by `DOM.resolveNode` plus
  `isConnected`, as `resolve_ref` does.
- Set attributes on a nodriver `Element` only with a leading underscore: `Element.__setattr__` silently forwards any
  other name to the HTML attributes, so `el.foo = x` reads back as `None`.
- A field carries its label as `label="..."` (aria-labelledby, then `<label for>` or a wrapping label, read without the
  text of the field it wraps). In `interactive_compact` and `viewport` the label's own row is left out and counted, but
  only when its field has a row in the same snapshot: a label for a hidden input, as styled checkboxes have, is the
  thing to click and keeps its row. `full` keeps every label row; `fast` is unchanged. A form of 158 elements went from
  2,689 tokens to 2,188, and the default 100-element cap no longer cuts off its submit button.
- `delta=True` marks elements added or changed since the tab's previous snapshot with `*`. The fingerprint deliberately
  EXCLUDES the ref: refs are regenerated every snapshot, so including them would mark everything changed, every time.
- `changes_only=True` compares with the tab's last full or changes listing of the same filters (`_SNAPSHOT_CACHE`
  scope entry: rows, idents, text lines). The same element keeps its ref: identity is (connection, frame, loader id,
  backend node id), so a reloaded frame or document never inherits one, and a re-rendered node is gone plus added.
  New refs are numbered past the tab's highest ever (`refs._REF_NEXT`), so a number never names two elements between
  two default snapshots; the map then has gaps. A default call after such a walk must not answer "unchanged; details
  omitted" (`renumbered`): it renumbers e0.. and the caller's refs would name other elements.
- A select's and a textarea's current value are not in their row (innerText is the options or the default text);
  the script reads them into `_v`, with `_x/_ck/_se/_pr/_in` for the ARIA states, for the comparison only. A
  password is its length. New page text is innerText lines (text node by text node on a page with masks, skipping
  masked parts); masks are applied to whole lines before the lines are compared or cut.
- An unchanged `diff_from_last` result keeps the measured element count and says `unchanged; details omitted`:
  `Interactive elements (0)` read as "this page has no interactive elements".
- A quiet DOM is not a rendered page: a single-page app whose bundle has not run yet is stable and empty, and
  `describe_page(wait_stable=True)` answered `stable` with no headings, fields or actions on a real shop. An empty
  summary reads the body text and says `nothing is rendered yet`; a snapshot that matched nothing says so and names
  `wait_for`. A frame walked with no match is listed under `Frames with nothing readable` (a hosted card field keeps its
  input in a closed shadow root, and `Frames: 7 measured` read as seven empty frames). The frames line shows the host
  and the last path part (`_frame_hint`), since one widget's frames differ only at the end.
- Closed shadow roots are read through CDP, since no script can enter one: card fields in closed roots inside
  cross-origin frames were missing from the snapshot, and filling them by position sent three clicks into a `<div>`
  after a layout shift. `refs._hand_over_closed_roots` runs `DOM.describeNode(depth=-1, pierce=True)` on the frame's
  document and resolves each `closed` root (never `user-agent`: every `<input>` has one) into the frame's isolated
  world, in that world's own `__mcpClosedRoots` Map (host to root), which the walker's `shadowOf` reads; the page sees
  nothing. Only documents of at most `MCP_STEALTH_CLOSED_PROBE_MAX_NODES` (5000) elements are read whole, so a large
  page pays one count. Child frames' documents are not followed (`content_document`); they are walked on their own. A
  probe that fails leaves the walk as before. The report says `Closed shadow roots: N read`. A `container_selector`
  applies in every frame, so `main` on a checkout hides the card frames' fields: that is the selector's meaning, not a
  bug. The `Container:` line names the frames it matched nothing in (`scope_matched` per frame): "Frames: 7 measured"
  with no card field listed read as seven empty frames, and an agent spent a call finding out why.
- `get_text` reads a frame only when its document is rendered (`body.getClientRects()`): the innerText of an unrendered
  document (a `display:none` iframe) is its textContent, and Google Pay's hidden payframe read as a page of minified JS.
  Such frames are named on one line; `raw=True` is textContent on purpose and reads them.
- `fill` reads the field back. A value that differs only by separators (spaces, `/`, `.`, `-`, parentheses; never a
  newline or tab) is `filled; the page formatted it as '...'`: a card mask turned 16 digits into `4111 1111 1111 1111`
  and the expiry into `12/30`, and an error there made a working checkout look failed. Any character dropped or changed
  (maxlength, a rejected key) is still an error; a password field shows only its length.
- A frame URL inside a sentence goes through `helpers.short_url` (`frame_evaluate`, `wait_for(frame_url=)`,
  `mouse_click_xy`): a payment frame's URL runs past a thousand characters and was printed whole on every call.
- A window size passed to `browser_launch` wins over the saved placement, whose position is still restored
  (`_restore_window_bounds(size=)`, `_DEFAULT_WINDOW`); the saved 1280x800 used to undo an asked-for 1400x950.
- Parent-directory confinement checks are not atomic against a local link replacement between validation and use; download publication applies descriptor/inode checks, while broader managed-path helpers retain this same documented check-to-use boundary.
- Every managed output path goes through `confined_output_path` / `_direct_child`: `..` once passed the identity regex,
  so `clone_chrome_profile(target_instance_id="..", overwrite=True)` resolved to `~/.mcp-stealth` and would have deleted
  every profile, screenshot and identity in it.
- The input to `inspect_image` is confined too. Only an explicit URL may resolve to a managed local file; a selector or an automatically chosen image may not name any local file.
- Rows that print the same carry `in="..."` (at most 40 characters), and only those rows. Two `Pay 390 USD` buttons and
  two `Card CVC` fields in different card frames were one row printed twice, so agents took screenshots and ran
  `evaluate` to learn which was which. The script measures for every row the nearest named region (aria-label,
  aria-labelledby, fieldset legend, on form, dialog, group, section and the like) and the nearest visible heading
  before it in document order; a row in a frame also takes those of its owner `<iframe>` in the parent
  (`SnapshotWalk.frame_where`, inherited by nested frames). `snapshot._duplicate_context` picks, per group of identical
  rows (everything printed but the ref and the frame), the first kind that tells all of them apart, else the one that
  tells most apart, and never invents a difference: rows still alike (same frame, same hint) get no `in=` and one
  `Identical rows: e3, e7 ...` line says so. The `_ca/_ch/_fca/_fch` keys are not part of `element_fingerprint`, so a
  heading change alone does not mark a row changed. A page without twins prints byte for byte what it did.
- The ARIA widget roles `option, listbox, combobox, switch, searchbox, spinbutton, slider, treeitem, menuitemcheckbox,
  menuitemradio` are in `SNAPSHOT_SELECTORS_FULL` and `INTERACTIVE_ROLES` (not in the fast selector). `gridcell` is not:
  every table cell would become a row.
- A custom list with no ARIA (a country field: `<input>` plus absolutely positioned `<div>`s with `cursor:pointer`) is
  listed as `[div] role=option? "United Kingdom"`, the `?` meaning the role was guessed, and the report says `Inferred: N
  row(s)`. The guess needs all of: a text field with the focus (or `aria-expanded="true"`, or one named by
  `aria-controls`), a box that is `position:absolute|fixed`, rendered, within 40 px below or above the field and over
  its width, and rows inside it that show the pointer cursor with no interactive element inside and no row already
  listed by the selectors. A page with pointer cards and no such field and box gets nothing (`cards.html` in
  `tests/test_snapshot_context.py`). At most 60 rows; the rest are counted under `excluded.inferred_cap` and named in
  `Excluded:`, so measured = eligible + excluded still holds. The rows are counted in matched, measured, eligible and
  returned like any other, honour `role=`, `name_contains`, `viewport_only` and the `max_elements` budget, and are
  not looked for in `mode="fast"`. Known limits: a list whose rows show no pointer cursor is not seen, and in a long
  scrolled list the first 60 in document order are listed, clipped ones included.
- `fill` into a rich editor (`restrictions.editor`: contenteditable, not an input or textarea) goes through
  `_clear_editor`, not `clear_input` (it writes a `value` property no editor reads, and ProseMirror then appended:
  "Pass!Pass!997"). It focuses the editing host (the topmost contenteditable ancestor), presses select-all as a real
  key (Meta+A on macOS with the `selectAll` command, Control+A elsewhere), then Backspace, and reads the text. A page
  that takes the select-all key for itself gets the selection put over the host by script and Backspace again; if text
  is still left, `fill` errors and types nothing. Measured on macOS Chrome only: Meta+A with `commands=["selectAll"]`
  selects, and the editor's own `beforeinput` handler gets trusted `deleteContentBackward` and `insertText`. Linux and
  Windows rely on Control+A being Chrome's own key binding there; the script fallback covers a miss. Tested on
  `tests/fixtures/fill_kinds.html` (an editor that cancels `beforeinput` and renders from its model) and once by hand
  on neal.fun's TipTap.
- An editor re-renders its paragraphs, so a ref to a `<p>` is detached after the first key. `fill_kinds.READ_JS` reads
  the editing host that holds the focus then, and a read that returns nothing says `not verified` instead of `filled`.
- Input types color, date, time, datetime-local, month, week and range never get a click (it opens the OS picker,
  unreachable by CDP). `_fill_special` validates in Python (`fill_kinds.validate`), sets through
  `HTMLInputElement.prototype`'s own value setter in the isolated world (a framework's per-element value tracker does
  not see it, so React reports the change), dispatches `input` and `change` (untrusted: the result says so and that no
  picker was used), waits 100 ms for a framework that puts its value back, and reads `value` again. A canonical
  difference (color case, `10:30:00` stored as `10:30`, `50.0` as `50`) is not a difference; a range clamped to
  min, max or step is an error that names what the page holds. An empty value clears a date, time, datetime-local,
  month or week, and is refused for color and range, which always hold one.
- Lengths: `fill` names a value's UTF-16 code units and grapheme count (`Intl.Segmenter` in the isolated world) when
  the text is not plain (`fill_kinds.is_plain`: astral characters, joiners, variation selectors, combining marks), and
  not otherwise. The Password Game counts graphemes; the "20-char" the tool printed was code points.

- Elements with no role and no tabindex that a person would click (a checkbox drawn as a `<div>`, the tiles of an image
  grid) are listed as `[div] role=clickable? "..." at=x,y`, through the same `consider(el, inferred)` path as the guessed
  options (`inferred` is `'option'` or `'clickable'`), with their own cap of 60 (`excluded.clickable_cap`), count
  (`inferred_click`) and report line. Found by `clickableRows()` in the snapshot script, which walks the DOM once with
  `getComputedStyle` (not in `mode="fast"`): an element is a candidate when it shows the pointer cursor and its parent
  does not, or has an `onclick` attribute or property. Not a candidate: anything inside a button, link, label, field or
  ARIA widget (`CLICK_OWNER`), something already listed, a box under 8 px or over 40% of the viewport, one that holds
  interactive elements (`ROW_INNER`), or one with three or more alike visible pointer children (a grid wrapper that
  inherited `cursor:pointer`). The scan goes on inside a rejected box, so 16 tiles are 16 rows and never their wrapper;
  an accepted one is not entered, so nested pointer children add no rows. In-viewport candidates come first when the
  cap bites; at most 500 candidates and 40000 elements are looked at (`click_scan_cut` says so). `at=` is the middle in
  the frame's own viewport: it tells tiles apart (so identical tiles are not called `Identical rows`) and is not part of
  the row's identity or `element_fingerprint`. A name comes from the element's text, else a descendant `img[alt]` or
  `[aria-label]`. Limits: a handler added with `addEventListener` on an element with the default cursor is not seen.
  `DOMDebugger.getEventListeners` was measured (60 elements: 20 ms concurrent, 63 ms one after another, two CDP calls
  each) and left out: it cannot find such elements without asking about every node, and it only confirms the ones the
  cursor already found. Cost on a 6,900-node page with 600 pointer rows and 1,500 plain rows: the script 2.8 to 9.8 ms,
  `browser_snapshot` 16 to about 50 ms (the 60 refs to resolve), 229 to 4,231 characters. `role=clickable` filters them.
- Frames the walk leaves alone (`refs.collect_snapshot`): a frame that detached between being listed and being read
  (`frame_is_gone`: "No frame for given id found", a destroyed context, no CDP target) is counted once as
  `Frames gone: N`, never as `NOT measured`. A frame whose host is under an entry of `refs.AD_FRAME_HOSTS` (the one
  list), or that sits inside such a frame, is not walked and is one line, `Ad and tracker frames: N not walked (host n
  ...)`; an out-of-process one is judged from `Target.getTargets` before a connection is opened. Never an ad
  (`ad_frame_host` returns ""): a URL naming a captcha (recaptcha, hcaptcha, Turnstile, Arkose, GeeTest), a payment
  provider, `3ds`/`acs`/`checkout`/`payment`, a frame with no host (`about:blank`, `srcdoc`, `data:`), or one on the
  page's own site. The URL test comes first, so a 3-D Secure path on an ad host is still walked. Ad frames do not use
  up the 25-frame limit. A test that proves a frame is walked serves it on a mapped ad hostname with Chrome's
  `--host-resolver-rules` (`tests/test_snapshot_clickable_frames.py`); plain http only, since a preloaded HSTS name such
  as js.stripe.com is upgraded to https and fails.
- A managed output name may hold a subfolder (`screenshot(filename="sub/x.png")`): the tools that write a file call
  `confined_output_path(root, name, make_parents=True)`, which makes each missing level inside the root at mode 700 and
  refuses a level that is a link (even one pointing back inside the root) or a file. It is made, not refused, because
  an agent files shots by case and a raw Errno taught it nothing. `make_parents` is for the writer only; the default
  creates nothing. Internal callers (recording, body saver, registries) keep their own folder handling.
- `scroll` up or down never decides from the room beforehand and never skips the wheel: a feed loads more on a
  wheel at the end (a `wheel` listener fires where no `scroll` event can), so the wheel keeps going while the window
  position, the window's scrollable height or the scroller under the viewport centre changes. It stops once none
  changed for `SCROLL_SETTLE_S` (0.45 s; a loader answering 200 ms after the wheel is inside it), says why, and
  reports a grown height. A reading pause is skipped while nothing has moved. At the top, up 3000 px took 13.4 s of
  chunks to say "did not move"; it takes about 0.6 s now. Scrollers away from the viewport centre are not looked at.

- `app_state` (`app_state.py`, `tools/app_state.py`) runs one script in the PAGE's world on an element: the expando
  properties frameworks put on DOM nodes (`__reactFiber$<id>`, `__vueParentComponent`, `__vue__`) are invisible to an
  isolated world, and it leaves nothing behind. What each build keeps (measured on React 18.3.1 production, Vue 3.5.13
  production and development, Vue 2.7.16 production): React fibers on every build, with component names minified;
  a node's fiber can be the alternate of the committed one after an update, so the chain is rebuilt down from the
  root's `current`; Vue 3 production sets no `__vueParentComponent` and no `__vue_app__`, but the container keeps
  `_vnode`, whose component instances are matched to the element by `subTree.el`; a `<script setup>` component
  compiled for production has an empty `setupState`; Vue 2 sets `__vue__` in every build. Paths are
  `react:<n>.hooks[3].x`, `vue3:<n>.setup.x`, `vue2:store.state.x` (n: components up from the element, 0 nearest; a
  container element lists from the root down). Vendored test builds are in `tests/fixtures/vendor` (MIT, licences
  there).
- Page masks: `collect_snapshot` starts with `page_masks.snapshot_options`, the snapshot script skips masked elements (`maskedEl`), and `_walk_frame` skips boxed nodes before a ref is assigned, so a masked element never gets a ref. See `page-masks.md`.
- `screenshot(marks=True)` (`marks.py`) hands out refs without taking any away: it walks with `keep` set to the refs of the last
  snapshot and of earlier marks, and merges its refs into the tab's map. An ident is reused only while the map's ref still names
  the same backend node, since a later `browser_snapshot` numbers from e0 again. Boxes come from `DOM.getContentQuads` plus
  `frame_offset`; the script's own rectangle is in the frame's viewport. The element cap is applied after the region, or a region
  low on a dense page came back with no numbers. A label must not sit on a clickable element that got no number, or it reads
  as that one's: `draw` needs their boxes too. The script's own caps of 60 guessed rows (tiles that are plain divs) hid them, so
  they are lifted for marks, and when any box is still unknown (`blind`) every number stays inside its own element.
  Elements that only have a listener come from `DOMDebugger.getEventListeners` on the document (`refs._hand_over_listeners`,
  whole tree in one call: 1 to 11 ms on four real sites, 106 ms for 20,000 listeners). It answers only for an object of
  the page's own world; the isolated world's document gives an empty list, which would read as "none". An element with a
  listener is numbered only when nothing inside it is, so a list that handles its rows' clicks is not one big number.
  `draggable="true"` is numbered whatever it holds. The unmarked capture stays the baseline of `region="changed"`.
- Rows of a card list are told apart by the card's own heading (`cardHeading`): "the heading before the element" named the
  card above whenever a card's heading comes after its button.
- `* ` rows are counted against how often a row was there before (`new_rows`), not only looked up by fingerprint: a menu of
  35 rows without a word was "0 changed" because one such row existed. A select prints its choice (`chosen=`), and the
  choice is in its fingerprint, or "unchanged; details omitted" would hide a new one.
- Marks take a box from 5 px wide when it covers 100 px² (a "-" of 6.7 by 22 px got no number beside its "+"), and rows
  that jQuery UI or dnd-kit drags without the draggable attribute.
- A `<label>` whose checkbox, radio button or file field is hidden is a control of its own (`drawnField` in `snapshot.py`):
  listed with the field's `type=`, `checked` and `disabled`, found by `role="checkbox"`, and numbered by marks. A box
  nothing names prints `beside="..."`, the text around it when it is the only field there; never on a page with masks.
- `get_text` adds what visible text fields hold after the text, each named (`page_text.field_texts`): innerText leaves
  it out, so a page with 200 typed words read as empty. Never a password, not even its length, and nothing of a select
  (its options are in the text). `visible_text` itself stays without them: `wait_for(text=)`, `stop_when` and the
  asserts share it, and what the agent typed itself would answer them.
