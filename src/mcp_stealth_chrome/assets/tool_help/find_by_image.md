Find an image on the page by OpenCV template matching, in memory (no file is written).

region: {x, y, width, height} in viewport CSS pixels; only that area is captured and searched
(default the viewport). The template is read as a screenshot of the page at its device pixel
ratio would show it. timeout_ms 0 looks once. Above 0 it waits until the template appears and
returns at once; poll_ms is the least gap between searches (0: every frame). A miss then is an
error saying how many frames were searched and the best score.

Returns JSON {"found": true, "x", "y" (centre, viewport CSS px for mouse_click_xy), "score",
"waited_ms", "frames", "ms_per_frame", "source"}. A single look that finds nothing returns
found false with the best score.
