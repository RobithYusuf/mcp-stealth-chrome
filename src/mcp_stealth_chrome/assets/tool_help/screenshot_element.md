Capture exactly one element's box, correct for scroll and DPR.

`screenshot(region_selector=...)` also measures the element, but here the clip is built in page
coordinates (CDP's clip includes scroll), where a bare getBoundingClientRect() rect captures the wrong
strip on a scrolled page. The capture is checked against the requested box: one that comes back
viewport-sized fails and says so.

Args:
    selector: CSS selector for the element. Or pass `ref` from browser_snapshot.
    exact_bounds: clip to the element's exact border box (default). False rounds outward to whole CSS
        pixels and honours `padding`.
    padding: extra CSS px of context on each side (needs exact_bounds=False)
    scroll_into_view: scroll the element to the middle of the viewport first. Off-viewport elements capture
        correctly either way; it matters for lazy-loaded images and hover/sticky layouts.
    scale: multiplies the captured resolution on top of the page's DPR, from 0.1 to 4 (default 1; outside
        that is refused). The same option as `screenshot(region=..., scale=...)`.
    tab: tab index (from tab_list) to capture without switching to it. Chrome throttles background
        renderers, so a background tab may hand back its last painted frame.
    output: "artifact" (default: compact text + a resource link), "inline_image" (an MCP image block),
        "path", or "base64".

Returns the saved path, the native pixel size, the CSS box, and the checksum.
