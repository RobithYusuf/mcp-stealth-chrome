List profiles across EVERY Chrome-family browser on this system.

Chrome, Chromium, Edge, Brave, Vivaldi, Opera and Arc are all surveyed —
people commonly keep their real logged-in sessions in Brave or Edge while a
near-empty Chrome sits alongside, and reporting only the first browser found
would hide exactly the profiles worth cloning.

Each profile reports a `cookies_kb` figure: a profile with kilobytes of
cookies has real sessions, one with ~0 has never been used for anything.

Args:
    browser: restrict to one browser id (e.g. "brave", "chrome", "edge").
        Omit to survey them all.

Reads each browser's 'Local State' JSON read-only — nothing is modified.
