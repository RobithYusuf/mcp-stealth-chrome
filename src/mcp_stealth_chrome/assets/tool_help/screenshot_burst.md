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
