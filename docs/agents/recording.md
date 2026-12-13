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
- Frames are JPEG at quality 90 (`SCREENCAST_JPEG_QUALITY`). Against 80, measured on a form and a scrolled landing
  page through the writer: 0.4 to 0.7 dB closer to the lossless page, files 2 to 9% smaller, 20 to 30% more bytes per
  frame over CDP. The writer, not the JPEG, sets the ceiling: OpenCV's x264 runs at CRF 23, preset medium, and ignores
  `OPENCV_FFMPEG_WRITER_OPTIONS` (`crf`, `b`, `preset` all gave byte-identical files) and `VIDEOWRITER_PROP_QUALITY`
  (the writer does not open). The same lossless form frames through ffmpeg's own libx264 at the same CRF read 41.1 dB
  against OpenCV's 37.4; a scroll at `-preset veryslow -tune stillimage` was 17% smaller at the same quality. Neither
  is used: ffmpeg is not a dependency.
- A headless window keeps 87 px of its height for its own bar: `window_height=1080` gave a 1920x992 page,
  1167 gave 1920x1080 and 1168 gave 1920x1081 (the file 1920x1080 after the even crop). 1280x800, the default, gives
  1280x712 or 713.
- `MAX_FPS` is 60. Chrome's screencast keeps up with a 60 fps source up to 1920 wide (a YouTube 60 fps video,
  headless: 59.7 a second at 1920x1080, longest gap 0.033 s) and not above it (25.6 a second at 3840x2160, the same
  video). The earlier "about 25 a second" (200 in 8 s) was a 30 fps video and a 4K window. At fps 60, 1920x1080, a
  60 fps canvas: 361 frames received in 6 s, none dropped, longest gap 0.06 s. At 4K, fps 30, a playing video, the
  worker dropped 76 of 200 (it cannot decode, draw and encode 4K at that rate). The result counts what was dropped,
  and record_start's note points to `method="tab_capture"` when fps is above 30 and max_width above 1920.
- Text is as sharp as the page's pixels. Headless draws at 1 pixel per CSS pixel; `--force-device-scale-factor=2`
  at launch draws at 2 and the frames come at 2560 for a 1280 page (`max_width=2560`). Rings land right there: the
  map uses `frame_w / device_width` and the metadata is in CSS pixels. A caret at 2x is still not a change (a 6 s
  pause with a focused field was cut). Sizes against 1x: a form 2.2 times at 2560, 1.5 times scaled to 1920; a
  scrolled page 2.6 and 1.4 times.
- A screencast frame can have an odd height (1280x713). The writer needs even sizes, so frames are cropped by one pixel (`img[:h, :w]`); a frame of another size is scaled and counted (`resized`, said in `notes`).

## Constant rate

- Chrome sends a frame only when the page changes. The file has a constant rate: the picture held at video time `i / fps` is the last one that arrived before that time (`repeat_count`). Time zero is the first frame's arrival. Frames are written as they come; nothing holds the whole recording.
- At the end the held picture is repeated up to the stop time; at least one frame is always written once any frame arrived.
- `longest_gap_s` is wall time between two real changes of the picture, or from the last one to the stop (a blinking caret is not a change, see below). A page that did not change sends nothing, and a tab that stopped being painted looks the same, so the result says both and only notes a gap of 3 s or more. It never calls a gap an error.

## Idle time (`max_idle`)

- An agent thinks for seconds between steps. `max_idle` (default 2.0; 0 keeps real time; else 0.5 to 60) shortens any stretch with no activity to `max_idle` seconds in the file. Activity is a click ring's window, a caption's start plus `CAPTION_MIN_SECONDS`, or a frame that really changed the picture.
- The worker keeps `cut_total`, the real seconds cut so far. A frame is written for video time `i / fps`, which stands for real time `t0 + cut_total + i / fps`, and `_annotated` selects rings and captions by that real time. So a caption that starts inside a long gap keeps its whole window and sits on the frame it was shot against. `plan_stretch` is the pure function that splits a stretch of real time into keep and cut pieces, and it carries `idle_kept` across stretches, so an idle run split over several frames keeps `max_idle` in all. Planning happens when the next frame arrives (or at the stop), after every ring and caption before it was recorded.
- Chrome sends a frame about every 0.5 s while a text field has focus, because the caret blinks. Those frames must not count as activity, or an agent that thinks with a field focused is never cut. `is_real_change` compares each frame with the last one that counted, on a grey copy at full size. Measured on a 1280 px frame: a caret is 20 pixels in a box 1 px wide; one typed character is 46 to 86 pixels in a box 4 to 11 px wide; focusing a field is 700 to 1900 pixels. A change is real when the pixels past `CHANGE_LEVEL` (40) span more than `CARET_MAX_WIDTH` (3) columns or number `CHANGE_BIG_PIXELS` (150). A reduced copy (160 and 320 px wide) was tried first and could not tell a caret from a typed character (2 against 3 to 4 pixels at 160). Typing is also covered by the caption window of the step that typed. A one-pixel-wide change shorter than 150 pixels (a thin vertical line appearing) is ignored, which is the price of the rule.
- The result says what happened: `duration_s` (the video), `session_s` (wall time, start to stop), `idle_cut_s`, `idle_cuts` (stretches; a cut that continues over several frames is one), and a note when anything was cut. Never cut silently.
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
- A caption appears at its action's start, never later (a queue that delayed it by up to 1.5 s showed Mushroom ticked under a caption for an earlier step, in a real run). It stays until the next caption starts; the last one stays until `max(start + 1.5 s, end + 0.8 s)`. A caption replaced before one frame (1 / fps) could show it is counted and said in `notes`. At 10 fps, steps tens of milliseconds apart do not all get a frame: tests put 0.7 s between steps, as an agent's turns do.
- `captions` picks where captions go (`CAPTION_MODES`). `below` (default): a strip added below the page
  (`caption_strip_height`, 54 px at 1280 wide), so the file is taller than the page and `height` in the result says
  so, with `caption_strip_px`. A bar drawn over the bottom rows hid PXP's country field and its open list in the steps
  a tutorial is for (13 Dec 2026). `over`: that bar, over the page, only while a caption shows; the file is the
  page's size. `off`: `begin_call` makes no caption at all, no strip; rings stay. The result names the mode
  (`captions` at start, `annotations.captions_mode` at stop; `off` when `annotate` is false).
- A label loses its trailing colon and spaces (`E-mail address:` is `E-mail address`), or the caption read `Type into E-mail address:: budi@...`.
- The video shows what the page shows. A secret the page displays in the clear is in the file. The tool description and the README say so.

## Sound (`audio=True`, `recording_audio.py`)

- Source is Chrome's own tab capture: `getDisplayMedia({preferCurrentTab: true, audio: {suppressLocalAudioPlayback: true,
  echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 2}})`, run in an isolated world
  of the tab's main frame, into a `MediaRecorder` (Opus in WebM, 250 ms slices) whose data a poller drains every 0.5 s
  (`Runtime.evaluate` in that world; no `Runtime.enable`, no binding). The page's scripts see neither the call nor the
  recorder. Measured 13 Dec 2026, Chrome 158 headless, macOS:
  - `<video>.captureStream()` was tried first and is not used: Chrome refuses it for EME ("Stream capture not
    supported with EME", a vidio Widevine highlight) and for cross-origin media without CORS. Tab capture recorded
    both (the Widevine highlight at -27 dB mean).
  - Chrome needs `--auto-accept-this-tab-capture` (`CAPTURE_FLAG`), or it asks a person which tab to share. It is added
    only by `browser_launch(record_audio=True)` / `spawn_browser(record_audio=True)`: with it any page can capture its
    own tab, cross-origin frames included, without a prompt. `audio_refusal` reads the switches from nodriver's
    Config, so an attached browser is refused.
  - `--mute-audio` makes the capture pure silence (-91 dB). The light and testing modes add it, so `record_audio=True`
    is refused with them (`_record_audio_refusal`), and `record_start(audio=True)` refuses a muted browser.
  - With `suppressLocalAudioPlayback` macOS opened no audio output while a page played under the capture (coreaudiod's
    assertions in `pmset -g assertions` stayed at 0). Without a capture, headless Chrome plays a page's sound on the
    speakers: a test plays sound only after `record_start` returned `armed: true`, and quietly.
  - Arming gives the page a user activation (`navigator.userActivation.isActive` false before, true after), with or
    without `user_gesture` on the evaluate. The docstring and README say so.
- A cross-document navigation destroys the world and its recorder (`Cannot find context with specified id`). The drain
  that fails ends the segment and the next document gets a new recorder within about 0.05 s of the poller noticing.
  The last undrained slice of the old page is lost: about 0.6 s around a navigation had no sound (segment 1 ended at
  3.26 s, segment 2 started at 3.88 s, navigation at 3.3 s). A document that refuses (not a secure context, an error)
  is said once and not retried until the loader id changes. The loop always sleeps, so a drain that fails at once
  cannot spin the event loop (a mutation that skipped the sleep hung the unit test).
- Each segment's start is the recorder's `onstart` (`Date.now()` in the isolated world, which the page cannot patch)
  turned into `time.monotonic()`, against the video's zero (the first frame's arrival). Audio is armed after the
  first frame, so segments start after zero; a negative start is trimmed (`atrim`). Measured with a page that flashes
  and beeps together, fps 30: the sound 50 to 93 ms behind the picture, steady over 8 s (no drift). The E2E bound is
  0.2 s either way. No correction is applied for one machine's number.
- A recording with sound keeps real time: `max_idle` defaults to 0 with `audio=True` and any other value is refused,
  since a cut in the picture would move the sound away from it.
- Segments are written as they drain to private siblings (`_private_sibling`, 0600, hidden `.tmp` names). At the stop,
  after the video is published: with ffmpeg on PATH, `merge_command` delays each segment to its place (`adelay`), mixes
  them (`amix normalize=0`, they never overlap), copies the video stream, encodes AAC 160k, keeps the video's length
  (`-t`) and adds `+faststart`, through `private_staging(video)`: the video is replaced only when ffmpeg succeeded.
  Then `volumedetect` gives `audio.max_volume_db`, and -90 dB or lower is said as silent. Without ffmpeg, or when the
  merge fails, the segments are kept beside the MP4 (`<stem>.audio.webm`, or `-1`, `-2`), each with `starts_at_s`,
  and `record_start` already said that ffmpeg is missing and how to install it. ffmpeg is not a dependency.
- Not tested: a headed window (Chrome may show a "sharing this tab" bar that changes the page's height), Linux and
  Windows, a page in a cross-origin iframe only.

## Tab capture (`recording_tab.py`, `method="tab_capture"`)

- The same capture as the sound (`getDisplayMedia` in an isolated world, `CAPTURE_FLAG`, the loader-id loop of
  `AudioCapture`), with video: `VideoCapture` subclasses `AudioCapture` and changes the arm script, the part names
  (`<stem>.part-N.mp4`), the poll (0.25 s) and the words ("the picture"). Chrome's MediaRecorder encodes, the server
  only drains bytes. Measured on Chrome 158, macOS, headless, 60 fps sources: a canvas 59.4 a second at 1920x1080 and
  59.0 at 3840x2160; a YouTube 60 fps video 59.1 at 1080 and 51.7 at 4K (one 0.733 s hiccup). The screencast gave
  59.7 and 25.6 for the same video. Through PROD 0.39.0, another 4K60 video (NNS5Piu-EII, 36 s, with sound): 51.2 a
  second in the file, 37 to 58 per second, longest gap 0.316 s, while the player itself dropped about 5% decoding
  4K60 headless. The embed's automatic quality stayed at 1440p there; 2160p had to be picked in its quality menu.
- The capture is sized to the page's own pixels (`innerWidth * devicePixelRatio`, capped by max_width), not to
  max_width: Chrome scales a tab capture up to whatever it is allowed (a 1920x1080 page came as 3840x2160 under
  `width: {max: 3840}`). The height is made even and the width follows the page's shape, as Chrome keeps it: a
  1280x721 page asked for 1280x720 came as 1278x720, so 1278 is what is asked (a test compares start and stop sizes).
  `capture.page_pixels` in record_start's result is what the page measured.
- Every tested `video/mp4` type is supported in Chrome 158 (avc1 and avc3 at several profiles, with mp4a.40.2 or opus,
  or no sound). The arm script asks `avc1.640034,mp4a.40.2` first, then opus, then video only. The encoder picks its
  level (40 at 1080p, 51 at 4K). Bitrate asked: width x height x fps x 0.12, clamped to 2 to 80 Mbit/s (59.7 Mbit/s at
  4K60), a target Chrome overshoots on busy video: a YouTube 4K60 video came out at 99.7 Mbit/s (448 MB for
  36 s). The file is fragmented MP4 (ftyp, moov, then moof/mdat); AVFoundation, ffprobe and cv2 read it as it is.
- Data reaches `ondataavailable` only per fragment, and a fragment ends at a keyframe (about 1.68 s by default), so a
  timeslice smaller than that does not give smaller pieces. `videoKeyFrameIntervalDuration: 500` gives a keyframe every
  0.5 s (12 fragments in 6 s, no cost in fps or size): a navigation then loses at most about half a second of picture
  plus the drain gap. Measured: 0.3 to 0.6 s missing around a navigation, said in the notes.
- Each document is a part. With ffmpeg: one part is rewritten with `-c copy +faststart`; several are joined with the
  concat demuxer (`concat_listing` quotes names), copying the video and keeping AAC, or encoding opus to AAC. Through
  `private_staging(path)`; the parts are removed only after ffmpeg succeeded. Without ffmpeg, or when it fails, part 1
  is published at the path as Chrome wrote it and parts 2 and on beside it (`<stem>.part-2.mp4`, 0600), listed in
  `files`, and the notes give the install hint. `probe_file` reads frames, duration, size and whether there is sound
  (ffprobe next to ffmpeg, else cv2); `fps_in_file` below 80% of the request is said in the notes.
- ffmpeg's exit code is not proof. The joined file is read back (`probe_file` on the staging file) before it replaces
  Chrome's parts; one that does not read back is discarded and the parts are kept as Chrome wrote them, with a note.
  A file at the path that still does not read back is an error (`ok: false`) that names it and leaves it in place.
  A part that cannot be kept beside the first is counted (`parts_lost`, a `warning` "incomplete", the first note), and
  `files` lists the parts kept whenever there was more than one. All three found by an OMP review (a wrapper that
  wrote 3 bytes and exited 0 was published as a success; a lost part 2 gave `ok`, `parts: 2` and no `files`).
- Measured in the joined file with the beep-and-flash page: the sound 93 to 126 ms behind the picture, the same before
  and after a navigation. Not "in step by construction": that claim was written first and the test disproved it.
- Refused before anything starts: `annotate=True` (frames never reach the server), max_idle above 0 (Chrome writes in
  real time), fps outside 1 to 60, a browser without `CAPTURE_FLAG` (the message names `method="tab_capture"`), and
  `audio=True` on a muted browser. A muted browser may record the picture alone.
- `TabRecording` has the attributes the shared code reads (`annotate=False`, `caption_mode="off"`, `progress()`), so
  `begin_call`, `note_click`, `describe_active`, `stop_for` and `shutdown` treat both kinds alike. `url_now` and
  `watch_limit` are module functions in recording.py used by both.
- `AudioCapture.stop()` waits for the drain in flight (bounded by poll + `DRAIN_TIMEOUT` + 1 s) before it stops the
  recorder: cancelling it there lost what that drain had already taken out of the page (a unit test holds a drain open
  and stops during it; a mutation that cancelled at once failed it).
- DRM picture: a Widevine stream (vidio, BYON full match, DASH up to 1080p at 50 fps, software DRM only:
  HW_SECURE_ALL refused) recorded through PROD 0.39.0 at 1920x1080, 50.3 frames a second in the file, the picture
  intact. vidio's player plays 720p until "High" is picked by hand and the player is large; it autoplays with sound,
  so in a record_audio browser mute the page before it loads.
- Not tested: a headed window (the "sharing this tab" bar may change the page's height), Linux and Windows.

## Ending a recording

- `Recording.finish(reason)` is the one path: stop the sound's recorder (with its last data), stop the screencast (2 s bound), remove the handler, read the end URL (`Page.getNavigationHistory`, no script in the page), tell the worker to write up to the stop time and release the writer, publish, read back. A second caller gets the same result (`asyncio.shield`). The limit's own task must not cancel itself through `finish` (it did, and the notice was never said).
- `record_stop` returns the result and clears it. A recording that ended by itself (`max_seconds`, or its browser closing) keeps its result in `_FINISHED[(session, instance)]` for one `record_stop`, and a limit stop adds a one-time notice to the session's next tool result (`result_notice` in `RESULT_FILTERS`).
- `_ensure_browser_dead` calls `recording.stop_for` first, while the tab still answers, and puts the sentence in `report["recording"]`, which `_kill_note` appends as `[recording: ...]`. That covers `browser_close`, `close_instance`, `close_all_instances`, the idle reaper and every other close that goes through it. `browser_recover` does not use it and calls `stop_for` itself (a step in its result). `_stop_all_browsers` calls `recording.shutdown()` (no event loop: `finish_sync`) before browsers end. A killed server (SIGKILL) leaves the hidden `.tmp.mp4` (and `.tmp.webm` parts of the sound); that is not handled.
- `record_stop` is in `_RUNS_DESPITE_DIALOG` and `WHILE_PERSON_HOLDS`: a dialog or a person holding the browser must not keep the file from being finalized. `record_start` is not: it needs the renderer.
- A tab closed during the recording: the stop fails and the URL cannot be read, so the video ends 0.5 s after its last frame, `end_url` is null and `notes` says so. The tab's real close time is not known.
- A recording on a headed tab in the background gets no frames. With none, `record_stop` is an error and says `tab_focus`. Not tested headed (the person works on this Mac).

## Tests

`tests/test_recording_tab.py`: units (the arm script, the join command and list, the refusals, fps 60 and 61 on the
screencast, the drain loop against a stand-in page across a navigation and a stop during a drain, publishing with and
without ffmpeg, a failed join, nothing captured) and, with `MCP_E2E=1`, a 60 fps canvas recorded at the page's own size
(fps_in_file at least 45), sound and picture across a navigation (2 parts, joined, offsets within 0.2 s), close while
recording, the limit, the refusal without the flag, and the screencast at fps 60 at 1920 wide (dropped at most 5%).
Mutations checked: the capture sized by max_width only, a stop that cancels the drain, annotate accepted, `MAX_FPS` 30,
parts after the first not kept without ffmpeg, a join accepted without its read-back, an unreadable file reported as
ok, a lost part not counted.


`tests/test_recording.py`: units (repeat counts, the point map, caption text including every secret case, drawing, the engine fed synthetic JPEGs through the real writer) and, with `MCP_E2E=1`, a form tutorial read back with `cv2.VideoCapture`, the ring at the mapped point, no annotation, `mouse_click_xy`, a moving page across a cross-site navigation, start twice, stop with none, bad arguments, close while recording, the limit, and a closed tab. A 6 s pause with `max_idle` 1 is cut and the next step's ring and caption sit on the right frames (E2E). Mutations checked: no ack, no annotation (ring and caption), no-frames returning success, close not finalizing, no cut, a cut that ignores annotation windows, a caret counted as a change, a typed character ignored, the colon kept, a delayed caption, a caption not replaced by the next.
- `record_start` loads cv2 and numpy before the screencast starts. Their first load after an install took 4.4 s and
  held every Python thread for 3.7 s (13 Dec 2026, a freshly installed opencv 5.1): loaded in the frame thread it
  paused a later click by 3.3 s and tripped the worker identity watchdog. The result says how long it took when it
  took 1 s or more (`video_library_load_s`).
