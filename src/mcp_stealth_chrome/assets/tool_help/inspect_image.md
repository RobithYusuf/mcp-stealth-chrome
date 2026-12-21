Fetch an image's NATIVE bytes, not a screenshot of a page showing it (screenshot() of an opened PNG is a
browser window with the asset scaled inside). The bytes are fetched in the page (`fetch` with the
session's cookies, so authenticated assets work), and the result reports what they actually are.

Args:
    url: absolute or page-relative image URL. Local files must be under screenshots/ or assets/.
    selector: CSS selector of an <img> (or any element with src/href) to read the URL from; also reports
        displayed vs native size.
    tab: tab index to read from without switching to it
    filename: name under ~/.mcp-stealth/assets/ (default derived from the URL)
    fit: "none" (default) saves the bytes byte-for-byte, so the result's checksum is that of the file and
        of the asset: nothing is resized, re-encoded or re-compressed. fit="contain" lets the inline copy
        be downscaled to max_dimension, never the saved file.
    max_dimension: longest side for the inline copy when fit="contain"
    output: "artifact" (default), "inline_image", "path", or "base64"
    max_bytes: refuse assets larger than this rather than marshalling them through CDP

Returns: source URL, HTTP status, MIME (from the bytes, not just the header), native width×height, byte
size, sha256, and the saved path.
