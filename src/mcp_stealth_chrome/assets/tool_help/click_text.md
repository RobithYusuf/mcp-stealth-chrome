Find and click the element whose text matches, and report what really happened.

Args:
    text: text to match
    exact: True for exact match, False (default) for fuzzy best-match
    verify: compare a page fingerprint before/after and say so when nothing
        changed (default True). This is what distinguishes a real click from
        one that was dispatched into a void.

Never claims success on finding alone: if the element is obscured, hidden,
disabled or off-viewport, this does not pretend otherwise — it first looks
for another element carrying the same text that IS reachable (scrolling it
into view if needed), and only errors, naming the blocker, when there is
genuinely nothing clickable.
The text is what a person reads: the element's text or a button's value, and in fuzzy mode also aria-label,
placeholder, title and alt. A class or id that holds the word does not count ("Login" pressed a logo of class
login_logo). Any white space matches any other, a no-break space included. An item scrolled out of the box it is
in (a long menu) is scrolled into view first, never pressed through that box.

An option of a list box (`<select multiple>` or `<select size=4>`) is scrolled to and clicked like any item, and the text
of an option in a closed dropdown is refused with a pointer to select_option.
