Hide a part of a site from yourself, or list what the person has hidden from you.

A page mask is a part of a site (a sidebar, a balance, an ad column) that no tool shows you: on a page
that matches it, screenshots, recordings and pixel searches draw it black, and text tools leave its text
out as "[masked: label]". Every result on such a page says how many parts were hidden. The person writes
masks in `mcp-stealth-chrome settings`; you may add one when they ask you to keep something out of your
sight. A mask you add stays until the person removes it: no tool removes or changes one.

action: "list" shows every mask, and what each matches on the open tab. "add" saves one.
site: for add, the host: `example.com` covers its subdomains too.
selector: CSS selector of the parts to hide (in every frame the snapshot walk reaches). Give selector or box.
box: [x, y, width, height] in CSS pixels of the viewport, for a part with no selector (an ad in a frame).
    A box is a place in the viewport: a full-page capture has no one place for it and is refused.
path: optional glob for the URL path (`/account/*`); the default is every path of the site.
label: a short name for the hidden part, shown in results. Do not put the hidden text in it.

A selector that matches nothing on a page of that site makes whole-page reads (a full screenshot, get_text
without a selector, describe_page, snapshots, scrapes) refuse there and name the mask, since the page may have
changed; reads narrowed to an area still work. evaluate, frame_evaluate and wait_for_function are refused on a
masked page unless you pass allow_on_masked_page=True, and HTTP tools refuse a masked site the same way,
because a script or a raw fetch can reach what the masks hide. Masks apply to what the browser shows; they do
not cover console, network, storage, cookie or saved-page tools, which are listed in the person's guide.
