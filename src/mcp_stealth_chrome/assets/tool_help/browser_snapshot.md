Ref-indexed list of the interactive elements on the active tab.

Reaches into iframes (cross-origin too) and open shadow roots, marked `frame=fN` / `shadow`; their refs
work like any other. Closed shadow roots cannot be measured. A field carries its label as label="..."
(from <label for>, a label around it, or aria-labelledby); name_contains matches it. Rows that would print
the same get in="..." (nearest region or heading, or those of their iframe); the options of an open list with
no ARIA roles show as `role=option?` (guessed), with refs that click like any other. An element with no role or
tabindex that shows a pointer cursor its parent lacks, or has an onclick, shows as `role=clickable?` with
`at=x,y` (its middle): a checkbox drawn as a div, the tiles of a grid. Not for a box over 40% of the viewport,
one that holds interactive elements or three or more alike pointer children, or anything inside a button or
link; at most 60. Ad and tracker frames (a fixed host list) are counted in one line, not walked.

Refs (e0, e1, ...) live on the server, mapped to CDP node ids; the snapshot runs in an isolated world and
writes nothing to the page. EVERY snapshot replaces all refs; a superseded ref, or one whose element is
gone, fails saying so instead of hitting the wrong element. The report states matched / measured /
eligible / returned / omitted for the walk that made the list, so a filtered result never reads as
"this page has nothing on it". The filters below compose (all given ones apply together), and nothing
is left out in silence.

Args:
    mode: "interactive_compact" (default): full fidelity minus non-interactive elements with no accessible
        name (a nameless ``<img alt="">``) and the row of a label whose field is listed, each drop counted.
        "full": same shape as mcp-camoufox, keeps those. "fast": reduced selector, no getComputedStyle,
        minimal attrs (2-3× faster, less per element). "viewport": full fidelity, only elements inside the
        current scroll viewport (pair with scroll to read segment by segment).
    diff_from_last: True (default) caches the DOM hash per tab and per option scope; when the same scope
        on the same document and URL hashes the same, the list is not re-serialized. A reload or a return
        to the same URL never reports "unchanged": the refs held died with the old document.
    delta: True (default) prefixes elements added or changed since this tab's previous snapshot in the same
        scope with ``*``. A scope's first snapshot marks everything.
    max_elements: cap on returned elements; 0 = no cap. Elements past it are counted as `omitted`.
    container_selector: measure only inside the elements matching this CSS. Matching nothing is reported
        as an empty scope, not an empty page. Invalid CSS is an error (`:has-text()` is Playwright, not CSS).
    viewport_only: drop elements fully outside the current viewport.
    role: comma-separated roles to keep, explicit or implicit ("button,link"); "clickable" keeps only the
        guessed role=clickable? rows, "option" the guessed options.
    name_contains: case-insensitive substring of the accessible name (aria-label / alt / title / text /
        value / placeholder).
    include_hidden: also return elements that are not rendered, marked `hidden` (counted either way).
    include_frames: False measures the main frame only. max_elements covers the whole page, main frame
        first; viewport_only judges frame content against its own frame's viewport.
    changes_only: True returns only what differs from this tab's previous snapshot with the same filters:
        elements added (+), changed (~, with what changed) and gone (-), a count of the unchanged ones,
        and new text on the page (alerts and statuses first). The cheap way to read the outcome of an
        action. Unchanged elements keep their refs. With no earlier snapshot or after a navigation or
        reload, and when the full list is shorter, the full list comes back with the reason.
        diff_from_last and delta are ignored.

A select shows its choice as chosen="..." (several for a multiple select). In a list of cards, in="..." is the heading of
the card that holds the element.

A checkbox, radio button or file field that is hidden and drawn by its label is listed as that label, with the field's
type and state: `[label] type=checkbox "Ponies" checked`. Click it by its ref. `beside="..."` is the text next to a box
that has no name of its own: a guess from the page's layout, not a label.
