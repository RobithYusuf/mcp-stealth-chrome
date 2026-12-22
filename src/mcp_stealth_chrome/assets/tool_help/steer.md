# steer

Holds real keys until something on the screen has moved or turned as asked. For a car, a ship or a character on a
canvas, where the same timed presses land somewhere else each time.

## The object

`object: {x, y, length, width, angle}` is a box around it: `x`, `y` its centre in viewport CSS px, `length` along its
heading, `width` across, `angle` its heading in degrees on the screen: 0 = right, 90 = down, 180 = left, 270 = up.
Take these from a `screenshot`. A box a few px or degrees off works; every later pose is then off by the same.

What is inside that box is kept as a picture, and the picture is looked for in every frame, turned. So lines or other
things of the same colour do not disturb it. It must not be one flat colour, and must not change its look or size.
A thing that looks the same turned by 90 degrees (a ball) needs `turns: false`; then only positions are measured.

Give it once per tab. Later calls find it again, also elsewhere in the region. `not_found` means: give it again.

## Segments

`[{"keys": ["ArrowUp", "ArrowRight"], "until": {"angle": 330}, "max_ms": 5000}]`. `until` has one or more goals; the
first that holds ends the segment:

- `angle`: the heading reaches this value, whichever way it turns.
- `turned`: degrees turned since the segment began. `moved`: px of path along the heading, forwards or backwards.
- `x_gte`, `x_lte`, `y_gte`, `y_lte`: the centre passes this viewport coordinate.
- `ms`: a time.

A goal of position or angle that holds already ends the segment without a press (`already: true`).
Keys go up before the goal, by the distance the object still glided after earlier releases on this tab. The first
segment uses a guess (0.16 s of its speed), so let the first one be uncritical. Between segments it waits until the
object rests. A key that the next segment has too stays down, and then there is no glide and no wait. A turn that
goes on a little after its key went up while the gas stays down is counted from the second time on, as it was measured.

Take the numbers for `object` from a screenshot made when it rests: a box from a picture of a moving object lies
beside it by what it went since, and every pose is then off by that. Giving `object` again for the same thing keeps
what was measured of its keys and its glide, on the same page address.

Without `segments` the pose is read and nothing is pressed.

## The reply

`status`, `pose` (now), `match` (how alike the picture is, 1 = same), and per segment `met`, `held_ms`, `moved`
(negative = backwards), `turned`, `coast_px`, `coast_deg`, `rested` (false: still moving after 4 s) and its `pose`.
`longest_gap_ms` is there when two pictures were over 50 ms apart while it moved (a busy computer, or captures): the
object can be off by what it does in that time.
Read the pose and correct in the next call: measured on a test car at 150 px/s, a segment ended within 5 px and 7
degrees with a screencast, up to 10 on a busy computer, and up to 30 with captures (`source`).

Every other status is an error, and every key is up:

- `jumped`: the object is somewhere its motion did not lead. A game does that after a crash.
  With a weak match (under 0.8) it says so: it may be another object that looks alike.
- `out_of_view`: it left the region. `lost`: it is not in the region though it was not at the edge.
- `not_moving`: 1.5 s with the keys down and nothing moved. Often the page lacks the keyboard focus: click it first.
- `timeout`: `max_ms` or `timeout_ms` ran out. `take_over`: the person took the browser.
- `not_pressed`, `no_frames`, `not_found`: as they say.

`unseen: "continue"` goes on past the edge. The place is then worked out from how the same keys moved the object from
rest before, in view, on this tab, entered at the speed it has, and marked `estimated`. It drifts, 10 to 30 px after 360 px
in a test; a longer drive in view with the same keys first makes it better. Keys never measured are refused while it
is out of sight. A run that ends on a worked-out place is checked against the picture: found, the pose is the seen
one (`jumped` when it is far from where it should be: the edge of a field can be a wall, which reckoning does not
know); not found where it should be in view, the status is `lost`.

## Example

A car that points up at (326, 430), driven up 60 px and then turned right to 330 degrees:

```json
{"object": {"x": 326, "y": 430, "length": 90, "width": 44, "angle": 270},
 "region": {"x": 100, "y": 50, "width": 452, "height": 452},
 "segments": [{"keys": ["ArrowUp"], "until": {"moved": 60}},
              {"keys": ["ArrowUp", "ArrowRight"], "until": {"angle": 330}}]}
```

It drives; it does not plan. Which way round obstacles is for the caller, from the picture.
