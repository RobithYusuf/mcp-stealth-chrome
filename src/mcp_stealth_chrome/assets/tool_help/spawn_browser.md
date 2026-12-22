Create a named browser instance running in parallel with main, with its own profile, cookies, tabs and
logs, for multi-account scraping or isolated sessions; switch_instance(id) routes later tool calls to it.
A headed instance the person quits, or whose windows are all closed, is ended by the server, and later
calls on it say so.

Args:
    instance_id: unique name (e.g., "scraper_1", "acct_alice")
    idle_timeout_seconds: auto-close after idle (0 = never, default 600s)
    profile_dir: override profile path (default: ~/.mcp-stealth/profiles/<id>/)
    desc: natural-language purpose used to find the instance by meaning later
    fingerprint: user_agent/accept_language/platform/timezone/geolocation/webrtc/dnt/screen overrides (see identity_pin)
    privacy: empty profile deleted when closed; the identity stays the real browser and machine unless
        fingerprint overrides it. To use a logged-in account, leave this off
    restore_tabs: as browser_launch(restore_tabs=True): reopen the tabs it had when last closed
    keep_alive: as browser_launch(keep_alive=True): left running when this server exits, and a later
        spawn_browser or browser_launch on the profile reattaches. The idle timeout applies while a server
        holds it
    browser: "chrome" or "brave"; left out, the instance's identity pin (identity_pin(browser=...)),
        else Chrome. A Brave profile defaults to ~/.mcp-stealth/brave-profiles/<id>/
    vertical_tabs: "left", "right" (Brave only) or "off"
    block_ads: as browser_launch(block_ads=True); None leaves it
    brave_lean: Brave only (None: lean on a profile this server made empty, True: lean, False: as it ships)
    agent_overlay: the light, bar and Take over on this window (macOS, headed; None follows the
        agent_overlay setting)
    record_audio: as browser_launch(record_audio=True): record_start(audio=True) can record the sound and
        record_start(method="tab_capture") the tab through Chrome's own capture;
        any page in this instance can then capture its own tab without asking
    other args: same as browser_launch

A visible window opens where this instance's window was when it was last closed, unless extra_args has --window-position.
