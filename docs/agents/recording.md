# Recording (`record_start`, `record_stop`)

Part of the agent guide: [CLAUDE.md](../../CLAUDE.md) says when to read this. Its rules bind like the rest of the guide. Add what you learn about this topic here, not to CLAUDE.md.

The engine is `recording.py`, the two tools are `tools/record.py`. A recording is one per browser (`recording._ACTIVE`, keyed by `id(browser)`, which the recording keeps alive), of the tab active at the start.

## Frames

- Source is `Page.startScreencast` (JPEG) on the tab's own session, so it survives navigations: it kept sending across a cross-site navigation (localhost to 127.0.0.1, Chrome 158, nodriver 0.48). No `Page.enable` is needed.
- Every frame is acknowledged with `Page.screencastFrameAck`, first and always, also when the queue drops it and also once closing. Without it Chrome stops sending: `test_frames_keep_coming_from_a_moving_page...` fails (a moving page, 25+ frames) when the ack is removed. The ack is a task made in the listener (`asyncio.ensure_future`), never an `await` there: the nodriver listener is what delivers the reply, so awaiting in a handler deadlocks it.
- The handler is a plain function with `(event, conn=None)`. nodriver 0.48 calls a sync handler as `callback(event, self)` and retries with `callback(event)` on a `TypeError`, so a `TypeError` raised inside the body would run it twice.
- The CDP listener only stamps (`time.monotonic()` at arrival), queues and acks. Decode, drawing and encoding run in one worker thread behind `queue.Queue(QUEUE_FRAMES)`. A full queue drops the frame and counts it (`frames_dropped`); the previous picture then stays up for that time.
- Remove the handler the way the other tools do (`tab.handlers[event].remove(fn)`), never `remove_handler(evt, fn)`, which drops the whole list.
- The first frames of a headless blank tab are Chrome's own dark start-up paint (mean 16 of 255 for two frames, about 0.2 s). The page comes after. A test that reads the first frames of a recording reads that.
- A screencast frame can have an odd height (1280x713). The writer needs even sizes, so frames are cropped by one pixel (`img[:h, :w]`); a frame of another size is scaled and counted (`resized`, said in `notes`).

## Constant rate

- Chrome sends a frame only when the page changes. The file has a constant rate: the picture held at video time `i / fps` is the last one that arrived before that time (`repeat_count`). Time zero is the first frame's arrival. Frames are written as they come; nothing holds the whole recording.
- At the end the held picture is repeated up to the stop time; at least one frame is always written once any frame arrived.
- `longest_gap_s` is the longest time between two arrivals, or from the last arrival to the stop. A page that did not change sends nothing, and a tab that stopped being painted looks the same, so the result says both and only notes a gap of 3 s or more. It never calls a gap an error.
- Measured cost, headless, 40 rounds each: `fill` 32 ms median without a recording, 70 ms with one (with or without `annotate`: the screencast itself, Chrome painting a frame per keystroke); `click` 207 ms without, 170 ms with (not slower). Annotations are not measurable against that: 69.8 and 70.6 ms.

## Codec and the file

- `cv2.VideoWriter`, H.264 (`avc1`) first, then `mp4v`. `probe_codec` tries each on a few frames of the real size and reads them back, because a writer can report open and write nothing. The `opencv-python` 4.13 macOS arm64 wheel writes `avc1` (x264, High profile, yuv420p) and AVFoundation says `isPlayable` is true for it (QuickTime's engine). MPEG-4 Part 2 (`mp4v`) plays in QuickTime and not in most browsers; the result says so when it is the codec.
- The index (`moov`) is at the end of the file. `OPENCV_FFMPEG_WRITER_OPTIONS=movflags;faststart` was tried (also `+faststart`) and this wheel ignores it, so a file served over HTTP starts playing after it arrives whole. Local playback is not affected.
- The file goes through `helpers.private_staging(path)`: a 0600 sibling named `.<stem>.<hex>.tmp.mp4` that is published with `os.replace` only when it holds something. The `ExitStack` that holds it lives in the recording; `stack.close()` publishes, `stack.__exit__(exc...)` removes it. With no frame, nothing was written and no file is left: the writer is opened on the first frame, not at the start.
- Before the result says `readable`, the published file is read back with `cv2.VideoCapture` (it opens, one frame decodes, its frame count is within one of the frames written). A file that does not read back says so in `notes`.
- The recordings folder is `<data root>/recordings` (0700), read at call time through `state.data_root()` so a test's `MCP_STEALTH_DATA_DIR` reaches it. `filename` is a plain name ending `.mp4`, confined by `confined_output_path`; an existing file is refused at start, not replaced.

## Annotations (drawn on frames, never in the page)

- A ring at each mouse press for 0.6 s and a caption bar per action. Nothing is added to the page DOM: this is a stealth browser. Both are drawn in the worker thread on a copy of the decoded frame.
- Press points come from the places that send `mousePressed`: `Tab.mouse_click` (the patch in `patches.py` covers every click path, sixteen places), `humanized_mouse_press` and the drag in `tools/interaction.py`. A new place that presses calls `recording.note_click(tab, x, y)` next to `presence.note_pointer`. Presses on another tab than the recorded one are ignored.
- The map from viewport CSS pixels to frame pixels is `map_point`: one scale `frame_w / device_width` for both axes, times `page_scale_factor`, plus `offset_top`. Scroll does not enter: input and the frame are both the viewport. Measured only with offset 0 and scale 1 (headless). A headed window and a pinch-zoomed page were not measured.
- Captions come from `StealthMCP.call_tool` (`recording.begin_call` before and `end_call` after), only for the names in `_CAPTIONED`, and only while a recording with `annotate` runs on the current browser (one dict check otherwise). `batch_actions` and `workflow_run` call functions directly, so they get no per-step caption; their presses still get rings.
- The element a caption is about is read once before the tool runs, in the isolated world (`refs.apply_isolated`), with a 1 s budget. The label comes from aria-label, aria-labelledby, `labels`, the wrapping label, then text, placeholder, title, name, id. A ref id (`e12`) is never shown.
- A value is shown only for a field known to be ordinary (`field_is_secret`): not `type=password` or `hidden`, not `autocomplete` of `cc-*`, `*password*`, `one-time-code`, not a name, id, label, placeholder or aria label that `helpers.is_secret_name` or the extra card, code, PIN, token words match. A field that could not be read hides the value too. A single-character `press_key` says `Press a key`, since a letter typed into a password field is a secret one letter at a time. A navigation caption is `host/path` with no credentials, query or fragment. `fill_form` and `smart_fill` say `Fill in the form` with no values.
- The drawing font is Hershey (ASCII). `ascii_text` folds accents and turns anything else into `?`. No Pillow dependency.
- A caption stays up at least 1.5 s, and a later one waits up to 0.5 s per step (at most 1.5 s of lag) so a fast burst of steps stays readable. A caption replaced before one frame (1 / fps) could show it is counted and said in `notes`. At 10 fps, steps tens of milliseconds apart do not all get a frame: tests put 0.7 s between steps, as an agent's turns do.
- The video shows what the page shows. A secret the page displays in the clear is in the file. The tool description and the README say so.

## Ending a recording

- `Recording.finish(reason)` is the one path: stop the screencast (2 s bound), remove the handler, read the end URL (`Page.getNavigationHistory`, no script in the page), tell the worker to write up to the stop time and release the writer, publish, read back. A second caller gets the same result (`asyncio.shield`). The limit's own task must not cancel itself through `finish` (it did, and the notice was never said).
- `record_stop` returns the result and clears it. A recording that ended by itself (`max_seconds`, or its browser closing) keeps its result in `_FINISHED[(session, instance)]` for one `record_stop`, and a limit stop adds a one-time notice to the session's next tool result (`result_notice` in `RESULT_FILTERS`).
- `_ensure_browser_dead` calls `recording.stop_for` first, while the tab still answers, and puts the sentence in `report["recording"]`, which `_kill_note` appends as `[recording: ...]`. That covers `browser_close`, `close_instance`, `close_all_instances`, the idle reaper and every other close that goes through it. `browser_recover` does not use it and calls `stop_for` itself (a step in its result). `_stop_all_browsers` calls `recording.shutdown()` (no event loop: `finish_sync`) before browsers end. A killed server (SIGKILL) leaves the hidden `.tmp.mp4`; that is not handled.
- `record_stop` is in `_RUNS_DESPITE_DIALOG` and `WHILE_PERSON_HOLDS`: a dialog or a person holding the browser must not keep the file from being finalized. `record_start` is not: it needs the renderer.
- A tab closed during the recording: the stop fails and the URL cannot be read, so the video ends 0.5 s after its last frame, `end_url` is null and `notes` says so. The tab's real close time is not known.
- A recording on a headed tab in the background gets no frames. With none, `record_stop` is an error and says `tab_focus`. Not tested headed (the person works on this Mac).

## Tests

`tests/test_recording.py`: units (repeat counts, the point map, caption text including every secret case, drawing, the engine fed synthetic JPEGs through the real writer) and, with `MCP_E2E=1`, a form tutorial read back with `cv2.VideoCapture`, the ring at the mapped point, no annotation, `mouse_click_xy`, a moving page across a cross-site navigation, start twice, stop with none, bad arguments, close while recording, the limit, and a closed tab. Mutations checked: no ack, no annotation (ring and caption), no-frames returning success, close not finalizing.
