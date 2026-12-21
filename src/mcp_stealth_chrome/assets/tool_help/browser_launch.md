Launch stealth Chrome via nodriver, on a persistent profile by default.

The initial navigation commit is bounded by 30 seconds by default. If the page has not committed,
the server stops the load and says whether that stop was confirmed; if it cannot confirm the stop,
the result says the tab may still be loading. A response that arrives just after the bound and is
proved loaded is reported as success with a note. Load completion remains best-effort.

The result names the profile actually used (actual_profile, session_state_source) and what the first load
observed (final_url, redirect_chain, status, ready_state). After a redirect, read final_url.

Args:
    url: initial URL to load
    headless: run without UI (many sites detect headless, so prefer False). A visible window opens behind
        the app in use and does not take the keyboard; a click that calls window.open brings Chrome forward
        for about 130 ms. With the dock_icon setting (macOS; `mcp-stealth-chrome settings` or
        MCP_STEALTH_DOCK_ICON=1; off by default) a visible browser on a new profile runs from Google Chrome
        Beta with the project icon (Brave Beta, with its own, for browser="brave"); without Beta, or on a
        profile Beta must not open, the result says why. If the person quits it (Cmd+Q, Dock > Quit) or
        closes every window, the server ends it within seconds and the next call says so and why: call
        browser_launch again. tab_close on the last tab does not.
    proxy: "http://host:port", "socks5://host:port", or either with user:pass@. Chrome cannot send a
        proxy login, so one with a login goes through a local relay that adds it (the result names it)
        and ends with the browser; a refused login fails the page, never sends it without the proxy.
    user_agent: override UA string
    window_width, window_height: viewport size
    persistent: reuse ~/.mcp-stealth/profile (the "main" instance; others get ~/.mcp-stealth/profiles/<id>).
        Unset means True, except under testing_mode: a throwaway profile unless persistent=True is passed.
    lang: browser language
    extra_args: additional Chromium flags. A camera test: --use-fake-device-for-media-stream and
        --use-file-for-fake-video-capture=<file.y4m>, then set_permission (its docstring has the details);
        --use-fake-ui-for-media-stream grants the camera and microphone to EVERY page with no prompt.
    storage_state_path: load cookies/localStorage from JSON before first nav
    testing_mode: 2-5× faster start and navigation for perf/regression tests: no image loading, background
        throttling dampers, translate, notifications or media autoplay. WARNING: less stealth, not for
        anti-bot work (sites can read missing images as automation).
    auto_verify: True (default) detects a Cloudflare / Turnstile challenge after the first load and clicks
        its checkbox through CDP: at most 2 attempts, ~6s, never a loop. False opts out.
    user_data_dir: an EXISTING profile root, e.g. "~/Library/Application Support/Google/Chrome" (~ expands),
        instead of persistent and the MCP profile. Its Chrome MUST be closed first: a locked profile is
        refused with the PID holding it.
    profile_directory: with user_data_dir, the sub-profile in it (e.g. "Profile 21"; default "Default"), to
        drive one persona without cloning. list_chrome_profiles lists them.
    fingerprint: overrides over a pinned identity for this launch: user_agent, accept_language, platform,
        timezone, geolocation ("lat,lon[,accuracy_m]"), webrtc (Chrome's ip_handling_policy), dnt ("1"/"0"),
        screen ("WIDTHxHEIGHT", headless only). The language, webrtc and dnt are written into the profile, the
        timezone given to the browser process (see identity_pin).
    privacy: an empty profile, deleted when the browser closes: no history, logins or cookies are present
        or kept. The identity stays the real browser and machine unless fingerprint overrides it. A proxy
        pool (a|b) picks one member. Not with user_data_dir. For a logged-in account leave it off (the
        default keeps logins); persistent=False with privacy=False tries something without saving a login.
    profile_conflict: when another Chrome holds the profile: "fallback" (default) uses a separate
        per-process profile and says so; "fail" refuses with the holding PID; "clone" launches from an
        integrity-checked read-only copy. Nothing on disk is deleted or overwritten.
    expect_url, expect_status: validate the first load, as in navigate(); an unmeasured value fails. A
        verification page there answers as in navigate (antibot_tripwire), the browser left running on it.
    profile_mode: "light": no images and no background Chrome services, saving memory and network on
        ordinary pages. Pages can notice the failed images (img.naturalWidth stays 0) and layout or vision
        tools see none, so keep "default" on bot-protected sites or when the look matters.
    restore_tabs: reopen the tabs this instance had on this profile when this server last closed it
        (browser_close, close_instance, idle timeout, Quit, or the server's exit), behind the app in use,
        with the same tab selected. Without a url the first saved page loads in the first tab; with one,
        that page stays first and selected and the saved pages follow. The result lists each page as
        reopened (final URL, status) or failed (why), secret URL parameters masked, or says there was no
        saved list; it never fails the launch. Persistent profiles only (persistent=False and privacy=True
        keep no tabs). The list is ~/.mcp-stealth/window-state/<instance>-tabs.json, readable by you only;
        browser_close(forget_tabs=True) removes it.
    keep_alive: True leaves this browser running, tabs and page state included, when this server exits
        (client slept, reconnected or closed); the next browser_launch on the profile reattaches instead of
        starting another Chrome: "reattached to the running browser (pid N, K tabs)". It still ends on
        Quit, on browser_close after a reattach, and after MCP_STEALTH_KEEP_ALIVE_MAX_HOURS (24) with no
        server. Persistent profiles only: persistent=False and privacy=True ignore it and say so. Headless
        works too (an invisible Chrome holding memory). Not on Windows. Unset: False for a new browser,
        unchanged on a reattach. A reattach happens whenever a browser an earlier server of ours kept holds
        the profile, whatever this value; it never attaches to the person's own Chrome or one a live server
        drives.
    browser: "chrome" or "brave" (must be installed). Left out: the instance's identity pin
        (identity_pin(browser=...)), else Chrome; the result names a browser taken from the pin. Brave keeps its Shields (ads and trackers
        blocked), farbling (canvas and audio values differ per site and session) and identity
        (navigator.brave, userAgentData naming Brave). Its profiles: ~/.mcp-stealth/brave-profile (main),
        ~/.mcp-stealth/brave-profiles/<id> (others). A profile opens only in the browser that made it,
        since neither reads the other's cookies.
    vertical_tabs: "left", "right" or "off" writes the tab-strip setting into the profile before start;
        None (default) leaves it. "right" is Brave only, refused on Chrome.
    block_ads: block ad and tracker requests in every tab, popup, frame and worker (EasyList and
        EasyPrivacy, Brave's adblock-rust engine). Requests only: nothing in the page is hidden, so an ad
        can leave an empty box, and a page can notice the net::ERR_BLOCKED_BY_CLIENT failures. The lists
        download on first use into ~/.mcp-stealth/adblock, are checked at most daily and work offline from
        the last copy. The result says whether it is on (without a list: off and why, never a failed
        launch); server_status shows what was blocked. Does nothing on Brave, whose Shields block ads.
        None leaves it as it is; on a running browser True turns it on and False off, without a restart
        (tabs already loaded keep what they loaded until reloaded).
    brave_lean: Brave only (ignored on Chrome, said so when passed). True turns off what an agent does not
        use: Leo AI, VPN, Speedreader and Playlist for this process (--disable-features); P3A, the daily
        usage ping and Tor windows (Local State); toolbar and sidebar buttons, new tab widgets and
        sponsored images, Brave News, the wallet's page provider, and the Web Discovery, Wayback Machine
        and default-browser prompts (Preferences, written before launch into a profile seen free, never
        the person's own Brave folder). Shields, farbling, navigator.brave and the brands, vertical tabs,
        Safe Browsing, filter list updates, Rewards, Ads and the wallet page stay. None (default) does
        this only on a profile this server made empty; a user_data_dir, a clone or an older profile keeps
        its settings unless True is passed. False keeps Brave as it ships and undoes an earlier lean
        launch. The result says what was turned off and what was not; server_status shows it.
    agent_overlay: macOS, headed. Over the window: a light while the agent acts, a bar saying what it
        does, and a lock so a stray click or scroll never reaches the page. The bar's Take over hands the
        browser to the person; while they hold it, every tool that acts on or reads the page is refused,
        saying so, until they press Resume agent (wait_for_human waits for that). A key they press
        pauses the agent's input for a moment, and the result says so. request_human_help shows its
        request in the bar with Done. The bar can show the agent's cursor (agent_cursor setting, off).
        None (default) follows the agent_overlay setting, off unless set (`mcp-stealth-chrome settings`
        or MCP_STEALTH_AGENT_OVERLAY=1). Needs the os-cursor extra (PyObjC); without it, headless, or on a
        browser the person opened from the launcher, the result says it is off and why.
    record_audio: lets record_start(audio=True) record the tab's sound, and record_start(method="tab_capture")
        record the tab through Chrome's own capture (up to 60 frames a second at 4K). Chrome starts with
        --auto-accept-this-tab-capture, which accepts the tab-sharing prompt with no person; with it any
        page in this browser can capture its own tab (its picture and sound, also what other sites show
        inside it) without asking, so launch with it only to record. Chrome is not muted, so outside a
        recording a page's sound plays on the speakers. Refused with testing_mode or
        profile_mode="light", which mute Chrome.
