Screenshot the active tab, saved to ~/.mcp-stealth/screenshots/.

Args:
    filename: output name (default timestamped)
    full_page: stitch the entire page height (slower, larger file)
    return_base64: append the base64 body (for vision models). Refused, with the path and advice, when the
        encoded body would exceed B64_INLINE_LIMIT.
    format: "auto" (from extension, default), "png" (lossless), or "jpeg" (smaller)
    quality: JPEG quality 1-100 (default 80), ignored for PNG
    region: clip to {x, y, width, height} in CSS pixels relative to the viewport (as getBoundingClientRect()
        and mouse_click_xy), NOT device/captured pixels; 2-5× faster for small crops. Or "changed" (crop to
        what changed since this tab's last picture; no picture when nothing did; the first call only
        records a baseline), "mark" (record one, no picture), "content" (trim the plain margin).
    region_selector: CSS selector to crop to; its bounding box is measured for you. Prefer it to `region`
        (no manual coordinates); it wins if both are given. With a list ("a, b") or any selector that
        matches several elements, the FIRST in document order is cropped, and the result names it (tag,
        id, classes, rect) and the match count.
    max_dimension: if width or height exceeds this (px), the image is resized proportionally (OpenCV
        INTER_AREA). The default 1920 stays under the 2000 px per-side limit of model image inputs, also
        for long full_page captures or hi-DPR emulation. 0 turns resizing off. It is applied after `scale`
        and wins: a scaled region larger than max_dimension is shrunk back, and the result says so (pass
        max_dimension=0 to keep the enlarged size).
    scale: for `region` or `region_selector` only: multiplies the captured resolution on top of the page's
        DPR, from 0.1 to 4 (default 1; outside that, or without a region, it is refused). scale=2 on a
        200x100 CSS px region at DPR 1 gives 400x200 px, rendered at that size and not stretched. The
        result names the scale and the output size. `screenshot_element` has `scale` too.
    within: [x, y, width, height] in viewport CSS pixels, for region="changed" only: compare only inside this
        box, so a change elsewhere (an animated ad, a clock) cannot be the one that is returned. The box is
        clipped to the area the baseline covers; one that does not overlap it is refused. The result names
        what it looked at.
    ignore_iframes: for region="changed" only: leave out the boxes of cross-origin iframes (ads, embeds,
        whose content a page script cannot read) from the comparison. Same-origin iframes are still compared
        (use `within` to leave one out). The result says how many boxes were left out. A change the diff
        drops for being under the minimum area (40 CSS px squared) is listed with its box, so a small real
        change is not lost silently: aim `within` at it.
    marks: True draws a box and a number on each clickable element in view (60 at most) and lists them. Number 7 is
        ref e7, so click(ref="e7"), fill(ref="e7", ...) and hover(ref="e7") work at once, with no coordinates. For pages
        whose buttons have no useful text, or whose layout matters. Works for the whole viewport, a region and
        region_selector, not with full_page or region="changed". Refs of an earlier browser_snapshot stay valid and the
        elements it listed keep their numbers. An element with something over it (a dialog, a sticky bar) gets no
        number, and the reply counts those, the ones past the limit and frames it could not read. Also numbered: an
        element that only has a script's listener for a press (click, mousedown, pointerdown), and one with
        draggable="true" or made draggable by jQuery UI or dnd-kit (listed as role=draggable). Not found: an element whose clicks are handled by a listener
        on something around it and that shows no pointer cursor; the box around it is numbered when it is small and holds
        nothing else to press. A canvas has no elements inside, so nothing in it is numbered.
