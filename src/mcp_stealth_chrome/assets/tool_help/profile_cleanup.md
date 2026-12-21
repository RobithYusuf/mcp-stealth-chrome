Reclaim profile disk space. A preview unless confirm=True. Irreversible when it runs.

Args:
    action:
        clear_cache: delete regenerable caches from a profile that is not in
            use. Cookies, logins, local storage and preferences stay.
        remove_fallback: delete a whole profile-pid<N> directory. Refused for
            main or named profiles, or while the directory or its owner is live.
            Any login made inside that profile goes with it, and so does the tab
            list saved for it (restore_tabs).
    names: exact names from profile_report. There is no "all", so nothing gets
        deleted that was not named.
    confirm: False (default) reports what would happen and deletes nothing.

Only pass confirm=True when the person explicitly asked for this deletion.
