"""steer: hold keys until an object on the screen has moved or turned as asked."""
from __future__ import annotations

import json
import time
from typing import Literal, Optional

from .. import held_input, steer as engine, visual
from .. import server as _srv
from ..helpers import err, get_url, ok, select_tab
from ..likeness import Likeness, one_thread
from ..server import mcp
from ..visual import FrameSource, VisualError, check_int


async def _first_look(known, obj: dict, src):
    """Take the picture of the object from the box the caller gave. Returns (frame, what it cannot be trusted on).

    The first frame can be from just before the page drew the object (seen right after a load on a busy computer), so
    the picture is held against the next frame, if one comes, and taken again when it is not there."""
    frame = await src.current()
    k, (ox, oy) = src.px_per_css, src.origin
    x, y, began = (obj["x"] - ox) * k, (obj["y"] - oy) * k, time.monotonic()
    while True:
        pic = Likeness(frame.img, x, y, obj["angle"], obj["length"] * k, obj["width"] * k, obj["turns"])
        flat = pic.contrast < 6
        more = time.monotonic() - began < 2.0
        newer = await src.next(0.12) if more else None
        if newer is None:
            if flat and more:       # nothing there yet: a page can draw it a moment later
                continue
            break
        frame = newer
        if not flat and pic.near(newer.img, x, y, obj["angle"], 12 * k, 8.0)[0] > 0.8:
            break
    if flat:
        raise VisualError(f"the box at ({obj['x']:g},{obj['y']:g}) is one flat colour, so there is nothing to "
                          f"follow: check x, y (the centre), length, width and angle on a screenshot")
    known.pic, known.length, known.width = pic, obj["length"], obj["width"]
    known.x, known.y, known.angle = obj["x"], obj["y"], obj["angle"] % 360.0
    if not obj["turns"]:
        return frame, []
    if pic.same_turned(90) > 0.9:
        return frame, ["the object looks the same turned by 90 degrees, so its angle cannot be read: give turns=false, or a "
                "box that holds a mark on one side"]
    if pic.same_turned(180) > 0.9:
        return frame, ["the object's front and back look alike: after it was out of sight its angle may be 180 off"]
    return frame, []


@mcp.tool()
async def steer(
    segments: Optional[list] = None,
    object: Optional[dict] = None,
    region: Optional[dict] = None,
    unseen: Literal["stop", "continue"] = "stop",
    timeout_ms: int = 60000,
    source: Literal["auto", "screencast", "capture"] = "auto",
    tab: Optional[int] = None,
) -> str:
    """Drive something on the screen (a car, a ship) with keys, by what the screen shows: real keys stay down until
    the object has turned or moved as asked, let go early by the measured glide. For games where timed presses miss.

    object: {x, y, length, width, angle} its centre and size in viewport CSS px, length along its heading; angle in
    degrees, 0 = right, 90 = down, 180 = left, 270 = up. turns: false for a thing that never rotates. Needed once
    per tab; later calls find it again. Its own picture is followed, not a colour.
    segments: [{keys: ["ArrowUp", "ArrowLeft"], until: {...}, max_ms: 5000}], in order. until, the first that holds:
    angle, turned (degrees), moved (px of path), x_gte, x_lte, y_gte, y_lte (of the centre), ms. A key that the next
    segment also has stays down. Leave segments out to read the pose and press nothing.
    region: {x, y, width, height} where it moves (give the game's box: faster). unseen: "stop" (default) or
    "continue" past the region's edge by motion measured before; such poses say estimated.
    timeout_ms: default 60000, max 110000. source, tab: as wait_for_pixel.
    Returns the pose after each segment, moved, turned and coast. Any early end is an error with status and pose, and
    every key is let go: jumped (put elsewhere, as after a crash), lost, out_of_view, not_moving, timeout, take_over.

    More: tool_help("steer")
    """
    try:
        visual.check_source(source)
        check_int(timeout_ms, "timeout_ms", 1, engine.MAX_TIMEOUT_MS)
        if unseen not in ("stop", "continue"):
            raise VisualError(f"unseen must be stop or continue, got {unseen!r}")
        tab_obj = select_tab(tab)
        key = _srv._target_key(tab_obj)
        known = engine._KNOWN.get(key)
        obj = engine.read_object(object) if object is not None else None
        if obj is None and known is None:
            raise VisualError("no object is known on this tab yet: give object {x, y, length, width, angle}")
        turns = obj["turns"] if obj else known.pic.turns
        plan = engine.read_segments(segments, turns) if segments is not None else []
        for seg in plan:
            for params in seg["params"]:
                if held_input.has_key(tab_obj, params):
                    raise VisualError(f"{held_input.key_name(params)} is already held (key_down): key_up it first. "
                                      f"Nothing was pressed")
        geo = await visual.geometry(tab_obj)
        rect, notes = visual.clip_region(region, geo)
        started = time.monotonic()
        rows: list[dict] = []
        stop: Optional[engine.Stop] = None
        with one_thread():
            async with FrameSource(tab_obj, geo, rect, source) as src:
                notes += src.notes
                if obj is None:
                    frame = await src.current()
                else:
                    known = engine.Known(pic=None, length=0.0, width=0.0)  # type: ignore[arg-type]
                    frame, doubts = await _first_look(known, obj, src)
                    was, known.page = engine._KNOWN.get(key), await get_url(tab_obj)
                    if was is not None and known.page and known.page == was.page and known.pic.alike(was.pic):    # put back by the game, or pointed at again
                        known.coasts, known.traces = was.coasts, was.traces
                    notes += doubts
                run = engine.Steering(tab_obj, src, known, unseen == "continue", started + timeout_ms / 1000.0)
                try:
                    await run.look(frame)
                    engine._KNOWN[key] = known
                    for i, seg in enumerate(plan):
                        begin = run.poses[-1]
                        try:
                            rows.append(await run.segment(seg, plan[i + 1] if i + 1 < len(plan) else None))
                        except engine.Stop as e:
                            stop = e
                            await run.let_go()
                            row = {"keys": seg["keys"], "met": None, "stopped": e.status}
                            if e.status != "jumped" and run.poses:
                                row.update(run.span(begin))
                            rows.append(row)
                            break
                    if stop is None and plan:
                        await run.confirm()
                except engine.Stop as e:
                    stop = e
                finally:
                    await run.close()
                facts = src.facts()
        if visual.masked_drop_note(facts):
            notes.append(visual.masked_drop_note(facts))
        body: dict = {"status": stop.status if stop else ("done" if plan else "seen")}
        if run.poses:
            body["pose"] = run.pose()
        body["match"] = round(run.score, 2)
        if plan:
            body["segments"] = rows
            if len(rows) < len(plan):
                body["segments_not_run"] = len(plan) - len(rows)
            body["took_ms"] = round((time.monotonic() - started) * 1000)
            body["frames"] = run.frames
        body["ms_per_frame"] = facts["ms_per_frame"]
        if plan and facts["source"] == "capture":
            notes.append("the pictures were captures, one every 50 to 100 ms or more, so a segment can end tens of px "
                         "off; a screencast comes 60 times a second")
        if notes:
            body["notes"] = notes
        if stop is not None:
            where = f"stopped in segment {len(rows) - 1}: " if rows else ""
            return err(f"steer: {where}{stop.why}. {'Every key is up. ' if plan else ''}{json.dumps(body)}")
        return ok(json.dumps(body))
    except VisualError as e:
        return err(f"steer: {e}")
    except Exception as e:
        return err(f"steer: {_srv._exc_text(e)}")
