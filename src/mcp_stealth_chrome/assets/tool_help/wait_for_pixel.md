Wait on the pixels of a region, on the server, with no round trip per frame.

region: {x, y, width, height} in viewport CSS pixels (origin: the viewport's top left, not the
page's). Leave it out to search the whole viewport, which is the default and what to use when the
target may have moved out of a smaller box. The part outside the viewport is cut and said, a region
with no area or none inside is refused. timeout_ms (default 10000) ends the wait with an error.
condition:
  "changed": more than `threshold` (0-255, the largest channel difference) away from the first
    frame in at least `min_pixels` pixels. x, y is the centroid of the changed pixels.
  "color": at least `min_pixels` pixels within `tolerance` (per channel) of `color`
    ("#rrggbb" or "#rgb"). x, y is the centroid of the matching pixels, bbox their box.
  "gone": fewer than `min_pixels` pixels of `color` for `stable_ms` in a row (default 300; 0 takes the first
    such frame). A frame with the colour starts the count again, so a gap shorter than that is passed over: a
    road between two cars. The reply has gone_for_ms and was_seen: false (with a note) when the colour was on
    no frame of this wait, since a wrong colour or region also reads as "gone". It has no x, y; then_key works,
    then_click and press_after_ms do not. With regions each box counts for itself. It counts from when the
    server judged a frame, and a colour that came and went between two frames was not seen.
  "stable": no change (as in "changed", against the last frame that differed) for `stable_ms`.
components: split the matched pixels into connected objects (8-connected, so objects that touch are
  one) and list them as `objects`, largest first, at most max_objects (default 20): each has x, y
  (centroid, whole CSS px for mouse_click_xy), cx, cy (to 0.1), bbox, pixels and area (CSS px
  squared). Objects under min_area (CSS px squared, default 20) are noise: they are dropped before
  the condition is judged, so pixels, x, y and bbox of the reply are of the objects kept. Without it
  one bbox joins every matched pixel, so two notes far apart read as one wide box. Not for "stable".
regions: a list of boxes (up to 16, same form as region; region and regions are not both given),
  each judged on its own in one wait on one frame stream (the frames are of the box that holds them
  all, at most 4 million px). A box may carry its own then_key or then_click (one of them): on the
  frame that ends the wait, every box that met on that frame has its action sent, one press each, in
  box order, with no round trip (a 4-lane rhythm game: one key per lane). The reply has
  `regions[i].pressed` and `pressed_regions` (which boxes fired, with sent_ms_after_frame for each).
  The top-level then_key / then_click still work, and are not combined with per-box ones. The reply has `regions`: per box index, region, met, pixels, and x, y,
  bbox, objects when met; x, y, bbox and pixels at the top are of the first box that met. require
  "any" (default) ends at the first frame where one box met, and the other boxes are shown as that
  frame had them; "all" waits for a frame where every box met. Not for "stable".
then_key / then_click: the action on detection, with no round trip. then_key sends a real key press
  ("ArrowLeft", "Space", "Shift+a"; the same names as press_key) at once; then_click moves the
  pointer to the found centroid (the largest object with components) and clicks. Neither checks what
  the page did. press_after_ms: send the press this long after the frame that met the condition was
  RECEIVED (not after it was noticed), so the frame's age is already spent; None presses at once. If the
  frame is already older than that, it presses at once and `late_by_ms` says by how much.
  `pressed` reports sent_ms_after_frame (frame received to just before the key or the press went to
  Chrome; a few ms over press_after_ms, the input path's own work), dispatch_ms (until Chrome
  acknowledged it) and detect_ms_after_frame (frame received to the condition found met). A click
  first moves the pointer to the point (hover), before the wait. Held keys and modifiers set with key_down apply as for press_key.
Returns JSON {met, x, y, bbox, pixels, waited_ms, frames, ms_per_frame, source, frame_age_ms,
frame_age_from}; x and y are viewport CSS pixels, so mouse_click_xy takes them, and save_as in
workflow_run keeps them. frame_age_ms is how long ago the frame that met the condition reached the
server, when the tool built its answer. The picture is older than that by the time Chrome took to
draw and send it (23 to 67 ms, median 27, on a 60 Hz canvas, headless; not measured per call), so the
screen has moved on by frame_age_ms plus about that: lead a timed press by both. A miss after timeout_ms is an error that says how many frames were
sampled and the best count seen, and whether the whole viewport or a box was searched. Use it in
workflow_run: key_down, wait_for_pixel, key_up. It reads the screen, not the page. source "auto"
uses the screencast when it can (about 16 ms a frame), else clipped captures.
A whole viewport whose device-pixel size is over 4 million px (1440x813 CSS px at devicePixelRatio 2 is
2880x1626) is searched at 1 image px per CSS px, and the reply says so (`resolution: "css"` and a note).
timeout_ms counts from the call, the opening of the frame source included; waited_ms is until the
condition was found (a press that follows is in `pressed`), and the reply says when it is over timeout_ms
and why (the first frame took that long). The newest frame already received is judged before the wait ends
or a new one is awaited; `answered_from` says "held_frame" when the frame that met the condition had
already arrived when it was looked at (its age is frame_age_ms) and "new_frame" when it was waited for.
on_timeout: "error" (default) returns an error string on a miss; "result" returns a normal
result {met: false, timed_out: true, most_seen, waited_ms, frames, ...}, so a workflow `if` or repeat_until
can test ${name.met} instead of failing on a miss.
duration_ms: STREAM MODE (1 to 120000). Instead of waiting for one detection, run for this long on one
  frame stream and act on every detection: a rhythm game, a lane game. Give regions (or region) with
  condition "changed" (against the first frame) or "color". Each box is a lane and may carry then_key or
  then_click, press_after_ms, hold_ms, cooldown_ms, and its own color, tolerance, min_pixels, threshold.
  The loop, the debounce and the timing run on the server in this one call, with one screencast.
  edge "rising" (default) acts when a lane's condition goes from false to true, so a note in view over
  many frames is one press; "level" acts on every frame where it holds, at most once per cooldown_ms.
  cooldown_ms (default 80, per box too) is the least time between two acts of one lane; an edge inside
  it does nothing and is counted in `suppressed_by_cooldown`. press_after_ms (per box too) delays only
  that lane's press, on the server's clock, counted from the frame that met; other lanes are not
  blocked by it. hold_ms (a key only, per box): the key goes down at the edge and up when the condition
  goes false or after hold_ms from the key down, whichever is first (a long note). The stream ends at
  duration_ms (counted after the frame source opened), on a cancelled call or workflow, and when the
  person presses Take over; each of those lets go of the keys it holds. It does not end on a match.
  Where the note is: a press timed from the frame is late by the distance the note still had to fall.
  A box may carry hit_y (the line to press at, viewport CSS px) with velocity_px_s (the note's speed, signed:
  negative moves up) or velocity "measure" (the stream measures the lane's note speed from the successive
  frames of the same blob, the leading edge, and uses the median of the last notes' speeds; a first note
  with no speed yet waits for a second frame, up to 350 ms). The press is planned at the frame's time plus
  (hit_y - leading edge) / speed, at least 0; a note already past the line is pressed at once and marked
  late (past_line_px). Not with press_after_ms. Each press row then has detected_y, hit_y, speed_px_s,
  speed_source and planned_delay_ms. Without hit_y press_after_ms works as before.
  A press sent more than 25 ms after its planned time has late: true, over_plan_ms and late_cause (what
  took the time: the task start, the timer waking late, or the input path), and the lane and the summary
  count them.
  log "summary" (default): the reply has per-lane counts, suppressed, late, gaps and outliers, a timing
  summary, the slowest and the unsent rows, and the whole press log is written to a private file under the
  exports folder, named in press_log_file. log "inline": the whole log (at most 1000 rows) is in the reply.
  The reply (rows as with log "inline"): {stream, ended, ran_ms, setup_ms, lanes: per box edges, presses, suppressed_by_cooldown,
  frames_met; presses: one row per act with lane, frame time (frame_at_ms from the stream start,
  frame_epoch), frame_age_ms (when it was judged), sent_at (epoch) and sent_ms_after_frame, dispatch_ms,
  gap_before_ms (time since the frame before: a note that came and went in that gap was found up to that late,
  so a press timed from the frame is up to that late), pixels, x, y, and held_ms / released_by for a hold; frames: received, judged, dropped, longest_gap_ms
  (the longest time with no frame judged) and a note when that is over note_dwell_ms (how long a note
  stays in its box: a gap longer than that means a note may have come and gone unseen). A press is
  not checked against what the page did; the page's own score is the check. Not with condition "stable"
  or require "all".
