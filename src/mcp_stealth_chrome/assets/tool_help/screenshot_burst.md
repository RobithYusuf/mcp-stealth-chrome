Take a burst of frames of a region in one call and combine them on the server.

region: {x, y, width, height} in viewport CSS pixels (default: the whole viewport).
count: frames, 1 to 300 (default 10); with points it is len(points).
interval_ms: gap between frames, 0 to 60000; count x interval is at most 120 s. The result
  says the interval reached (mean, min, max), which is longer when a frame takes longer.
combine: "lighten" per-pixel maximum, "darken" per-pixel minimum (a flashlight swept over
  hidden text, lighten shows it), "sheet" a contact sheet (up to 100 frames, row by row),
  "none" one PNG per frame (up to 60) in a folder.
points: [[x, y], ...] viewport CSS pixels; the pointer is moved to each in turn and a frame
  is taken once the screen has redrawn (stale_frames counts those that had not).
The reply's burst facts say when it began (started_epoch), first_frame_after_ms (from the call's start to
the first frame taken), source_open_ms (opening the frame source, part of that) and screencast_was_running
(a screencast of the tab already had a frame, so the first frame was at hand). The first screencast of a tab
takes about 90 to 160 ms to send its first frame (later ones 8 to 20 ms), and a note says so when the
first frame was late for that reason; source="capture" gives a first frame in 30 to 50 ms.
The image is saved in the screenshots folder (filename, default timestamped). output_mode
"inline_image" also returns it to the client. The image is in device pixels of the region.
max_dimension: shrink every frame so its longer side is at most this many px (16 to 8192; 0, the
  default, keeps the region's own size). The reply's px_per_css is for the shrunk frames. Tracking
  reads the full frames before they are shrunk.
track: follow objects of `color` ("#rrggbb", within `tolerance` per channel) from frame to frame and
  return `tracks`: per object an id, the frames it was seen in, positions [ms from the first frame,
  x, y] in viewport CSS px, and a velocity vx, vy in CSS px per second (the slope over its last 6
  samples, from the times the frames reached the server). Objects are the 8-connected pieces of the colour, under
  min_area CSS px squared ignored, matched to the nearest earlier position within max_jump CSS px
  (default a third of the region's longer side). It reads each new frame once, so a still screen
  gives few samples; use interval_ms near the screen's rate. It cannot tell objects apart that cross
  or touch: they swap ids or become one object, and an object hidden for 3 frames comes back with a
  new id. It says where that may have happened: `crossings` lists the frames (and ms) where two tracks
  touched or merged, or a new id began beside a track that had, with ids_may_be_swapped_after. The reply holds at most 400 positions in all (thinned, and it says so); the whole record
  is written to a .json file named in `tracks_file`.
  With track, `passes` (only when an object crossed) says how often objects go by the middle of the
  watched region: per direction (left, right, up, down) and lane, {lane, direction, count, at_ms,
  every_ms, spread_ms}. Only tracks that moved mainly along one axis count; a lane is their mean
  position on the other axis, joined within about one object's size. A track that jumped to
  another lane or turned back (an id that passed to another object, a bounce) is cut there. at_ms is the crossing moment
  between two samples (ms from the first frame), every_ms the median gap, spread_ms the largest minus
  the smallest. One crossing gives count 1 and every_ms null. A car hidden or lost at the middle is
  not counted, which doubles a gap (spread_ms shows it). ids_may_be_swapped marks a lane with a track
  named in `crossings`. Nothing is predicted. The times are when the frames reached the server, so gaps
  wobble by tens of ms (spread_ms about 40 on an idle machine, 180 under heavy load).
drag: {"from": [x, y], "to": [x, y], "settle_ms": 400} turns a panorama between frames. Frame 0 is
  taken before any drag; before each later frame a real left-button drag from -> to is sent (both
  points inside the viewport), then the region is watched until two looks 0.1 s apart show the same
  picture, settle_ms (100 to 10000, default 400) at most. Frames still moving then are counted in a
  note; raise settle_ms for a viewer that glides long. Not with points or track; interval_ms does not
  apply. combine is "sheet" (default, cells numbered by frame) or "none". count is the most frames
  (default 10); the sweep stops as soon as the turn is complete, and at the 120 s limit of a burst.
  `sweep` in the reply: {"drags", "drag_px", "turn", "frames": [{"i", "turned_px", "degrees"}]}.
  turned_px is the drag distance so far, signed by the drag's main direction. turn is
  {"found": true, "frame", "px_per_turn" (drag px for 360 degrees), "degrees_per_frame", "offset_px"
  (how far frame 0's centre was from its place in that frame)} or {"found": false, "reason"}; degrees
  are given only when it was found. They are worked out from the drag distance, taking every drag to
  turn the view equally, not read from the page: check against what the page shows.
  A turn is found when the central strip of frame 0 left the view, came back for the first time, and
  what lies beside it is there too. Not claimed: a flat centre, a pattern that repeats within the
  view, a view that did not move, a drag so small the strip never left. When frame 0 is not back
  exactly, the leftover is sized from the shift between successive frames; when that cannot be
  measured (one drag moves more than about the whole view) only a return within 3% of the width
  counts, so a shorter drag (less than half the view) finds turns that a long one misses. A panorama
  that repeats itself exactly reads as a shorter turn.
