# Settings (settings.py)

Part of the agent guide: [AGENTS.md](../../AGENTS.md) says when to read this. Its rules bind like the rest of the guide. Add what you learn about this topic here, not to AGENTS.md.

- The person's preferences are `settings.SETTINGS` (`agent_overlay`, `overlay_bar`, `overlay_light`, `overlay_lock`,
  `agent_cursor`, `overlay_hide_after`, `dock_icon`, `chrome_prompts`, `antibot_tripwire`, `antibot_rules`, `upload_files`), read at call time from the
  environment, then `~/.mcp-stealth/settings.json` (`MCP_STEALTH_SETTINGS`, else `data_root()`), then the default. An
  MCP config is the explicit choice of whoever set up that server, so it wins; the file holds what the person picks in
  the overlay's menu or with `mcp-stealth-chrome settings` (list, set, reset). The developer chose this split over
  everything in the environment (20 Nov 2026): a look-and-feel choice should not need an MCP config edit and a
  restart.
- `upload_files` defaults to `safe`, a developer decision on 5 December 2026 that prioritizes convenience while refusing likely secrets before any local path is handed to a page. It checks both the requested path and its resolved target, including symlinks: hidden folders under home, `~/Library`, the server data folder, protected credential filenames, and most paths outside home are refused. `anywhere` preserves the old unrestricted behavior and must be chosen explicitly when a protected file is intentionally uploaded.
- Only settings a person would change go there; paths, limits, test switches and API keys stay environment variables
  (the README's collapsed "Advanced and internal variables"); an API key may also be in the macOS Keychain (below). A new personal switch is a `Setting` read through
  `settings.get`, never `os.environ` directly, or the file and the menu silently do nothing for it.
- A value that does not parse is skipped with a note (`resolve`), never applied. The file is read with `O_NOFOLLOW`,
  only as a regular file owned by this user, else as no settings. It is written 0600 in a 0700 folder through a fresh
  `O_EXCL` file and `os.replace`, never through a link, under an flock on `.settings.json.lock` that both writers take
  (`settings._one_writer`, the overlay's `write_settings`): without it the second rename dropped the first writer's
  choice (75 of 120 lost in the test).
- The overlay applies `overlay_bar`, `overlay_light`, `overlay_lock`, `overlay_hide_after` and `agent_cursor` from the
  file as they change; a value the environment fixed arrives in `fixed` and wins. The menu's cursor item saves
  `agent_cursor`; the bar's arrow button toggles the cursor for that browser alone, and an unchanged file never undoes
  it.
- `server_status.settings` lists each value and its source (`default`, `file`, `env <NAME>`): a setting that "does not
  change" is usually fixed by an environment variable.
- `_agent_overlay.py` has its own copy of the reader and the order (it runs with `-I` and imports nothing of the
  package); `tests/test_settings.py` takes those functions out of its source with `ast` and checks they decide as
  `presence.style()` does. `tests/conftest.py` points `MCP_STEALTH_SETTINGS` at the run's own file, keeping the
  developer's preferences out of every test.
- `chrome_prompts` is off by default. It writes only `credentials_enable_service`, `profile.password_manager_enabled`, and `signin.interception_enabled`; in a profile thrown away at close (`persistent=False`, `privacy=True`) also `profile.password_manager_leak_detection`, never in one that is kept: that window is a security warning for the person. It does not write `signin.allowed`, because that setting can change headers sent to Google. The writer records a marker per sub-profile, skips caller-supplied `user_data_dir` and profiles held by another process, and restores only values it still owns when the setting is switched on.
- Measured 5 December 2026 with one request to `https://accounts.google.com/v3/signin/identifier`: the request carried 28 headers with and without these preferences. The headers matched except for the per-profile `device_id` in `X-Chrome-ID-Consistency-Request`; both carried `signin_mode=all_accounts`. Page credential APIs were identical. The measured APIs included `navigator.credentials`, `PasswordCredential`, `IdentityCredential`, and `FederatedCredential`.
- For `persistent=False`, nodriver supplies a temporary folder through `config.user_data_dir`; both `browser_launch` and `spawn_browser` write the three preferences there. This must not be changed to a privacy profile. A prior attempt caused 24 test failures and wrote into the real `~/.mcp-stealth` data folder. For that folder the writer reads the lock but not the process list (`temporary`): three reads at 90 ms each asked about a random name nobody else can know.
- `antibot_tripwire` is a choice (pause, warn, off; default pause), read once per look together with
  `antibot_rules` (one read of the file for both). Off reads no page at all.
- `antibot_rules` is the one setting of kind "rules": a JSON object `{"example.com": {"url": ["^/verify/"], "text":
  ["Verify to continue"]}}`, in the file as an object and in `MCP_STEALTH_ANTIBOT_RULES` as JSON text. `url` holds
  regular expressions searched in the path and query, never the host; `text` holds words of the page, any case, read
  only on that host; a host covers its subdomains. `settings.parse_rules` refuses the whole value when any part is
  wrong (an unknown key, an empty list, a regex that does not compile, more than 50 hosts, 20 patterns a list or 200
  characters a pattern): a rule taken in half would stop runs, or miss pages, in ways nobody asked for. `settings
  list` shows it as "N hosts"; the overlay's menu does not show it.
- `tools` is a discovery-only setting. Its default `all` advertises all registered tools. Otherwise it accepts one or more comma-separated group names (`core`, `browse`, `research`, `stealth`, `debug`, `profiles`); unknown or empty groups refuse the whole value and leave `all` effective. Naming any group includes `core`. `StealthMCP.call_tool` does not enforce this list, because an older client may call a hidden tool and batch/workflow steps intentionally retain the complete registry.
- `extensions` is the one setting of kind "paths": a tuple of absolute folders (a JSON list, its text, one path, or
  os.pathsep-separated in the environment), at most 20, refused whole when any entry is not absolute. Existence is
  checked at launch, not here, and each launch names every folder it did not load. It is the only way to load an
  extension: `--load-extension` and its kind in `extra_args` are refused, because a page can steer the agent's
  arguments, and only the person writes settings (`test_no_tool_can_write_the_settings` fails on a tool that does).
- What a tool can write must not become extension code (OMP review, 10 Dec 2026): every output tool writes inside the
  data folder at a caller-chosen filename (`confined_output_path` keeps it inside its root, not away from a listed
  folder), so a listed folder whose resolved path is inside the data folder is refused, and so is the whole list when
  it came from a settings file below the data folder's top level. The default file, directly in the data folder, is out
  of every output root's reach. A browser that was already running (reuse, reattach) is not given the list again, and
  the result says so (`extensions.not_reloaded_note`). A tripwire pause replaces a launch result, so it carries the
  launch's notes (`launch_notes`): before, extensions, the proxy relay and the ad blocker went unsaid on a pause.
- "Inside the data folder" is decided by name and by identity (`os.path.samestat` on the folder and each parent):
  APFS is case-insensitive and `Path.resolve()` keeps the case it was given, so `.../DATA/exports/ext` passed a
  name-only check against `.../Data` (OMP review round 2; the mutation that drops the identity check fails
  `test_a_case_variant_of_the_data_folder_is_still_the_data_folder`). `_launch_result` returns a pause before
  `_tripwire_render`, so it appends the launch notes itself.
- A person's regex is matched only against the first 8192 characters of path+query. Python's `re` has no time limit; this bound limits the input cost, but does not make pathological patterns safe on every shorter input.
- `page_masks` is a list setting (`kind` "masks"). Only `settings.add_page_mask` (append) is reachable from a tool, and only `tools/page_mask.py` calls it; removal is the person's `settings masks remove N`. A bad entry hides its whole site, not nothing. See `page-masks.md`.

## Keys and proxy logins in the Keychain (keys.py)

- `mcp-stealth-chrome keys` keeps API keys and the login of an instance's pinned proxy in the login Keychain, through
  `/usr/bin/security`: an item that program makes is one it reads back with no dialog, whatever Python runs the server.
  The value goes in over stdin (`security -i`, `-X` hexadecimal), since a command line is readable by every account.
  `security -i` does not report a failed command in its exit code, so `_store` reads the item back.
- The environment wins, and a key from the Keychain goes only to the address kept beside it or the provider's default.
  `OPENAI_BASE_URL` in the environment with no key there is an error, not a place to send the Keychain's key.
- A pin with `proxy_login: keychain` holds its proxy without the login. The item names that proxy, so `identity_pin`,
  which an agent calls, cannot send the login to another host: another proxy drops the mark, and a pin edited by hand
  does not match the item. A login that cannot be read refuses the launch.
- No tool writes or shows these (`test_no_tool_can_write_the_keychain`). Another data folder has a service name of its own.
- Tests never reach the real Keychain: `tests/conftest.py` sets `MCP_STEALTH_SECURITY_TOOL` to a stand-in.
  `MCP_TEST_REAL_KEYCHAIN=1` runs the one test that writes, reads and removes an item of its own there.
