# Page masks

The person marks parts of a site the agent must never read (a sidebar, an account balance, an ad column). The
server enforces it before a result reaches the agent. Code: `page_masks.py` (all of it), `tools/page_mask.py` (the one
tool), `settings.py` (`page_masks`, `add_page_mask`, `remove_page_mask`, the `masks` command), and one-line calls from
`_app.py`, `patches.py`, `visual.py`, `recording.py`, `refs.py`, `snapshot.py` and `tools/page.py`.
`page_mask_tools.py` classifies every tool (see the first rule below).
Tests: `tests/test_page_masks.py` (fast), `tests/test_page_masks_e2e.py` and `tests/test_page_masks_gaps_e2e.py` (real
Chrome, local pages only).

## Rules that must hold

- The agent adds and lists (`page_mask`), and never removes or weakens. Removal is `settings masks remove N` or editing
  the file. `tests/test_page_masks.py::test_no_tool_can_remove_a_mask` lists every caller of a settings writer in the
  package: only `tools/page_mask.py` may call `add_page_mask`. `add_page_mask` appends under the one-writer lock, refuses
  a broken list and a link at the path, and writes 0600.
- Fail closed. A mask entry that does not parse hides its whole site (or every site when it has none); an unreadable
  settings file hides every site. The environment (`MCP_STEALTH_PAGE_MASKS`) and the file are unioned.
- A selector mask that matches nothing on a matching page (`unresolved`) makes whole-page reads refuse and name the
  mask (`WHOLE_PAGE_READS`). Reads narrowed to a selector or a region that does not overlap a box still work.
- A page with no matching mask pays a URL match, and while any mask is configured one frame-tree plus target-list
  CDP round per tool call (`refresh_frames`, to find a masked site embedded in the page), nothing else: no evaluate.
  Measured (median of 8, headless, local page, before then after): `get_text` 5.2 to 6.3 ms with no mask configured,
  6.1 to 7.5 ms with a mask for another site, 7.6 to 9.9 ms on a masked page; `screenshot` 1.04 s in all of them, the
  same before and after.
- Pictures are masked at the CDP layer (`patches._patch_serial_captures`, around `Page.captureScreenshot`), so no tool
  can skip it; screencast frames in `ScreencastHub.on_frame` and `Recorder.on_frame` through
  `page_masks.screencast_data`. A frame with no recent look, or an incomplete one, is drawn wholly black.
- A box mask is a place in the viewport. A capture larger than the viewport (`full_page=True`, a clip taller than the
  viewport, `record_start(method="tab_capture")`) cannot honour it and is refused, not masked wrongly.
- Text: structural removal where the tool walks elements (snapshot `maskedEl`, `refs._walk_frame` boxed nodes,
  `element_mask` in the element tools), plus a net over every string result (`_app._page_mask_net` -> `redact`) that
  replaces known masked text with `[masked: label]`. Text-probe tools (`assert_text_present`, `search_page`, `wait_for`
  text and the like) refuse a probe that matches masked text, so they are not an oracle.
- Scripts and raw HTTP cannot be filtered: `evaluate`, `frame_evaluate`, `wait_for_function`, `inject_init_script`,
  `app_state` and `http_request`, `http_request_with_session`, `smart_fetch`, `scrape_markdown`, `session_warmup` refuse
  on a masked page or site unless `allow_on_masked_page=True`; an allowed result carries a note that it is unchecked
  and still goes through the net. `save_pdf` and `memory_heap_snapshot` refuse (nothing to filter).
- `batch_actions` and `workflow_run` inner steps go through the same gate (`server._page_mask_gate`).
- Every tool is classified in `page_mask_tools.CATEGORIES`, and `test_every_tool_has_a_page_mask_rule` fails for a
  tool that is not listed: a new tool that returns page or site data is either gated, filtered, or on `NO_PAGE_CONTENT`
  by decision. The classes: `SCRIPT_TOOLS`, `HTTP_TOOLS`, `OPAQUE_TOOLS` (refuse), `FETCH_TOOLS` (fetch inside the
  server), `READER_TOOLS` (below), `FILTERED_TOOLS` (output goes through the net), `NO_PAGE_CONTENT`.
- Readers with no filter (`READER_TOOLS`: `console_get`, `network_get`, `intercept_log`, `wait_for_request`,
  `wait_for_response`, `auth_capture`, `export_curl`, `export_har`, `get_page_errors`, the cookie, storage, IndexedDB
  and `storage_*` tools, `storage_state_save`, performance and coverage reads, `web_vitals`) refuse while a masked page
  is open, and after one was seen in this browser session (`_VISITED`: the buffers outlive the tab). They run with
  `allow_on_masked_page=True` and then say the answer is unchecked. `http_session_cookies` and `http_request_status`
  are judged by the address they name.
- Fetches inside the server (`deep_research`, `web_search`, `site_search`, `social_research`, `smart_fetch`, `scrape_markdown`,
  `youtube_read`, `github_read`, `_fetch_http` at every redirect hop, `_browser_render`) leave out a result on a masked
  site, or refuse for a one-address tool, and the reply names the host (`fetch_blocked`, `leave_out`). A redirect into a
  masked site is not followed. `http_request_retry` matches the stored request's address.
- A mask also applies to an iframe whose own address matches (`tab_masks`: the tab's masks plus `TabState.framed`, found
  by `refresh_frames`). A frame in another process is not in `Page.getFrameTree`: it comes from `Target.getTargets`,
  tied to the page by its parent frame. A selector of a framed mask is applied inside that frame only; its box is the
  frame's viewport, converted to the page's.

## How a part is measured

`page_masks.measure` walks frames like `refs.all_frames` (including out-of-process frames), takes the owner iframe's box
for the offset, and runs `_MEASURE_JS` in each frame's isolated world: every selector match's
`getBoundingClientRect`, the text and attribute pieces under it, and open shadow roots. A frame is wholly masked only when
its owner box lies completely inside a mask rect (a box that covers part of a frame once blanked the whole frame and
mangled every word of it). A text piece that also appears in unmasked text of the same frame is not put in the net
(it reveals nothing new). Pieces skip class, style, id and URL-ish attributes (an iframe `src` became a piece once).
A piece is also the text of an element with its gaps removed (a balance split in spans), an input's value (a password
too, not file, checkbox or radio), the selected option, and the attributes a person can read (`title`, `alt`,
`aria-label`, `placeholder`, `value`, `data-*` and the like; `class`, `id`, `type`, `role` and URL-ish ones are not).
A piece under 4 characters or with a digit is always in the net; only a plain word of 4 or more letters that the page
shows elsewhere is left alone. Boundaries: `_EDGE_BEFORE` and `_EDGE_AFTER` (a number inside a longer number or path
is not a match). A probe under 4 characters that equals a word of a masked piece is refused. Cost: public short
tokens that equal a masked one ("hi", "42") are hidden too.
Closed shadow roots: `refs._hand_over_closed_roots` keeps them in the isolated world (`globalThis.__mcpClosedRoots`),
and the measuring script reads them as it does open ones. A document over `CLOSED_LIMIT` elements, or a search that
fails, is `incomplete` (whole-page reads refuse). `document.body.innerText` does not hold shadow content, open or closed.

## Streams

A screencast frame is drawn from a background tracker that re-measures while frames arrive. The tracker also watches a
page no mask applies to (every 0.1 s), to learn of a masked frame that appears later.
- A recording keeps the approximate placement: each look is repeated at the frame's own `scroll_offset`
  (`_with_scroll`), and moving parts are extrapolated (`_with_motion`). Leak found by test: frames 7 to 12 of a
  recording during `scroll_to` showed the sidebar before `_with_scroll` existed.
- `wait_for_pixel`, `screenshot_burst` and `find_by_image(timeout_ms=)` are strict (`screencast_frame(strict=True)`). A
  frame waits for a look taken after it arrived (`strict_frame`, up to `STRICT_WAIT`), and is drawn only when the
  looks of the last half second are at least `STRICT_SPAN` long, complete, and agree on every place (unchanged in the
  viewport, or unchanged on the page, a part that scrolls). Else it is dropped and counted: `masked_frames_dropped`, and
  the reply names it. Two equal looks were not enough (a part that moves can read the same twice, and the compositor
  frame is older than the look); a look after the frame is. Each rectangle is drawn `STRICT_PAD` px wider.
- Clipped captures (the `source="capture"` path) are drawn from a look before and one after; a part that moved
  between them is drawn as the box that holds both, held by one box with the places the tracker saw it in the last 0.4 s, grown by that range and 8 px on every side (a picture is made some time after the last look, and a moving part goes on).

## Not covered, on purpose

- Cookies and storage of a masked site that were never read while a masked tab existed (data from an earlier session,
  read with no masked page open) are not gated: the reader has no page to judge by. `http_session_cookies` and
  `http_request_status` are judged by address.
- The first 0.1 s after a masked site appears in a frame of an unmasked page: the tracker has not seen it yet.
- A selector of a framed site's mask is tried in every frame (it can mask more than intended); an iframe inside an
  out-of-process iframe whose parent is not a known target is not found.
- A recording keeps the approximate placement. Readers refuse wholesale; they are not filtered (traces, heap
  snapshots, coverage). The content of an `inject_init_script` is not read.
- Text in `extract_*`, `describe_page` and scrape is hidden by the net, not by removing the node. A common short word
  can be over-redacted. `tab.target.url` can be stale for a moment after a navigation.

## Testing

Two local servers: `127.0.0.1` (masked) and `localhost` (the cross-origin frame source and the unmasked control).
Secrets are strings and exact colours; assertions count exact BGR pixels with cv2. Set `MCP_STEALTH_SETTINGS` and
`MCP_STEALTH_DATA_DIR` to a temporary folder: a screenshot test once wrote into the real `~/.mcp-stealth/screenshots`.

## Text a tool cuts, and text in components (22 Dec 2026)

- The net knows whole pieces only, so a tool that cuts page text must redact first (`page_masks.redact_text`):
  `search_page` cut its context out of the raw text and showed an account number. As a second line `_redact_cut`
  replaces the start or end of a piece beside a quote, a line end or an ellipsis (12 characters, or a digit in it).
- In a JSON reply a new line is `\n`, and its "n" read as a letter before the piece: 4 to 7 letter pieces at the start
  of a line got through (`_LINE_START`).
- The readers include open shadow roots (`page_text.py`), so `__mask` climbs through shadow hosts.
- `click_text` and `click_role` treat a masked element as absent, in the same words. `get_html(selector=)` leaves the
  masked parts out of the copy, as the whole-page form does.
- A frame's place is read before its content. When the page scrolled in between, the masks inside the frame were drawn
  up to 229 px off: `measure` reads the scroll before the frames and stretches those masks over the way (`_spread`).
- A page that hits its end while scrolling bounces on macOS: the picture is 2 to 8 px off while `scrollY` and the frame's
  `scroll_offset` say 0. Selector masks are drawn `BOUNCE_PX` larger for `BOUNCE_SECONDS` after the last scroll or wheel
  event (`note_wheel`, since a wheel at the end moves nothing). The two together showed a masked part in 41 of 980
  recorded frames, in 0.43.0 too; a person's own long flick in a visible window may bounce further than 16 px.
