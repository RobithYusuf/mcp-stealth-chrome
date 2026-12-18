# Page masks

The person marks parts of a site the agent must never read (a sidebar, an account balance, an ad column). The
server enforces it before a result reaches the agent. Code: `page_masks.py` (all of it), `tools/page_mask.py` (the one
tool), `settings.py` (`page_masks`, `add_page_mask`, `remove_page_mask`, the `masks` command), and one-line calls from
`_app.py`, `patches.py`, `visual.py`, `recording.py`, `refs.py`, `snapshot.py` and `tools/page.py`.
Tests: `tests/test_page_masks.py` (fast), `tests/test_page_masks_e2e.py` (real Chrome, local pages only).

## Rules that must hold

- The agent adds and lists (`page_mask`), and never removes or weakens. Removal is `settings masks remove N` or editing
  the file. `tests/test_page_masks.py::test_no_tool_can_remove_a_mask` lists every caller of a settings writer in the
  package: only `tools/page_mask.py` may call `add_page_mask`. `add_page_mask` appends under the one-writer lock, refuses
  a broken list and a link at the path, and writes 0600.
- Fail closed. A mask entry that does not parse hides its whole site (or every site when it has none); an unreadable
  settings file hides every site. The environment (`MCP_STEALTH_PAGE_MASKS`) and the file are unioned.
- A selector mask that matches nothing on a matching page (`unresolved`) makes whole-page reads refuse and name the
  mask (`WHOLE_PAGE_READS`). Reads narrowed to a selector or a region that does not overlap a box still work.
- A page with no matching mask pays a URL match only: no evaluate, no CDP call. Measured (median of 5, headless,
  local page): `get_text` 25 ms masked, 14 ms unmasked; `screenshot` 1.11 s masked, 1.04 s unmasked.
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

## How a part is measured

`page_masks.measure` walks frames like `refs.all_frames` (including out-of-process frames), takes the owner iframe's box
for the offset, and runs `_MEASURE_JS` in each frame's isolated world: every selector match's
`getBoundingClientRect`, the text and attribute pieces under it, and open shadow roots. A frame is wholly masked only when
its owner box lies completely inside a mask rect (a box that covers part of a frame once blanked the whole frame and
mangled every word of it). A text piece that also appears in unmasked text of the same frame is not put in the net
(it reveals nothing new). Pieces skip class, style, id and URL-ish attributes (an iframe `src` became a piece once).
Short pieces need boundaries: under 4 characters exact, under 8 a word boundary.

## Streams

A screencast frame is drawn from a background tracker that re-measures while frames arrive. During a smooth scroll the
page's script sees a scroll offset the frame has already left, so each look is also repeated at the frame's own
`scroll_offset` (`_with_scroll`), and moving parts are extrapolated (`_with_motion`). `prime` measures once before the
screencast starts so the first frames are not drawn from nothing. Leak found by test: frames 7 to 12 of a recording
during `scroll_to` showed the sidebar before `_with_scroll` existed.

## Not covered, on purpose

Reading tools with no filter: `console_get`, `network_get`, cookie, storage and IndexedDB tools, `export_har`,
performance traces, the content of an `inject_init_script`. The net catches a plain copy in a string only.
`deep_research` and `web_search` fetch inside the server and do not see masks; `http_request_retry` has no URL to match.
A mask matches the top-level page URL only, not a masked site embedded as a frame of an unmasked page. Closed shadow
roots are not measured. `tab.target.url` can be stale for a moment after a navigation. Text in `extract_*`,
`describe_page` and scrape is hidden by the net, not by removing the node. Pieces under 4 characters can leak, and a
common word can be over-redacted. Stream masking is a history plus extrapolation, not exact.

## Testing

Two local servers: `127.0.0.1` (masked) and `localhost` (the cross-origin frame source and the unmasked control).
Secrets are strings and exact colours; assertions count exact BGR pixels with cv2. Set `MCP_STEALTH_SETTINGS` and
`MCP_STEALTH_DATA_DIR` to a temporary folder: a screenshot test once wrote into the real `~/.mcp-stealth/screenshots`.
