<div align="center">

<img src="https://raw.githubusercontent.com/RobithYusuf/mcp-stealth-chrome/main/docs/images/icon.png" alt="MCP Stealth Chrome icon" width="140">

# MCP Stealth Chrome

An MCP server with 191 tools that gives an AI agent a real Chrome browser and an HTTP client with Chrome's TLS fingerprint.

[![PyPI version](https://img.shields.io/pypi/v/mcp-stealth-chrome.svg)](https://pypi.org/project/mcp-stealth-chrome/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org)
[![CI](https://github.com/RobithYusuf/mcp-stealth-chrome/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/RobithYusuf/mcp-stealth-chrome/actions/workflows/ci.yml)

<p align="center"><a href="#install">Install</a> · <a href="#test-results">Test results</a> · <a href="#usage-examples">Usage</a> · <a href="#profiles-and-launch-options">Launch options</a> · <a href="#tools">Tools</a> · <a href="#limits">Limits</a> · <a href="#configuration">Configuration</a></p>

</div>

It drives Chrome over CDP with [nodriver](https://github.com/ultrafunkamsterdam/nodriver), so there is no WebDriver and the identity stays that of your real browser and machine. Requests that need no browser go through [curl_cffi](https://github.com/lexiforest/curl_cffi), which is much lighter than rendering a page. Search and page reading work without an API key.

Use the browser when a page needs JavaScript, a login or a person looking at it. Use HTTP when you only need the data.

## What it can do

| | Feature | What you get |
|--|---------|--------------|
| ✅ | Real browser | Chrome or Brave over CDP with real mouse and key input. No WebDriver, and the identity is your real browser and machine |
| ✅ | Honest results | A click says whether the page changed and names what covers a blocked element. Nothing reports success on a guess |
| ✅ | Small page reads | `browser_snapshot` and `describe_page` return compact refs an agent can act on, reaching into iframes and shadow roots, closed ones too |
| ✅ | HTTP without a browser | `http_request`, `scrape_markdown` and `smart_fetch` send the TLS fingerprint of Chrome, Firefox or Safari and can reuse the browser's cookies |
| ✅ | Search and research | `web_search`, `deep_research`, `site_search`, `github_read` and `youtube_read`, with no API key |
| ✅ | Logins that last | A kept profile, saved sessions, and cloning a profile from your own browser. Passwords and cookies are hidden from tool output by default |
| ✅ | Several browsers | Instances side by side, each with its own profile, tabs and logs |
| ✅ | Stays out of your way | A visible browser opens behind the app you are using and does not take the keyboard |
| ✅ | Anti-bot help | Detection of the protection in use, Turnstile and reCAPTCHA tools, and handing over to a person when needed |
| ✅ | Options per launch | Keep the browser open after the agent ends, reopen the last tabs, block ads, vertical tabs, a throwaway profile |
| ✅ | Tutorial videos | `record_start` and `record_stop` write an MP4 of the active tab, with a ring where the agent clicks and a caption for each step, and with `audio=True` the tab's sound, DRM video included. `method="tab_capture"` records through Chrome's own encoder at up to 60 frames a second at 4K. Passwords and secret fields never appear in a caption |
| ✅ | Debugging | Network capture, request interception, HAR and curl export, console, performance traces |

Works with Claude Code, Cursor, Codex, Gemini CLI, OpenCode, Droid and other MCP clients, on macOS, Linux and Windows.

## Install

You need [uv](https://docs.astral.sh/uv/) and Chrome or Chromium. uv takes care of Python 3.11+.

| OS | uv | Chrome |
|----|----|--------|
| macOS | `curl -LsSf https://astral.sh/uv/install.sh \| sh` | `brew install --cask google-chrome` |
| Ubuntu or Debian | `curl -LsSf https://astral.sh/uv/install.sh \| sh` | `sudo apt install -y google-chrome-stable` |
| Windows | `powershell -c "irm https://astral.sh/uv/install.ps1 \| iex"` | `winget install Google.Chrome` |

Then add the server to your client. For Claude Code:

All projects:

```bash
claude mcp add stealth-chrome --scope user -- uvx mcp-stealth-chrome@latest
```

Current project only:

```bash
claude mcp add stealth-chrome -- uvx mcp-stealth-chrome@latest
```

Other clients:

<details>
<summary><b>Claude Desktop</b></summary>

Edit the config file, then restart the app:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`
- Linux: `~/.config/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "stealth-chrome": {
      "command": "uvx",
      "args": ["mcp-stealth-chrome@latest"]
    }
  }
}
```
</details>

<details>
<summary><b>Cursor</b></summary>

Use `~/.cursor/mcp.json` for all projects, or `.cursor/mcp.json` in one project:

```json
{
  "mcpServers": {
    "stealth-chrome": {
      "command": "uvx",
      "args": ["mcp-stealth-chrome@latest"]
    }
  }
}
```
</details>

<details>
<summary><b>Windsurf</b></summary>

Use `~/.windsurf/mcp.json` for all projects, or `.windsurf/mcp.json` in one project:

```json
{
  "servers": {
    "stealth-chrome": {
      "command": "uvx",
      "args": ["mcp-stealth-chrome@latest"]
    }
  }
}
```
</details>

<details>
<summary><b>VS Code (Continue, Cline, Kilo Code)</b></summary>

Use your VS Code settings or `~/.continue/config.json` for all projects, or `.vscode/mcp.json` in one project:

```json
{
  "mcpServers": {
    "stealth-chrome": {
      "command": "uvx",
      "args": ["mcp-stealth-chrome@latest"]
    }
  }
}
```
</details>

<details>
<summary><b>Zed</b></summary>

Open Settings, then Extensions, then MCP Servers, or edit `~/.config/zed/settings.json`:

```json
{
  "context_servers": {
    "stealth-chrome": {
      "command": {
        "path": "uvx",
        "args": ["mcp-stealth-chrome@latest"]
      }
    }
  }
}
```
</details>

<details>
<summary><b>Codex CLI</b></summary>

Add to `~/.codex/config.toml`:

```toml
[mcp_servers.stealth-chrome]
command = "uvx"
args = ["mcp-stealth-chrome@latest"]
```
</details>

<details>
<summary><b>Gemini CLI</b></summary>

Add to `~/.gemini/settings.json`:

```json
{
  "mcpServers": {
    "stealth-chrome": {
      "command": "uvx",
      "args": ["mcp-stealth-chrome@latest"]
    }
  }
}
```
</details>

<details>
<summary><b>OpenCode</b></summary>

Add to `~/.config/opencode/opencode.json`:

```json
{
  "mcp": {
    "stealth-chrome": {
      "type": "local",
      "command": ["uvx", "mcp-stealth-chrome@latest"],
      "enabled": true
    }
  }
}
```
</details>

<details>
<summary><b>Factory Droid</b></summary>

Add to `~/.factory/mcp.json`:

```json
{
  "mcpServers": {
    "stealth-chrome": {
      "type": "stdio",
      "command": "uvx",
      "args": ["mcp-stealth-chrome@latest"]
    }
  }
}
```
</details>

<details>
<summary><b>Oh My Pi (omp)</b></summary>

Add to `~/.omp/agent/mcp.json`:

```json
{
  "mcpServers": {
    "stealth-chrome": {
      "type": "stdio",
      "command": "uvx",
      "args": ["mcp-stealth-chrome@latest"]
    }
  }
}
```
</details>

See [docs/INSTALL.md](docs/INSTALL.md) for verification and troubleshooting.

### Claude Code skill

The package carries a Claude Code skill that teaches an agent how to use these tools: launching on the right profile, reading pages before acting, what each result means, working with the person through the overlay, and which bot checks to solve or hand over.

```bash
uvx mcp-stealth-chrome install-skill            # into ~/.claude/skills (or $CLAUDE_CONFIG_DIR/skills)
uvx mcp-stealth-chrome install-skill --project  # into ./.claude/skills for one project
```

Then type `/stealth-chrome` in a new Claude Code session; agents also load it on their own when a task needs the stealth browser. A copy you edited is not replaced unless you pass `--force` (the old one is kept as `SKILL.md.bak`). The skill names no AI model and holds no key: CAPTCHA tools use the vision provider you configure yourself.

### Optional extras

| Extra | Needed for | In your client config |
|-------|------------|-----------------------|
| `os-cursor` | `solve_turnstile_oscursor`, `agent_overlay` | `"args": ["mcp-stealth-chrome[os-cursor]@latest"]` |
| `adblock` | `block_ads` | `"args": ["mcp-stealth-chrome[adblock]@latest"]` |
| both | | `"args": ["mcp-stealth-chrome[adblock,os-cursor]@latest"]` |

<details>
<summary><b>Permissions, other ways to install, and why they are optional</b></summary>

`solve_turnstile_oscursor` needs the optional `os-cursor` extra. On macOS, use `uvx 'mcp-stealth-chrome[os-cursor]'` in your client config (`"args": ["mcp-stealth-chrome[os-cursor]@latest"]`), or install it with `uv tool install 'mcp-stealth-chrome[os-cursor]'`. Then give the app or terminal that runs your client **Accessibility** and **Screen Recording** permission in System Settings > Privacy & Security. `server_status` shows under `os_cursor` whether this is ready. Windows and Linux backends exist but have not been field-tested.

`block_ads` needs the optional `adblock` extra, which installs Brave's adblock-rust engine: `uvx 'mcp-stealth-chrome[adblock]'` in your client config (`"args": ["mcp-stealth-chrome[adblock]@latest"]`), `uv tool install 'mcp-stealth-chrome[adblock]'`, or `pip install 'mcp-stealth-chrome[adblock]'`. It is not installed by default because the engine has no prebuilt package for Alpine and other musl Linux or for Windows on ARM, where installing it would need Rust. Without it, `block_ads=True` still launches, and the result and `server_status` say ad blocking is off and how to install the extra. Extras combine: `mcp-stealth-chrome[adblock,os-cursor]`.

</details>

## Test results

Sites change, so read these as results from the screenshots below and not as a guarantee.

| Site | What it checks | Result |
|------|----------------|--------|
| `bot.sannysoft.com` | Fingerprint tests | ✅ All passed |
| `browserscan.net/bot-detection` | WebDriver, Selenium, CDP, headless | ✅ All "Normal" |
| `arh.antoinevastel.com` areyouheadless | Headless Chrome | ✅ "You are not Chrome headless" |
| `2captcha.com/demo/cloudflare-turnstile` | Turnstile widget, with Cloudflare's test key | ✅ Checkbox reaches "Success!" with `click_turnstile` |
| `nopecha.com/demo/cloudflare` | Full-page "Just a moment..." challenge | ❌ `click_turnstile`: 0 of 3<br>✅ `solve_turnstile_oscursor`: 3 of 3 (one Mac, one IP) |
| `google.com/recaptcha/api2/demo` | reCAPTCHA v2 images | ✅ 5 of 5 runs with `solve_recaptcha_ai` |
| `tls.browserleaks.com` | JA3 and JA4 | ✅ Shows the JA3 of the browser it impersonates |

### Screenshots

<table>
<tr>
<td align="center" valign="top"><img src="https://raw.githubusercontent.com/RobithYusuf/mcp-stealth-chrome/main/docs/images/turnstile.jpg" alt="Cloudflare Turnstile widget showing Success" width="260"><br><sub>Cloudflare Turnstile</sub></td>
<td align="center" valign="top"><img src="https://raw.githubusercontent.com/RobithYusuf/mcp-stealth-chrome/main/docs/images/sannysoft.jpg" alt="bot.sannysoft.com fingerprint tests passing" width="260"><br><sub>bot.sannysoft.com</sub></td>
<td align="center" valign="top"><img src="https://raw.githubusercontent.com/RobithYusuf/mcp-stealth-chrome/main/docs/images/areyouheadless.jpg" alt="areyouheadless reporting not Chrome headless" width="260"><br><sub>areyouheadless</sub></td>
</tr>
<tr>
<td align="center" valign="top"><img src="https://raw.githubusercontent.com/RobithYusuf/mcp-stealth-chrome/main/docs/images/browserscan.jpg" alt="browserscan.net showing every category as Normal" width="260"><br><sub>browserscan.net</sub></td>
<td align="center" valign="top"><img src="https://raw.githubusercontent.com/RobithYusuf/mcp-stealth-chrome/main/docs/images/recaptcha.jpg" alt="reCAPTCHA v2 demo solved" width="260"><br><sub>reCAPTCHA v2</sub></td>
</tr>
</table>


<details>
<summary><b>Speed and size, measured</b></summary>

Measured in November 2026 on one Mac (M4 Pro, Chrome 157, headless, a throwaway profile), with both servers driven over MCP by the same script. The other server is Google's `chrome-devtools-mcp` 1.12.0. Each number is the median of 5 runs, or of 9 clicks. One machine and one day, so read the ratios, not the digits.

| What | This server | chrome-devtools-mcp |
|------|-------------|---------------------|
| Open a local page in a running browser | 63 ms | 131 ms |
| Open `en.wikipedia.org/wiki/Cat`, cached | 276 ms | 370 ms |
| Click a button that changes the page | 160 ms | 253 ms |
| Click a button that does nothing | 577 ms, says `NO page change detected within 450ms` | 262 ms, says it clicked |
| Click a button under an overlay | 88 ms, refuses and names the overlay | 252 ms, says it clicked; the overlay took the click |
| Click a disabled button | 89 ms, says it is disabled | 5.0 s, then a timeout |
| Fill a text field | 12 ms | 248 ms |
| Close the browser | 0.11 s | 0.11 s |
| Snapshot of a form with 158 elements | 2,181 tokens | 3,888 tokens |
| Snapshot of the Wikipedia page | 2,405 tokens for the first 100 elements, 100,127 for all | 225,658 tokens |
| Start the browser and load the first page | 1.07 s | 0.66 s |
| Memory with one page open | 941 MB in 10 processes | 585 MB in 6 processes |
| Tool definitions sent to the client | about 32,900 tokens for the 169 tools of 0.26.0, when this was measured | 7,300 tokens for 32 tools |

- ✅ Faster at opening pages, clicking, filling and reading, and smaller snapshots. A snapshot here lists what can be acted on; the other server's lists the whole accessibility tree including text, so the two are not the same content.
- ❌ Slower to start, heavier in memory, and its tool list costs a client that loads every definition about four and a half times as much. `profile_mode="light"` brought one page to about 630 MB in 7 processes, at the cost described under Speed, memory and disk.
- Tokens were counted with the `o200k_base` tokenizer as an estimate.
</details>

<details>
<summary><b>Cloudflare Turnstile</b></summary>

| Situation | Tool |
|-----------|------|
| Checkbox embedded in a page, such as a login or signup form | `click_turnstile` |
| Full-page "Just a moment..." challenge, on macOS, with the desktop free for up to a minute | `solve_turnstile_oscursor` |
| Full-page challenge where the mouse cannot be taken over, or on Windows or Linux | A saved session with `storage_state_load`, or `solve_captcha` (paid) |

`click_turnstile`, `verify_cf` and `auto_verify` click through CDP. When a challenge is still there afterwards, their result says so and names `solve_turnstile_oscursor`.

One call moves the checkbox from "Verify you are human" to "Success!". This demo uses Cloudflare's test sitekey and returns a dummy token, so it shows that the click lands on the widget. It does not show that a protected site lets you through.

- ✅ Finds and clicks the embedded widget (`.cf-turnstile`, `[data-sitekey]`, or a `challenges.cloudflare.com` iframe). Earlier runs also passed the `dash.cloudflare.com` login and `nopecha.com/captcha/turnstile`, not retested since
- ❌ `click_turnstile` does not get through Cloudflare's full-page "Just a moment..." challenge. On `nopecha.com/demo/cloudflare`, the click earned a `cf_clearance` cookie, but the page stayed at status 403, in 3 of 3 tries, one of them with the VPN off
- ✅ `solve_turnstile_oscursor` got the main browser through the same page in 3 of 3 tries: status 200, title "NopeCHA - CAPTCHA Demo", no challenge, checked from the main browser. Measured in November 2026 on one macOS machine with one home IP. It is not a claim about other sites, other IPs, or Windows and Linux
</details>

<details>
<summary><b>bot.sannysoft.com</b></summary>

`navigator.webdriver` is missing, WebDriver Advanced passes, Chrome and its plugins read as normal, and WebGL reports the real GPU.
</details>

<details>
<summary><b>areyouheadless</b></summary>

Antoine Vastel's public test reports "You are not Chrome headless" for a Chrome controlled by this server.
</details>

<details>
<summary><b>browserscan.net</b></summary>

Every signal it checks reads "Normal", including WebDriver, Selenium, CDP and headless Chrome.
</details>

<details>
<summary><b>TLS fingerprint</b></summary>

Measured at `tls.browserleaks.com`. Each impersonation shows the JA3 of the browser it names, and a plain Python client does not. Hashes change with browser versions.

```
httpx:                JA3 37f7d09ced1a845dc48872abc1a29d7b   python-httpx/0.28.1
impersonate=chrome:   JA3 f830262a93191fd695c65531282d5657   Chrome/146.0.0.0
impersonate=firefox:  JA3 6f7889b9fb1a62a9577e685c1fcfa919   Firefox/147.0
impersonate=safari:   JA3 ecdf4f49dd59effc439639da29186671   Safari/605.1.15
```
</details>

<details>
<summary><b>reCAPTCHA v2 images</b></summary>

Five runs in a row on Google's demo page, with a fresh profile and a vision model through an OpenAI-compatible API:

```
Run 1: passed, 2169-char token, tiles [3,4,7],        146 s
Run 2: passed, 2126-char token, tiles [0,2,4,7],       80 s
Run 3: passed, 2169-char token, tiles [1,2,4,8],      143 s
Run 4: passed, 2148-char token, tiles [1,4,5,6,8,9],  126 s
Run 5: passed, 2169-char token, tiles [0,3,4],         69 s
Average: 113 s
```
</details>

## Usage examples

An agent usually reads the page, then acts on the refs it got back:

```
browser_launch(url="https://example.com")
browser_snapshot()
click(ref="e3")
fill(ref="e5", value="hello")
```

Log in once by hand, then reuse the session headless. This is the most reliable way past a login wall, because the site sees a session it already trusts:

```
browser_launch(url="https://target.com/login")
# log in by hand in the window
storage_state_save(filename="target.json")
browser_close()

browser_launch(url="https://target.com/dashboard", headless=true,
               storage_state_path="~/.mcp-stealth/storage-states/target.json")
```

Log in with the browser, then fetch data over HTTP with the same cookies:

```
http_request(url="https://target.com/v1/data", impersonate="chrome", use_browser_cookies=true)
```

Run several accounts side by side, each with its own profile:

```
spawn_browser("account_2", url="https://target.com", headless=true)
switch_instance("account_2")
click(ref="e7")
switch_instance("main")
```

Closing the instance you are on leaves its name current: after `close_instance("account_2")` the next `browser_launch` starts `account_2` again on its own profile, and both results say so. Call `switch_instance("main")` first to go back to the main profile.

Find out what protects a page before choosing an approach:

```
browser_launch(url="https://unknown-site.com")
detect_anti_bot()
# {"detected": ["Cloudflare"], "recommended_tools": [...]}
```

See what a button would send on a real account, without sending it:

```
dry_run()
click(ref="e12")
intercept_log()
dry_run(enable=false)
```

## Profiles and launch options

| You want to | Use | Profile | Kept after closing |
|-------------|-----|---------|--------------------|
| Work with a logged-in account | `browser_launch()` | `~/.mcp-stealth/profile` | Logins, cookies, history, the list of open tabs |
| Try something without saving a login | `browser_launch(persistent=False)` | Temporary | Nothing |
| Start with no trace of this browser's past use | `browser_launch(privacy=True)` | Empty, under `privacy-profiles/` | Nothing, and the removal is checked |
| Use Brave instead of Chrome | `browser_launch(browser="brave")` | `~/.mcp-stealth/brave-profile` | As for Chrome, in a profile of Brave's own |

<details>
<summary><b>Privacy mode, identity overrides, cloning your own profile, the data folder</b></summary>

`privacy=True` starts from an empty profile, deletes it on close, and picks one proxy when you pass a pool (`a|b`). It does not change the identity. User agent, Chrome version, operating system, language and timezone stay those of the real browser and machine in every mode, since a made-up identity on a real engine contradicts itself. To use a logged-in account, leave privacy off.

You can override identity for one launch: `fingerprint={"user_agent": ..., "accept_language": ..., "platform": ..., "timezone": ..., "geolocation": ..., "webrtc": ..., "dnt": ..., "screen": ...}`. Fields you leave out stay real. Client hints and a missing `navigator.platform` are derived from the user agent so they agree with it, and `navigator.languages` comes from `accept_language` without the `;q=` weights.

Headless, and any launch with a `user_agent`, give the browser process that user agent. Shared and service workers then read an empty `fullVersionList` and `platformVersion` from `navigator.userAgentData` (measured, Chrome 158), while the page reads them in full. The server gives each such worker the page's user agent and client hints on its own connection before the worker's first script runs, so the page and all its workers agree. The launch result says how many workers it saw and how many got them, `server_status` reports it under `worker_identity`, and if that connection stops, the next tool result says so.

A proxy that needs a login works too: `proxy="http://user:pass@host:port"` or `socks5://user:pass@host:port`. Chrome itself cannot send a proxy login (measured: with one in `--proxy-server` it sent nothing to the proxy and the page failed), so the server runs a small relay on 127.0.0.1 that adds it, for that browser only, and the launch result says so. The relay ends when the browser closes. A refused login or an unreachable proxy fails the page; nothing goes out without the proxy. For a browser kept with `keep_alive=True` the relay moves to a small process of its own, so its pages keep loading through the proxy after the server exits; that process ends with the browser. To keep the login out of the pin file and the chat, see "Keys and proxy logins in the Keychain" under Settings.

One identity per account: `identity_pin(instance_id="shop1", proxy=..., geo_match=True)` keeps a proxy and the place it leaves from, and every later `spawn_browser(instance_id="shop1")` or `browser_launch` of that instance uses them. `geo_match=True` sends one HTTPS request to ipinfo.io through that proxy, then pins the timezone, language and geolocation of the exit address, and `webrtc="disable_non_proxied_udp"` so WebRTC goes nowhere but the proxy. A lookup that fails changes nothing, and a rotating proxy (`a|b`, `{session}`) is refused, since it has no single exit. `identity_pin(..., browser="brave")` also makes that account start in Brave when the launch leaves `browser` out; a `browser` passed to the launch wins, and the result says which applied. Brave and Chrome keep separate profile folders, so moving an account to the other browser starts it without its logins. `identity_show(all_instances=True)` lists every account's pin: browser, proxy (password hidden), pinned fields, exit address and whether it is running. What a page sees, measured on Chrome 158 and Brave 158:

- ✅ Timezone: the page, its workers and cross-site frames read the pinned zone. It is given to the browser process as `TZ`, since the CDP override alone left cross-site frames on the machine's zone. On Windows `TZ` is not set, so there cross-site frames keep the machine's zone.
- ✅ Language: written into the profile (`intl.accept_languages`), so the page and its workers read the same list. A CDP override alone reached the page and not its workers. A later launch without a language puts the profile's own setting back.
- ✅ Geolocation: what `navigator.geolocation` answers once a site is allowed to ask. No permission is given; the person still decides.
- ✅ WebRTC: the profile's `webrtc.ip_handling_policy`. The `--force-webrtc-ip-handling-policy` flag changed nothing a page sees.
- ✅ Do Not Track (`dnt="1"`): the profile's own setting, so the page reads `navigator.doNotTrack` "1" and every request carries `DNT: 1`, as in a Chrome where the person turned it on.
- Screen (`screen="1512x982"`): headless only, with a menu bar on macOS. A visible browser shows the real display, and the result says the pinned screen was not applied.
- Not changed: canvas, audio, WebGL, fonts, the visible screen and CPU stay this machine's. `hardwareConcurrency` can be overridden for a page but not for its workers, and a page can compare the two. Brave changes canvas, audio and CPU per site and per session by itself.

`fingerprint_audit()` compares the current page with dedicated and shared workers created from temporary blobs. A background tab in the same browser checks a service worker and same-origin and cross-origin frames on two loopback ports. It checks the tab's identity first, unregisters the worker and closes the tab. No service worker is registered on your site. The comparison covers the user agent, brands, full version list, platform and version, languages, timezone, CPU count and device memory. `critical` names each disagreement. A blocked or unavailable measurement goes under `not_checked`.

The report starts with `next` steps. It gives the launch mode, window and screen dimensions, WebGL vendor and renderer, notification permission consistency, plugin and MIME type counts, and the profile kind and cookie counts (current site and total, no values). A temporary or privacy profile starts cold. A cookie count does not prove a login or predict a score. The audit counts raw local WebRTC addresses and compares timezone and language with a saved `geo_match` lookup, without repeating it. It does not measure TLS, IP reputation, a passive TCP/IP fingerprint or behaviour over time. The local relay tunnels the browser's HTTPS traffic without changing its TLS handshake. `checked` lists observations, not a prediction of access. `elapsed_ms` includes any navigation requested with `url`.

To use logins from your own browser, `list_chrome_profiles` shows every Chromium-family browser on the machine and `clone_chrome_profile` copies one into an isolated profile. The source is only ever opened read-only. Caches are left out, and so are a profile's IndexedDB, Service Worker and File System folders, which some web apps use for their login (WhatsApp Web, Telegram Web): the result lists them under `not_copied`. For a profile you will use every day, pass `keep_site_data=True` to copy them too.

A browser started with `browser_launch` over stdio stays open until you close it, or until the server exits when its client goes away. `keep_alive=True` keeps it past that (see below). A browser left running by a server that was killed or crashed is taken over by the next launch on its profile, with its logins and tabs, instead of that launch falling back to an empty profile. When a launch does fall back (the profile is held by another session's browser, or by a Chrome this server did not start), the result starts with `WARNING: EMPTY FALLBACK PROFILE` and names who holds it. Instances from `spawn_browser` and browsers in HTTP mode close after `BROWSER_IDLE_TIMEOUT`.

Runtime data lives in `~/.mcp-stealth/`: `profile/`, `profiles/<id>/`, `brave-profile/`, `brave-profiles/<id>/`, `screenshots/`, `exports/`, `storage-states/`, `window-state/`, `keep-alive/`, `adblock/`, `brave-lean/`. An `app/` folder left by 0.13.0 is removed.
</details>

Options for one launch. Open one for the details:

| You want to | Pass |
|-------------|------|
| Keep the browser open after the agent ends | `keep_alive=True` |
| Reopen the tabs from last time | `restore_tabs=True` |
| Block ads and trackers in Chrome | `block_ads=True` |
| See when the agent drives the window, and take it over (macOS) | `agent_overlay=True` |
| Tabs in a side bar | `vertical_tabs="left"`, or `"right"` in Brave |
| Brave without Leo, VPN, P3A and the other extras (on by default for a profile the server made) | `brave_lean=True`, or `False` to keep Brave as it ships |
| Open the agent's browser from the Dock | `mcp-stealth-chrome install-launcher` |



<details>
<summary><b>Brave</b></summary>

`browser_launch(browser="brave")` and `spawn_browser(..., browser="brave")` run Brave instead of Chrome, from where Brave installs itself (`/Applications/Brave Browser.app`, `/usr/bin/brave-browser`, `Program Files\BraveSoftware`), or from `MCP_STEALTH_BRAVE_PATH`. Driven over CDP it stays Brave, measured on Brave 157.1.99.55:

- ✅ Shields blocks ads and trackers: a local page loading a script from an EasyList host had it blocked, where Chrome loaded it. A new profile fetches its filter lists first, about 11 to 12 seconds.
- ✅ Farbling: a canvas reads differently on each site and in each session, as in any Brave. Chrome reads the same everywhere. `fingerprint_audit` counts this as expected on Brave, not as a leak.
- ✅ The page sees Brave: `navigator.brave.isBrave()` is true and `userAgentData` lists Brave and Chromium with versions reduced to `157.0.0.0`, as Brave reports them. The identity override this server applies (headless, `lang`, `fingerprint`) keeps those, and never names Google Chrome there.
- Brave's profiles are its own: `~/.mcp-stealth/brave-profile` for main, `~/.mcp-stealth/brave-profiles/<id>` for others. A profile belongs to the browser that made it: Brave and Chrome keep cookies and saved passwords under different keys, so opening a Chrome profile with Brave, or a Brave profile with Chrome, is refused and the result names why. `clone_chrome_profile(browser="brave")` copies into `brave-profiles/<id>`, to launch with `browser="brave"`.
- `keep_alive=True` works for Brave as for Chrome. The next `browser="brave"` launch reattaches to a kept Brave, and a Chrome launch is never handed one (nor the reverse); the result says why a kept browser was not reattached.
- With the `dock_icon` setting on a visible Brave runs from Brave Beta (`/Applications/Brave Browser Beta.app`) with Brave Beta's own icon, which tells it apart from your Brave; the project icon is Chrome's. Otherwise on the same terms as Chrome Beta (see "Own Dock icon" below): only a profile Beta cannot damage, Beta missing means Brave with a note. Nothing is written into Brave Beta. `/Applications/Brave Browser.app` is never changed. Quit, `restore_tabs`, cookies kept across a close, and visible windows that stay behind the app in use work as they do for Chrome.
- Brave Beta is not on the access list of the "Brave Safe Storage" Keychain item that Brave created, so the first time Brave Beta needs it macOS asks you. Always Allow keeps its logins. Deny, or no answer, leaves it unable to read the profile's cookies, and it drops them (measured on a test profile: 3 cookies, then none). The launch result says this whenever Brave Beta runs.
- `server_status` reports under `brave` whether Brave is installed, where, and its version, and under `browser` which one is running.
- A profile whose maker cannot be told (it holds data, and its `Local State` and `Preferences` are missing, any of them is unreadable, or they disagree) is refused to both browsers. A `--user-data-dir` in `extra_args` is treated as the launch's profile folder and gets the same checks; naming two different folders is refused.
- `attach_to_chrome` tells Brave from Chrome by the process on that port, or `navigator.brave`, and says which. A browser it cannot tell (a wrapper, Edge, Vivaldi, or one on another machine without `navigator.brave`) is reported as such, and `fingerprint_rotate` and `emulate_device` then leave the client hints alone rather than name the wrong browser.
- Brave 158 handles cookies as Chrome 158 does: in a profile outside its own folder it cannot read the `v10` cookies Brave 157 wrote, and deletes them. The cookie move under Chrome works for Brave too (measured on Brave Beta 158.1.101.48 with a test keychain: 3 cookies moved, read back, stored as `v11`). A Brave whose version cannot be read is refused a profile holding `v10` cookies.
- `profile_report`, `profile_cleanup` and the start-up cleanup know `brave-profile`, `brave-profiles/<id>` and `brave-profile-pid<N>` as they know Chrome's folders, with the same checks.

Measured through this server on one macOS machine in November 2026, Brave 157.1.99.55 against Google Chrome 157:

| Check | Brave | Chrome |
|-------|-------|--------|
| `bot.sannysoft.com`, headless and visible | 30 passed, 1 warning (`TRANSPARENT_PIXEL`, from farbling) in 3 of 4 runs | 31 passed |
| `browserscan.net/bot-detection` | 18 of 18 "Normal" | 18 of 18 "Normal" |
| `2captcha.com/demo/cloudflare-turnstile` with `click_turnstile` | Token filled, 3 of 3 | Token filled |
| `detik.com` front page | 135 requests, 16 iframes | 222 requests, 33 iframes |
| `cnnindonesia.com` front page | 116 requests, 1 iframe | 231 requests, 16 iframes |
| A Brave profile copied with `clone_chrome_profile(browser="brave")` | 1575 of its cookies read back, logins kept | Refused, since it would read none |
</details>

<details>
<summary><b>Opening the agent's browser from the Dock</b></summary>

`mcp-stealth-chrome open --browser brave` opens the agent's Brave without an agent. If it is already running on its profile it comes to the front (with `--url`, the page opens in a new tab). If not, it starts exactly as `browser_launch(browser="brave", keep_alive=True)` would, through that function: same flags, profile folder, debugging port, quit watcher and keep_alive record. It then stays open with no server running, and the next `browser_launch(browser="brave")` from any agent reattaches to it. `--browser chrome` does the same for Chrome.

`mcp-stealth-chrome install-launcher` builds `~/Applications/Stealth Brave.app` (macOS), a small app with the project icon, signed on this Mac, that runs `open`. To use it:

- Pin it: drag it to the Dock. A click opens the agent's Brave or brings it forward. The app exits at once and has no Dock icon of its own, so while the browser runs the Dock shows the pinned launcher (the project icon) and Brave Beta (its own icon). Measured: cold click to a running browser in about 3 seconds, a click on a running one about 2 seconds.
- Pinning Brave Beta itself does not work as a launcher: a click on it when it is not running starts plain Brave Beta on its own default profile, with no debugging port and nothing an agent can reach. macOS has no way to send that click through the launcher without changing Beta's bundle, which this project does not do.
- Default browser: the app declares `http` and `https`, so it appears in System Settings > Desktop & Dock > Default web browser. Choose "Stealth Brave" there and links from other apps open in the agent's Brave, in a new tab when it runs and through a cold start when it does not. Only `http://` and `https://` links are passed on: any other scheme (`file:`, `chrome:`, `brave:`, a bare host name) is refused and nothing opens. The app does not open local files. Nothing changes the default for you; macOS asks you. Brave Beta should not be the default browser itself, for the reason above.
- It never starts a second browser on a profile: a click reserves the profile the way `browser_launch` and `spawn_browser` do (one reservation per profile, shared by every process of this project), so a double click, or a click while an agent launches on that profile, waits and then finds that browser running. A profile held by any other browser is only ever brought forward, or refused with the reason. When the browser could not be brought to the front, or a window could not be opened, the click says so and fails rather than reporting success. A lock left by a browser that is gone (after a restart) is cleared when its PID now runs something else and no process uses the profile.
- Safety: a click starts a browser with a DevTools port on 127.0.0.1 without any agent asking. Any program running as you on this Mac can drive that browser, read its pages and use its logins, as with any browser this server starts. It stays open when no agent runs, until you Quit it. The app says so and asks once before its first start. It never opens your own Brave or Chrome profile, and it sets nothing system-wide (no LaunchAgent, no managed preferences).
- An agent that reattaches to a browser you opened from the launcher acts only on the tabs it opens itself, or that an agent opened there before. Your own tabs are marked `[not opened by this server]` in `tab_list`, and the agent acts on one only after `tab_select` picks it. The agent shares your cookie jar there (the result says so): it can read the logins of that profile. It never ends your browser for being idle and does not put ad blocking on it.
- A browser opened from the launcher is yours: it is recorded as opened by the launcher and its time cap is a year instead of 24 hours, also after an agent reattached to it and left, unless you set `MCP_STEALTH_KEEP_ALIVE_MAX_HOURS`. Quit ends it as usual, and so does closing its last window.
- A page an agent opens in a browser you opened lands as a tab of your window, behind the tab you are looking at; `tab_new(new_window=True)` still gives it a window of its own.
- It comes back with your tabs. While you use it no agent runs, so the browser's quit watcher keeps the list of open pages (http, https and file pages, once the list has stood still for 3 seconds, so the windows of a Quit closing one by one never replace it), and the next start from the launcher reopens them as tabs in one window. `browser_close(forget_tabs=True)` removes that list too.
- Brave's extras: `install-launcher --browser brave --lean` makes every start from the launcher turn off Leo, the VPN and Rewards buttons and the rest (what `brave_lean=True` does); `--no-lean` keeps Brave as it ships and puts back what lean changed. Without either, the server's own rule applies: lean only on a profile it made empty. `open --lean` and `open --no-lean` do the same for one start.
- The app finds the command it recorded when it was built, then `~/.local/bin`, Homebrew's `bin` folders and your shell's PATH, so a reinstall with `uv tool install --force` keeps it working. When the command cannot be found it says so in a dialog with the install command. `install-launcher --remove` takes it away again; `--dir` builds it elsewhere.
- The launcher does not modify other apps: macOS blocks an app from writing into another app's bundle (App Management). Brave Beta keeps its own icon anyway; for Chrome Beta, an update removes the project icon and the next launch from an agent or from `mcp-stealth-chrome open` in a terminal puts it back.
- `open --move-to-beta` moves a profile Brave made to Brave Beta, once and one way: its cookies go through the cookie move, and Brave older than Beta is refused the profile afterwards. It is only applied when the profile is a folder of its own that Brave made, and both the version that last opened it and Brave Beta's are known; anything unknown is refused. If Brave Beta cannot read the cookies (macOS did not let it use "Brave Safe Storage": answer the Keychain dialog with Always Allow), the launch is refused and the profile is left as it was.
- `--use-mock-keychain` in `extra_args` is for tests only and refused otherwise: cookies written with it can only be read with it again.
- `extra_args` that would let a caller run a program on this computer are refused before anything starts, with `-` or `--` and in any case: switches that start a program (`--renderer-cmd-prefix`, `--utility-cmd-prefix`, `--gpu-launcher` and their kind; measured on Chrome 158, the first three ran the program they name), switches that load code into the browser (`--load-extension`, `--disable-extensions-except`, `--custom-devtools-frontend`), `--remote-debugging-address` or `--remote-debugging-host` other than 127.0.0.1, localhost or ::1, and switches that write to a file or folder (`--log-file`, `--log-net-log`, any switch ending in `-dir`, `-file` or `-log`, except `--user-data-dir`) unless the path is in the system temporary folder. A page can steer an agent into passing them, so they are refused whatever the reason. For a camera test, `--use-fake-device-for-media-stream` and `--use-file-for-fake-video-capture=<file.y4m>` are accepted: the first offers a test camera and microphone, the second plays the file. `--use-fake-ui-for-media-stream` is accepted too but answers the prompt with yes for every page you visit; grant one origin with `set_permission(name="camera", state="granted", origin=...)` instead. Chrome reads the file again on each `getUserMedia`, so replacing it (write a new file, then rename over it) changes the picture without a relaunch. To use your own extension, list its folder in the `extensions` setting (see Settings), or load it once with Load unpacked in the agent's profile. Google Chrome ignores `--load-extension` since version 137 anyway; Brave 158 still honours it, which is why it is refused.
- An agent that should launch the same Brave Beta when none runs needs `dock_icon` on too (the settings file is shared by every server; an `MCP_STEALTH_DOCK_ICON=0` in its config would win over it). Without it, its Brave launch on a profile Brave Beta opened is refused, since Brave 157 is older than the Beta that last opened it.
- On Linux `open` works without the app; on Windows it says why not (keep_alive needs the quit watcher, which does not run there).
</details>

<details>
<summary><b>Brave lean</b></summary>

With `browser="brave"` the server turns off the parts of Brave an agent has no use for. It is on by default for a profile the server makes in an empty folder (`brave-profile`, `brave-profiles/<id>`, `persistent=False`, `privacy=True`), which it records as its own in its data folder (`~/.mcp-stealth/brave-lean`), so a copy or a moved folder does not count. A profile you name with `user_data_dir`, a copy from `clone_chrome_profile`, or one made before this release keeps its settings unless you pass `brave_lean=True`; the launch result says which applies and why. `brave_lean=False` keeps Brave as it ships and puts back what an earlier lean launch changed, in every sub-profile it wrote. Reattaching to a kept Brave applies nothing and says so. Chrome has none of this, and says so when `brave_lean` is passed.

| Turned off | How |
|------------|-----|
| Leo AI chat, Brave VPN, Speedreader and its prompts, Playlist | `--disable-features` for this browser process only |
| P3A, the daily usage ping, Tor windows | the profile's `Local State` |
| Toolbar and sidebar buttons, new tab widgets (stats, Rewards, News, VPN, Talk) and sponsored images, Brave News, the wallet's page provider (`window.ethereum` and the like), the Web Discovery, Wayback Machine and default-browser prompts | the profile's `Preferences`, written before launch |

Kept: Shields, farbling, `navigator.brave` and the Brave brands, vertical tabs, Safe Browsing, and component updates, which bring Shields its filter lists.

- Brave's enterprise policies (`BraveRewardsDisabled` and the rest) are not used: they apply to every Brave on the machine, including your own. So Rewards, Brave Ads and the wallet page stay as Brave ships them: Rewards and Ads are off until someone opts in, and lean only hides their button and cards.
- Settings are written only into a profile no browser holds, never through a link (the profile folder included), and never into Brave's own folder (your Brave). A file that does not parse is left alone, and so is a setting whose parent holds something other than settings. Whatever could not be written is named in the launch result, and the launch goes on.
- The launch result lists what was turned off; `server_status` shows it under `brave.lean_running`, and what lean does under `brave.lean`.

Measured on Brave 157.1.99.55, macOS, November 2026:

| Check | Lean | Not lean |
|-------|------|----------|
| Brave servers a new profile left idle for 90 s contacted (net-log) | componentupdater, go-updater, redirector, brave-core-ext.s3 and variations, the same as without lean (safebrowsing in some runs) | the same, plus usage-ping, star-randsrv.bsg and collector.bsg (the usage ping and P3A) |
| Read from the running browser (brave://settings) | P3A, usage ping, Tor, Leo, VPN, Speedreader off | all on |
| Visible window | Toolbar: Shields and the menu; new tab page: background and search box | Toolbar adds Rewards, sidebar, wallet, Leo and VPN buttons; new tab page adds stats, News and VPN cards |
| Memory and processes on example.com, 3 runs each | headless 494 to 535 MB, 6 processes; visible 511 to 582 MB, 7 | headless 513 to 521 MB, 6; visible 517 to 540 MB, 7 (no difference beyond run-to-run spread) |
| `bot.sannysoft.com`, headless and visible | 30 passed and `TRANSPARENT_PIXEL` warned (farbling), or 31 passed | the same |
| `browserscan.net/bot-detection` | every check "Normal" | the same |
</details>

<details>
<summary><b>Vertical tabs</b></summary>

`browser_launch(vertical_tabs="left")`, `"right"` or `"off"` writes the tab-strip setting into the profile before the browser starts, and the profile keeps it. Leaving it out (`None`) keeps the profile's own setting. Brave has both sides. Google Chrome only has the left, so `vertical_tabs="right"` with Chrome is refused. Checked in visible windows on macOS by where the page starts: Brave's strip is 221 points wide on either side, Chrome's 240 on the left.
</details>

<details>
<summary><b>Reopening the last tabs</b></summary>

`browser_launch(restore_tabs=True)` reopens the tabs this instance had on this profile when the server last closed it: `browser_close`, `close_instance`, `close_all_instances`, the idle timeout, a Quit, or the server exiting because its client went away, which is what happens when an agent session is put to sleep. `spawn_browser(restore_tabs=True)` does the same for a named instance. Chrome's own session restore stays off, because restored window placement opened windows that could not be seen.

- ✅ Pages open behind the app you are using, the way `tab_new` opens them, in the order `tab_list` showed, and the tab that was selected is selected again. Measured on macOS: 0 ms frontmost for the restored browser.
- Without a `url`, the first saved page loads in the first tab. With a `url`, that page stays first and selected, the saved pages follow, and a saved page with exactly that URL is not opened twice.
- ✅ The result lists each page as reopened (final URL, status) or failed (why), with secret URL parameters masked. It says plainly when there is no saved list, when the list cannot be read, and when it is older than 30 days (`MCP_STEALTH_RESTORE_TABS_MAX_DAYS`), and it never fails the launch.
- The list is saved when the server closes the browser, about 2 seconds after tool calls, and every 30 seconds while the browser runs, so a server that was killed still leaves the last list it saw. Saving takes about 1 ms. A Quit closes every window before anything can read them, so the list saved before the Quit stays: a browser with no pages never replaces a saved list. Only `http`, `https` and `file` pages are kept, up to 30.
- `persistent=False` and `privacy=True` keep no tabs.
- The list is in `~/.mcp-stealth/window-state/<instance>-tabs.json`, one entry per profile, readable by you only. Page URLs can carry tokens. `browser_close(forget_tabs=True)` and `close_instance(instance_id, forget_tabs=True)` close without saving and remove the list. `profile_cleanup(action="remove_fallback", ...)` removes the list of the profile it deletes. Deleting the file removes all of them.
</details>

<details>
<summary><b>Keeping a browser open when the agent goes away</b></summary>

When an agent session sleeps, reconnects (`/mcp`) or ends, its client closes the server's stdin and the server closes every browser it started. `browser_launch(keep_alive=True)` and `spawn_browser(instance_id, keep_alive=True)` leave that one browser running instead, with its tabs and page state, and the next launch on the same profile picks it up:

```
browser_launch(url="https://app.example.com", keep_alive=True)
# ... the agent sleeps; the browser stays open ...
browser_launch()   # a new agent, same profile
# Reattached to the running browser (pid 4242, 3 tab(s)). Selected tab shows: ...
```

- It is per launch, not a setting: other agents on the machine keep the default, which closes their browsers with their server.
- ✅ Reattaching opens no new Chrome. Tabs keep their order, the selected tab stays selected, and a half-filled form keeps what was typed, measured with a value typed before the server exited. With a `url`, that page opens in a new tab so no kept page is navigated away from; a tab already showing exactly that URL is selected instead. The result lists the tabs, with secret URL parameters masked.
- A launch on a profile held by a kept browser reattaches whatever `keep_alive` says. Left unset on a reattach, `keep_alive` stays as it was; `keep_alive=False` means it now closes with this server. Every result says which holds, a new browser included ("keep_alive=False: this browser closes when this server exits"). `browser_launch(keep_alive=...)` on the browser already running applies the change. Launch options that only shape a new Chrome (headless, proxy, fingerprint, profile_mode, restore_tabs and so on) are named in the result as not applied.
- ✅ It only takes a browser a previous server of this project started and no live server holds. Every one of these must hold, or the launch goes on as before (a `profile-pid<N>` fallback, or `profile_conflict` as you set it) and the result says why it did not reattach: the record's PID holds the profile lock, its command line names that `--user-data-dir`, the recorded DevTools port and flags only this server passes (exactly: `/tmp/profile` never matches `/tmp/profile-evil`), the process started at the recorded time (so a PID handed to another program is told apart), DevTools answers there with the recorded Chrome version and names that same PID as its browser process, and the server that wrote the record has exited. Only one server reattaches at a time (a lock on the profile, released by the system if that server dies), and after connecting it asks the browser once more for its PID and version and checks the process again, dropping the connection if anything changed. Your own Chrome on that profile, or a browser another running server drives, is never attached.
- Nothing starts on a reattach, so the profile version check, the Chrome Beta choice and the Chrome 158 cookie move do not run; the result says so, and says when a cookie move is still pending for the next real launch.
- How a kept browser ends: Quit (Cmd+Q, the Dock) still ends a visible one after its server has gone, through its watcher process. `browser_close` or `close_instance` from an agent that reattached ends it. Once it has had no server for `MCP_STEALTH_KEEP_ALIVE_MAX_HOURS` (24 by default), its watcher ends it; the time counts from when the last server let go, not from the launch.
- Headless works too, as an invisible Chrome that keeps holding memory until one of those ends it. The launch result says so.
- `persistent=False` and `privacy=True` ignore `keep_alive` and say so: there is no profile for a later server to find. It is not available on Windows, or with `MCP_STEALTH_QUIT_WATCHER=0`, because nothing would end the browser on Quit or at the time cap there; the result says so and the browser closes with its server.
- The record is one small file per profile in `~/.mcp-stealth/keep-alive/` (PID and its start time, port, profile, instance, Chrome version), readable by you only, and removed when the browser ends. It never holds the proxy: a proxy URL can carry a password, so a reattach reads it from the running Chrome's own command line. The tab list for `restore_tabs` is still saved when the server exits. The leftover-profile cleanup leaves the profile of a running kept browser alone; a record whose Chrome is gone, or whose PID now runs something else, is removed rather than trusted.
- A signal from the watcher or the server only goes to a process proved to be the one meant, checked right before it: exact profile, and the start time recorded for it. A process whose command line or start time cannot be read is not signalled, and the close says it is not verified. On Linux the signal goes through a pidfd, so it cannot reach a process that took the PID after the check. On macOS the start time has one-second resolution and the check and the signal are separate calls, and Windows goes by the exact command line: small residual risks, not guarantees.
- If the watcher cannot identify the browser after its last window was closed, it stops after three tries and leaves the reason behind; the next tool call says the browser may still be running and was not ended.
- `MCP_STEALTH_KEEP_ALIVE_MAX_HOURS` must be a positive finite number. `inf`, `nan`, 0 or a negative value fall back to 24 and a value over a year is cut to a year; the launch result names either.
</details>

<details>
<summary><b>Seeing and taking over the agent's browser (macOS)</b></summary>

`browser_launch(agent_overlay=True)` and `spawn_browser(agent_overlay=True)` put three things over a visible browser window, without drawing anything inside the page:

- A light that turns slowly around the window and breathes between thin and thick while the agent acts, dims while it thinks between steps, and fades out when it stops. Its corners follow the window's own rounded corners, and turn square in full screen. It leaves with the window: about 0.1 s after a Quit, with the close animation when the window closes.
- The bar, the light and the lock can each be set from the bar's **⋯** menu, and the change shows at once: a compact bar, a bar shown only while the pointer is over the window, or none. See Settings below.
- A bar at the bottom saying what the agent does, with **Take over**.
- A lock over the page while the agent works: a click or scroll there does not reach the page and the bar says why. It follows the page when you move, resize or zoom the window or go full screen; the tab strip and address bar stay usable. After 20 seconds without a tool call the agent counts as idle: the lock goes and the bar says **Agent idle**, so you can use the page without **Take over**. What you then click, scroll or type is passed to the agent's next tool call, which tells it to read the page again.

Only **Take over** hands the browser to you. While you hold it, every tool that would act on or read the page is refused and says why, so the agent cannot see what you type there. The agent learns of it at its next tool call, and the bar tells you where it stands: not told yet, told at what time, going on without the browser (`http_request`, `spawn_browser`, whose results say you hold it), or waiting for you. **Resume agent** hands it back, and `wait_for_human` returns when you press it. Anything you want to tell the agent goes in its chat; the bar only carries the buttons. **Done** pressed while the agent is not waiting reaches its next tool call too. A key you press while the agent works does not take over: its input waits until you stop, and the tool's result says your keys reached the page. `request_human_help` shows its request in the bar in amber with **Done**, also with the bar set to Hidden, and `wait_for_human` returns when you press it or on its `done_selector` or `done_url_contains`. A page change alone does not end that wait: the page can move by itself.

The arrow button in the bar shows where the agent points and clicks, as a cursor labelled Agent. It starts off unless the `agent_cursor` setting is on.

- Off by default. The `agent_overlay` setting turns it on for every launch, and `agent_overlay=False` on a running browser stops it. It needs the `os-cursor` extra; without it, headless, or on a browser you opened from the Dock launcher, the launch result says it is off and why. The result says on only once the overlay reports it is up.
- The bar with **Done** or **Resume agent** stays as long as the request or your hold lasts; otherwise everything fades out after 90 seconds without a tool call (`overlay_hide_after`).
- If the overlay process dies, it is started again (three times at most) and keeps who holds the browser. If it cannot be, the tools stay refused while you hold it, and `browser_launch(agent_overlay=False)` is the way to release it once you tell the agent you are done.
- Take over stops input already under way: a drag, a scroll, typing or a click stops at its next step, a held button is let go, and each step of `batch_actions` and `workflow_run` is refused like a call.
- Measured on a MacBook with a 120 Hz display, against no overlay at all: the overlay process uses about 3% CPU and WindowServer about 10 points more while the agent works with the cursor off. The light is drawn at 30 frames a second in four thin windows along the edges and turns once every 16 seconds; at 20 frames it costs about 5 points but the colours visibly step, at 60 about 19. With the cursor on, WindowServer uses about 18 points more while it moves.
- While nothing covers the browser the overlay sits above it in the floating level, so bringing the browser to the front does not hide it for a moment.
- Keys cannot be held back without taking the keyboard from the browser, so a key such as Enter can still act on the page before the agent pauses. The lock covers the page only: tabs, the address bar and the window buttons stay usable. When two windows of the browser sit at exactly the same place and size, the overlay follows the front one.
</details>

<details>
<summary><b>Blocking ads</b></summary>

`browser_launch(block_ads=True)` and `spawn_browser(block_ads=True)` block ad and tracker requests with EasyList and EasyPrivacy, using [adblock-rust](https://github.com/brave/adblock-rust), the engine inside Brave. Off by default, and it needs the `adblock` extra (see Install).

- ✅ Every tab, popup, frame (including frames from other sites, which run as their own process) and worker of that browser is covered from its first request: a new one waits up to 2 seconds while blocking is set up for it. The page you navigate to is never blocked, even on an ad domain.
- ✅ Requests only. Nothing is hidden or written in the page, so a blocked ad can leave an empty box. Blocked requests fail with `net::ERR_BLOCKED_BY_CLIENT`, as with any ad blocker, and a page can notice that.
- The lists are downloaded the first time from easylist.to into `~/.mcp-stealth/adblock`, readable by you only, checked again at most once a day in the background, and used offline from the last copy. They are not included in the package: they are published under GPLv3 and CC BY-SA. A download is limited to 16 MB and 20 seconds. Without a list the launch says `block_ads: OFF` and why, and runs without blocking. With one of the two lists missing it says `block_ads: PARTIAL` and which one.
- ✅ Blocking does not freeze the browser when it fails. If the part of the server that answers Chrome stops answering for 3 seconds, or its connection to Chrome ends while the browser is open, ad blocking turns itself off for that browser, the requests and new tabs it was holding go through, and the next tool result says so and why. Measured on real Chrome by stopping, hanging and disconnecting it in the middle of a page load, and by killing the whole server with SIGKILL: the page, a popup opened meanwhile and the page that opened it all finished loading.
- The launch result says whether it is on and how many rules it uses. `server_status` shows, per browser, the requests seen, blocked and allowed, by type and host, and the last blocked URLs with secret parameters masked.
- `intercept_start` works alongside it on the same connection to Chrome, so each request gets one answer: an ad request is logged with the outcome `blocked by block_ads`, and `intercept_stop` leaves ad blocking on.
- On or off in a running browser, without a restart: `browser_launch(block_ads=True)` on the browser this server already runs attaches the blocker, and `block_ads=False` ends it (Fetch disabled, every held tab and request let go). Leaving `block_ads` out changes nothing. Tabs already open keep what they loaded until they are reloaded, and the result says how many were open. A running `intercept_start` moves between its own session and the blocker's, so it keeps one answer per request and keeps its log; if it cannot move, the switch is refused and names `intercept_stop`. To switch another instance, `switch_instance` to it first: `spawn_browser` refuses a name that already runs. The person's own browser from the launcher is never attached.
- Brave blocks ads itself with Shields, so `block_ads` does nothing there and says so.
- With `keep_alive=True`, ad blocking ends when the server exits and the browser stays open: the browser goes on unblocked. A later launch that reattaches to it with `block_ads=True` blocks again; one without it does not. A kept Brave is left to Shields on a reattach too.
- Measured on three Indonesian news home pages, 5 runs each, headless, with and without `block_ads`: frames went from 33 to 16 (detik.com), 30 to 5 (kompas.com) and 12 to 1 (cnnindonesia.com), and requests from 225 to 118, at least 250 to 145, and at least 250 to 118. The page's load event came within 60 s in 15 of 15 runs with blocking and 9 of 15 without, where ad auctions kept loading frames. The article text stayed the same apart from sponsored items. On a local page of 200 requests the load event took 178 ms instead of 138 ms (median of 24 loads), about 0.2 ms per request. A page can also wait longer for a widget it starts from a blocked tag manager: on cnnindonesia.com, its article recommendations started about 2 s later.
</details>

<details>
<summary><b>Chrome 158 and saved logins (macOS)</b></summary>

Chrome 158 on macOS stops reading the cookies an older Chrome wrote in a profile outside its default folder. Before such a launch the server backs the cookies up, moves them to the new format and checks every one came back. When it cannot be sure, it refuses the launch and says what to do. Steps, recovery and limits are in [docs/CHROME-158.md](docs/CHROME-158.md).
</details>

<details>
<summary><b>Own Dock icon (macOS, opt-in)</b></summary>

With the `dock_icon` setting on, a visible browser on a new profile runs from Google Chrome Beta (`/Applications/Google Chrome Beta.app`) with the project icon, so it is not mistaken for your own Chrome. It needs Chrome Beta installed. Measured on Chrome Beta 158:

- Only a profile nothing has written to goes to Beta: `persistent=False`, `privacy=True`, or a profile folder that does not exist yet or is empty. A profile that already holds data stays on Google Chrome and the result says why. Chrome 158 does not read the `v10` cookies Chrome 157 stores in a profile outside its default folder, and deletes them: a copy of a profile with 1172 cookies had none left after Beta opened it. When in doubt, Google Chrome is used.
- A profile Beta made stays on Beta, and the result says so. Google Chrome 157 is refused it, headless too, until Google Chrome reaches the version that last opened it.
- The icon is a custom Finder icon at the top of the Beta app (`Icon\r` and a Finder flag). Nothing inside `Contents/` changes, and `codesign --verify --deep` still passes. An update of Beta removes the icon. The next visible launch puts it back in the background, about 0.3 seconds, and does not wait for it. `/Applications/Google Chrome.app` is never changed.
- Beta registers with Google's updater under its own entry, `com.google.chrome.beta`. The `com.google.chrome` entry is not changed. Headless browsers, `attach_to_chrome` and the `solve_turnstile_oscursor` helper keep Google Chrome. The helper stops at once when the main browser runs a different Chrome version, because a clearance bound to the user agent could not be moved over.
- `server_status` reports `dock_icon`: `off`, `beta-ready`, `beta-missing`, `icon-missing` or `unavailable`, with the reason, and `dock_icon_brave` the same for Brave Beta (never `icon-missing`: it keeps its own icon).
- The Chrome copy used by 0.13.0 is gone. A copy left in `~/.mcp-stealth/app` is removed when a server starts and no browser runs from it.
</details>

## What tool results tell you

Results describe what was observed. A tool that reports success when nothing happened would leave an agent building on a false result, so these rules hold across the server:

- ✅ A click says whether the page changed and names what did (`<p#total> "3" → "4"`). One that changed nothing answers `clicked but NO page change detected within 450ms`; a later reaction may still arrive. A clock or countdown that was ticking before the click does not count as its effect. An animation that started on the button (a shake on a refused click) is named.
- ✅ A click on a covered element is refused, and the result names what covers it
- ✅ An empty capture says whether anything was being captured
- ✅ A browser is reported closed only after its process was seen gone
- ✅ A visible browser stays behind the app you are using
- ✅ By default, `navigate` tries `auto_verify` first. If the tripwire still detects a verification page, it stops the agent and asks you for help (`antibot_paused`). The tripwire itself does not solve it.

<details>
<summary><b>Every rule, in full</b></summary>

- ✅ Clicks are real mouse input. `click`, `click_text`, `click_role`, `click_element_offset`, `click_at_corner` and `hover` test the target first and refuse by name when something covers it. Clicks say `clicked but NO page change detected within 450ms` when no change was observed in the verification window, `the outcome could NOT be verified` when the page could not be read before or after, and name any new tab the click opened. A JS click only happens with `js_fallback=True`, and the result says so.
- ✅ A click is checked as soon as it lands and reported when the page changes, about 160 ms for a button that works. Only a click that changes nothing waits the full 450 ms before saying so, so a handler that reacts after 300 ms is not reported as dead.
- ✅ The hit test before a click and the before and after comparison run in an isolated world, like the snapshot. A page that replaces `getBoundingClientRect`, `elementFromPoint`, `getComputedStyle` or `querySelector` to watch for automation sees none of them called by a click, a hover or a navigation: 0 calls, where one click used to make 37.
- ✅ Chrome's FedCM account chooser is observed per owned tab, except tabs that were already open when `attach_to_chrome` attached; open the page with `tab_new`. `fedcm_dialog` lists accounts and only selects one when the user explicitly asks; it never prints tokens or claims sign-in succeeded.
- ✅ `select_option` sets the value from JS because a native dropdown cannot be driven with page input. The result states `isTrusted=false`, and the value is read back.
- ✅ `browser_snapshot` writes nothing to the page. Refs live on the server and reach into iframes, cross-origin ones included, and shadow roots. A closed shadow root, where a payment provider keeps its card field, is read through the browser's DOM domain, so that field gets a ref like any other. A field shows its label as `label="..."`, taken from `<label for>`, a label around it or `aria-labelledby`, and `name_contains` finds it by that. The label's own row is left out when its field is listed, and the count of those rows is reported. A page that has not rendered yet says so instead of reading as empty, and a frame whose field sits in a closed shadow root is named as not readable, with `mouse_click_xy` and `type_text` as the way in. Rows that would print the same (two `Pay` buttons, two card fields in different frames) carry `in="..."`, the nearest region or heading, and the options of an open custom list with no ARIA roles are listed as `role=option?`, marked as guessed. Elements with no role or tabindex that show a pointer cursor their parent lacks, or have an `onclick` (a checkbox drawn as a `div`, the tiles of an image grid), are listed as `role=clickable?` with `at=x,y`, also marked as guessed, at most 60. Frames that detached during the walk are counted as gone, and frames from a fixed list of ad and tracker hosts are summarized in one line and not walked; captcha, payment and 3-D Secure frames are always walked. After an action, `changes_only=True` returns only what differs from the earlier snapshot with the same filters: added, changed (value, checked, disabled, expanded, name) and gone elements, and new text such as an alert or a validation error, instead of the whole list again. The full list comes back, with the reason, when there is no earlier snapshot, after a navigation, or when it is the shorter answer.
- ✅ An unencrypted `http://` site that Chrome 159 stops with its own warning is an error that says so, for `navigate` and for a click, with what to do: the https address, `http_request`, or a launch with the one switch that lifts the warning. It used to read like an ad blocker, and for one site like a page that loaded. `localhost` is not affected.
- ✅ `navigate` reports the final URL, redirects, status and ready state. The navigation commit waits up to 30 seconds by default. If the page has not committed, the server stops the load and says whether that stop was confirmed; if it cannot confirm the stop, the result says the tab may still be loading. A response that arrives just after the bound and is proved loaded is reported as success with a note. For `about:`, `data:`, `blob:` and `file:` URLs, an exact URL match and an interactive or complete document suffice without an HTTP status. The JSON result exposes `loading_stopped` and `tab_may_still_be_loading` for timeout failures. `wait_until=load` waits for the load event up to 15 seconds after commit. `expect_url` and `expect_status` turn a redirect into a failure. A page that did not load is an error, and `batch_actions` and `workflow_run` count it as failed. It no longer raises the window unless you pass `focus=True`.
- ✅ A visible browser stays behind the app you are using. `browser_launch`, `spawn_browser`, `tab_new`, `tab_select` and page actions do not take the keyboard, measured with `lsappinfo` on macOS. `tab_new` opens its own background window, or with `new_window=False` a tab behind the one its window shows, which pages still read as visible (Chrome picks the window and the result names it). `tab_select` only changes which tab tools act on unless you pass `focus=True`, and says when the page it selected reads as hidden. A click that calls `window.open` still brings Chrome forward for about 130 ms before focus returns, so keys typed in that moment reach Chrome. `tab_focus` raises the window on request. Quitting it with Cmd+Q or the Dock, or closing all its windows, ends it within about 3.5 seconds, also when the server that launched it has exited or was reinstalled meanwhile: each visible browser has a small watcher process of its own. The next tool call says it was closed, and nothing starts it again by itself. Closing the last tab with `tab_close` does not count as a Quit.
- ✅ A profile last opened by a newer Chrome is never opened by an older one. The launch is refused with both versions named, nothing starts, and the profile is not changed. The version is read from `Last Version` and `Local State` in the profile. An older Chrome can damage a profile a newer one has upgraded.
  - It needs macOS with the copy on the same APFS volume as Chrome. If the copy cannot be made, launches use Chrome itself and the result says why. Headless launches and `attach_to_chrome` are not affected.
- ✅ `evaluate`, `frame_evaluate` and `wait_for_function` report a JavaScript exception as an error, and promises are awaited. Top-level `await` works in `evaluate` and `frame_evaluate`. Objects and arrays come back as JSON. `screenshot(region_selector=...)` and `screenshot_element` name the element they used and how many matched.
- ✅ `type_text` and `fill` send a keydown and keyup per character. `type_text` refuses when no field has focus, and refuses a newline in a single-line field. `type_text` types at the caret and keeps what the field holds; `fill` clears it first. When the field searches a list and the list has an entry with the typed text, `fill` says that typing may not choose it and how to pick it. `fill` on a rich editor (ProseMirror, TipTap, Lexical, Quill, Slate, Draft, a plain contenteditable) empties it first with a real select-all and Backspace, so the editor's own model drops the old text, and stops with an error if it cannot. On input types color, date, time, datetime-local, month, week and range it sets the value through the value setter and dispatches input and change without opening the native picker; those events are not trusted, the result says so, the value is checked for the type, and the browser's own value is read back (a range keeps to its min, max and step). A value with emoji or combining marks is reported with its UTF-16 and grapheme counts.
  `type_text(humanize=True)` and `fill(humanize=True)` send the keys on a clock, not one round trip per key: the page saw intervals within 1.3 ms of the plan and 50 keys a second at `mean_delay=0.02` (0.41.0: 17). Intervals are log-normal with longer pauses after spaces and punctuation, and each key is held 45 to 140 ms, overlapping the next when fast. `typing_profile` (`"natural"`, `"careful"`, `"fast"` or `{"wpm", "typo_rate", "seed"}`) sets a net speed (5 characters a word, no 1 s window above 1.5 times it) and optional typos fixed with Backspace, and the result counts them. `stop_when` (`text:`, `selector:` or `js:`) ends typing mid-text at a clean point. `type_text` ends with what the field reads and whether the page settled (a longer window when humanized; the plain path reads the field and does not measure the settle). Humanized typing presses Shift around capitals and shifted symbols. `selector` or `ref` focuses the field first, as `fill` does. When the page moves the focus in the middle of a text, the result says how many keys went to which field, and keys that reached no field or went into an iframe make it an error; `require_focus` (a CSS selector) refuses to start elsewhere and stops when the focus leaves. `start_delay_ms` is a wait between the focused element and the first key; `char_lag_ms` is how long between each printable key's keydown and its input event (fixed or `[min, max]`, measured 5-8 ms on the page for `char_lag_ms=5`). A key event that failed or got no reply is an error, never "typed"; a field the page rewrites while typing (cleared on each word, a mask) is reported with what it reads, not as a failure. Accented and other non-ASCII characters are sent as keydown, keypress, input and keyup, so a page that counts keydowns counts them.
- ✅ `click_role` clicks only an element of the asked role. When none matches, it clicks nothing and says whether an element with that text exists, so a list without ARIA roles is not answered by a click on its search field.
- ✅ `upload_file` also takes the button, label or avatar that opens a file picker: it clicks it and gives the file to the page, with no picker window. If no picker opens, that is an error and no file is given.
- ✅ `upload_file` refuses a path that is not a file and, by default, refuses likely secrets and protected folders without reading file contents. It hands an accepted file over by its resolved path, so size does not matter (2.2 GB took 0.09 s and no memory), and every success names the path and byte size. Set `upload_files` to `anywhere` when you explicitly need the old unrestricted behavior. An input inside a shadow root is reached by its snapshot ref. `upload_file(..., drop=True)` applies the same refusal before dropping the file on a drop zone instead, as a drag from Finder, after the same hit test as a click, and says when the page did not react. `paste_text` refuses a field that cannot take text and reports what landed, contenteditable included.
- ✅ `click_turnstile`, `verify_cf` and `auto_verify` report what the page shows after the click: whether the token filled, the title, and whether the challenge is still there. A click alone is not a pass, and no click happens when no checkbox matched. A challenge still present names `solve_turnstile_oscursor` as the next step.
- ✅ `press_key` reports what the key did: navigation, a new tab, page change, focus, or nothing.
- ✅ `record_stop` says what the video holds, not that it exists. It reads the file back before it says it is readable, counts the frames Chrome sent against the ones written (repeats included) and the ones dropped, names the longest time the picture did not change, how much idle time it cut (`idle_cut_s`) against the real session (`session_s`), and says when the tab closed or the limit ended the recording. With no frame it is an error and no file is left. With sound it says whether the sound is in the MP4 or kept beside it (and why), how loud it is, and when it is silent. Captions never carry a password, a secret-named field or a field that could not be read.
- ✅ A person can use the same visible browser. Tools act only on tabs the server opened or took over
  (the launch, `tab_new`, reopened tabs, a kept browser on reattach, every tab on `attach_to_chrome`, and any
  page one of those opened). A tab a person opens is marked `[not opened by this server]` in `tab_list`, and
  tools act on it only after `tab_select` picks it, whose result says so: a `tab=` index and `tab_close(index=)`
  refuse it before that. When a person closes the tab tools
  were using, the next tool says so and no other tab is picked in its place. `tab_list` waits at most 2 s per
  tab, so a dialog left open in some tab cannot hang it; the row names the reason. A browser whose tabs the
  server opened behaves as before. Measured hazards that remain: keys typed by a person and by `type_text` in
  the same field interleave, and the server cannot answer a dialog in a tab no tool has used.
- ✅ `fill_form` fails when a field fails and then does not submit. `batch_actions` counts it as failed. `batch_actions` refuses input that is not a list of actions, or an empty list, and counts an item that is not an action object as failed.
- ✅ Empty results say whether anything was measured. `console_get`, `intercept_log` and `storage_snapshot` report that state, and `network_get` is an error before `network_start`.
- ✅ A tool refuses an argument it does not take, names it and lists the ones it does take, and does nothing. `screenshot(path="x.jpg")` used to save `shot-<time>.png` without a word about `path`. Steps of `batch_actions` and `workflow_run` get the same refusal and count as failed.
- ✅ `click` presses the visual centre of an element under CSS transforms (rotate, scale, skew, nested), and hit-tests that same point. `click_element_offset` and `click_at_corner` use fractions and corners of the element's own box, which turn with it. A press within 2 px of the target's border box says `EDGE CLICK`.
- ✅ A right or middle click through `mouse_click_xy` sends what a person's does: `pointerdown`, `mousedown`, `contextmenu` (right), `pointerup`, `mouseup`, `auxclick`, with the pressed button's bit in `buttons` and 0 on the release. In a headed window a page that does not prevent `contextmenu` gets Chrome's own menu, as for a person. `trace_events=True` on `click` and `mouse_click_xy` lists the events the page received, read from an isolated world the page cannot see.
- ✅ `mouse_click_xy` says what was at the point just before the press: tag, id, name and a little text, and for an iframe the URL of the frame it shows (also one filled by a form post) and the point inside it.
- ✅ `wait_and_click(selector=... or expression=...)` is for targets that live under a second. It polls inside the page (every 20 ms by default) until the target is present, visible and the element at the centre of its bounding rect, and presses that point in the same trip: no hover, no scroll, no settle wait. The result says how long the target took to appear, how many ms passed between the poll's hit test and the press, what the hit test found at the point (it is not read again before the press) and whether the page changed. A target that never becomes clickable is an error that says why the last poll refused it (no match, hidden, covered by an element) and that nothing was pressed. Main document only. `reaction_ms=[low, high]` waits to see the target, moves the pointer onto it along a curve that takes the time Fitts' law gives for the distance (a far target makes the delay longer than the range), checks the target again and then presses and holds the button 60 to 190 ms (a target that left is not pressed); the default stays the fast press. A target whose own box is 0x0 is pressed at the centre of its visible children.
- ✅ `screenshot` with `quality` and no file name saves a JPEG, and says when `quality` was not applied to a PNG. When a point in the saved image is not a CSS pixel (device pixel ratio, or `max_dimension` shrinking it), the result gives the factor to use with `mouse_click_xy`.
- ✅ `wait_for_human` called without `request_human_help` says no handoff was pending, so a page change it saw is not read as a person's work.
- ✅ Without the overlay's **Done** and without `done_selector` or `done_url_contains`, `wait_for_human` takes a page change as weak evidence: it counts only 5 s after `request_human_help` (or after the call) and once it held 2 s, the result says what changed and that the page may have done it, and the request stays open for the next wait. Shopee moves its login page to `/buyer/login/qr` a moment after loading, and that used to read as a finished login after 0.0 s. A timeout keeps the request open for the agent but takes it off the overlay's bar; the next `wait_for_human` shows it there again.
- ✅ `assert_clickable` tells you what would block a click without clicking.
- ✅ A lost browser connection names the condition and how to recover. `browser_recover` handles a stuck browser and only touches this server's profiles.

✅ Credentials stay out of tool output, since output lands in the agent's transcript. `cookie_list`, `network_get`, `intercept_log`, `wait_for_request`, `auth_capture`, `export_curl`, `http_request` and `http_request_with_session` hide cookies, credential headers, JSON and form fields, and query parameters unless you pass `reveal_values=True`. A URL in their output, a `Location`, `Content-Location` or `Referer` header, and the URLs `http_session_cookies` and `session_warmup` print also hide a `user:password@` part and secret pairs in the fragment, such as an OAuth `#access_token=`. Ordinary parameters stay as they are. Everything below a credential name is hidden, such as the card details under `gatewayTokens` in a token vault's reply. To read those, `network_get`, `intercept_log`, `wait_for_request`, `auth_capture` and `export_curl` take `reveal_values="body"`: credential headers, URL secrets and every body value whose own name is a credential stay hidden, the rest of the body shows, and the reply says so. Navigation tools (`get_url`, `navigate`, `tab_list` and the like) return the page's URL as it is, because agents use it to keep working. Bodies in other formats pass through unchanged. `export_curl` also returns an `http_request` call that replays the session with the browser's own cookies. Files holding credentials are written mode 600, and so are files taken from a page: screenshots, `save_pdf`, `screenshot_element`, `inspect_image`, traces and heap snapshots. They are written whole to a new private file that then replaces the old one, so nobody reads a half-written file and a symlink in the folder is replaced rather than followed.

JSON is masked before a text preview is shortened. If a JSON body cannot be parsed for masking, the preview gives its size instead of its contents.
</details>

<details>
<summary><b>A site's verification page (the anti-bot tripwire)</b></summary>

After every navigation the tools make (`navigate`, `reload`, `go_back`, `go_forward`, `tab_new` with a url, `browser_launch` and `spawn_browser` with a url) the page is checked for a site's verification page, and so it is between the steps of `workflow_run` and `batch_actions`. It only detects and stops: nothing is solved or bypassed.

A page can answer 200 while one of its own files is refused, and then only looks empty or stuck. `navigate`, `reload`, `go_back`, `go_forward` and `browser_launch` with a url add one line naming same-origin requests that came back 401, 403, 429 or 503 with `cf-mitigated`, and 403 or 429 on fetch, XHR, script and wasm files without it, for example `1 same-origin request was refused: https://host/file.wasm 403 cf-mitigated=challenge`. `describe_page` and `get_page_errors` say the same later, so a request made after the page loaded is seen too. What a dedicated worker was refused is read from its own resource timing, without response headers; a worker that has already ended is not seen. Only the URL, status and that header are reported, not what the site meant by them.

- What fires: built-in rules for one host each (Shopee: a path `/verify/captcha` or `/verify/traffic`, a query `scene=crawler_*`, or the page text "Verifikasi untuk melanjutkan" or "Geser untuk menyelesaikan puzzle"), your own rules (`antibot_rules`), and a Cloudflare challenge page that is still there after `auto_verify` had its turn. A word alone in a URL ("captcha", "verify", "challenge") never fires, nor does a site that is only served through Cloudflare. A widget alone is not a challenge page. The initial `auto_verify` check skips widgets whose response input belongs to a form with a username, email or password field, unless challenge-page markers are also present.
- `pause` (default): the result is an error that starts `antibot_paused:` and says what fired (`trigger:`), the page's host and path with its query cut short (`get_url` gives it whole), the page asked for, and what to do next. The request for you shows in the overlay's bar with **Done**; the window is not brought forward. Headless, or without the overlay, the result says nobody can see the request. A second tool on the same page says it in one line. After Done the next tool checks the page again, and a page still showing the check pauses again.
- `browser_launch` and `spawn_browser` say in their first line that the browser is running and stays open on the page.
- A click, `click_text`, `click_role` or `press_key` that leads to such a page did happen, so its result is no error: a line first names the page, and in `pause` the request is made.
- `warn`: the tool's own result, with one line first that names the page. `off`: nothing is checked.
- A standalone navigation to a known host without a matching host rule or Cloudflare signal adds no tripwire probe. At an ordinary batch or workflow step boundary the current URL is not known: one small evaluation (measured at 0.5 ms) checks the top document and up to 16 direct same-origin frames. The first navigation step skips this check. It checks their current URLs and, on hosts with text rules, searches the first 20,000 characters of frame text. Nested and cross-origin frames are not inspected. A verified click reports a popup only if Chrome identifies the clicked tab as its opener and its URL already matches a rule. The next batch or workflow step checks whether that URL still holds. Popup text, initially blank popups and later redirects are not checked.
- `workflow_run` and `batch_actions` stop before their next step, whatever `stop_on_error` says, and no page is opened after it. `workflow_run` then returns `status: antibot_paused`, `paused_at`, `paused_path`, `antibot` (trigger, page, next), the whole vars and `resume_with`: it runs again a navigation that reached the page, and starts after a click that did. The stop is not counted as a failure. The field case (five pages, the third redirected to a verification page with a 2 KB tracking id) answers in under 1 KB.
</details>

## Tools

Open a group to see its tools.

<details>
<summary><b>Browser and instances</b> (16)</summary>

`browser_launch`, `browser_close`, `browser_recover`, `spawn_browser`, `switch_instance`, `list_instances`, `instance_describe`, `instance_release`, `close_instance`, `close_all_instances`, `attach_to_chrome`, `detach`, `list_external_chrome`, `server_status`, `set_permission`, `tool_help`

Tool descriptions are kept short, since a client that loads them all pays for them on every request. One that ends in `More: tool_help("name")` has a full reference: `tool_help` returns it, needs no browser, and works during a dialog, a close and a takeover. Every tool also carries MCP annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`), so a client can approve reads without asking. Read-only is narrow: a tool that writes a file (`screenshot` too), runs your JavaScript, or can reveal credentials or masked parts is not marked read-only.

`list_external_chrome` reports the browser, PID, debugging port and profile directory, not the command line. Identity reports hide the entire proxy login, including username-only tokens.
</details>

<details>
<summary><b>Profiles</b> (4)</summary>

`list_chrome_profiles`, `clone_chrome_profile`, `profile_report`, `profile_cleanup`
</details>

<details>
<summary><b>Navigation and tabs</b> (11)</summary>

`navigate`, `navigate_and_snapshot`, `go_back`, `go_forward`, `reload`, `get_url`, `tab_list`, `tab_new`, `tab_select`, `tab_close`, `tab_focus`

navigate_and_snapshot accepts the navigation options 'wait_until', 'auto_verify', 'timeout', 'expect_url', and 'expect_status', plus snapshot filters including 'mode', 'max_elements', 'container_selector', 'viewport_only', 'role', 'name_contains', 'include_hidden', and 'include_frames'.

`tab_new(new_window=...)` picks where the tab opens. Left unset, a visible browser opens it in its own window behind the app you use, and headless opens a tab. `True` gives it its own window in both. `False` opens a tab in an existing window. In a visible browser that tab stays behind, so Chrome does not come to the front, and the page still reads as visible and focused. The result says which window it landed in and whether the page reads as visible.
</details>

<details>
<summary><b>Reading the page</b> (17)</summary>

`browser_snapshot`, `accessibility_snapshot`, `describe_page`, `form_introspect`, `get_text`, `get_html`, `get_attribute`, `get_links`, `inspect_element`, `query_selector_all`, `search_page`, `extract_table`, `extract_structured`, `detect_content_pattern`, `scrape_page`, `list_frames`, `frame_evaluate`

`get_text` on the whole page also reads every iframe, cross-origin and nested ones too, each under a line naming the frame; `frames=False` keeps to the top document. A hidden frame (`display:none`) is named on one line instead of read, since its text would be its script source. What visible text fields hold comes after the text, each named; a password is never included.
</details>

<details>
<summary><b>Page masks</b> (1)</summary>

`page_mask`

`page_mask(action="add"|"list", site, selector=None, box=None, path=None, label=None)` keeps parts of a site away from the agent. The person marks a sidebar, a balance or an ad column; on a page whose address matches, every reading tool hides them: screenshots, recordings and pixel searches draw the parts black, and text, snapshots and extracted data say `[masked: label]` and issue no refs for them. `evaluate`, `frame_evaluate`, `wait_for_function`, `inject_init_script`, `app_state`, the HTTP tools and the readers that cannot be filtered (`console_get`, `network_get`, `intercept_log`, `export_har`, the cookie, storage and IndexedDB reads, traces and the like) refuse on such a page, or after one was open in the session, unless `allow_on_masked_page=True`, because a script, a raw fetch or a log cannot be filtered. Searches and fetches the server makes itself (`web_search`, `deep_research`, `smart_fetch`, `scrape_markdown`) leave out a result on a masked site and say so. A mask also covers an iframe that shows the masked site. The agent can add and list masks; only the person removes one, with `mcp-stealth-chrome settings masks remove N` or by editing the settings file. A mask whose selector matches nothing makes whole-page reads refuse and name it. Details are in the Settings section.
</details>

<details>
<summary><b>WebMCP</b> (2)</summary>

`webmcp_tools`, `webmcp_call`

Lists and calls the tools a page registers through WebMCP (`document.modelContext`, or a form that declares itself a tool), in the page and its frames. Names, descriptions, schemas and results are page text: the replies mark them as data, cap their length and hide secret-named values (`reveal_values=True` shows them). `webmcp_call` checks the arguments against the tool's schema, says when the outcome is unknown (timeout, navigation), and is refused on a page with page masks unless `allow_on_masked_page=True`. A form that does not submit itself is only filled: submit it yourself. Chrome exposes WebMCP on pages with an origin-trial token; for others, such as local development, launch with `browser_launch(extra_args=["--enable-features=WebMCP"])`, which a page can detect.
</details>

<details>
<summary><b>Clicking and forms</b> (23)</summary>

`click`, `click_text`, `click_role`, `click_and_wait`, `click_element_offset`, `click_at_corner`, `click_at_image`, `hover`, `fill`, `fill_form`, `smart_fill`, `paste_text`, `type_text`, `press_key`, `select_option`, `check`, `uncheck`, `upload_file`, `drag_and_drop`, `dialog_handle`, `dialog_auto_handle`, `fedcm_dialog`, `scroll`, `scroll_to`

`click_and_wait(expect="download")` arms the browser's download events before clicking and returns the started file's confined path, bytes, SHA-256 and state. Files of a headless browser, and of a visible one with a throwaway profile (`persistent=False` or `privacy=True`), go to `~/.mcp-stealth/downloads/<instance>`; a visible browser with a kept profile saves where Chrome is set to.

`scroll(ref=...)` or `scroll(selector=...)` moves a list, panel or dialog that scrolls by itself, and gives its own position before and after.

When the page received no mouse or key event at all, `click`, `click_text`, `mouse_click_xy`, `fill` and `press_key` return an error that says so: a window of the browser itself, such as a warning about a leaked password, takes the input.
</details>

<details>
<summary><b>Several steps at once</b> (3)</summary>

`batch_actions`, `workflow_run`, `workflow_status`
</details>

<details>
<summary><b>Mouse and behaviour</b> (12)</summary>

`mouse_click_xy`, `mouse_move`, `mouse_drift`, `mouse_record`, `mouse_replay`, `mouse_down`, `mouse_up`, `mouse_drag_path`, `key_down`, `key_up`, `find_by_image`

`click(humanize=True)` and `mouse_click_xy(humanize=True)` approach along a curved path and hold the button 60 to 190 ms; `drag_and_drop(humanize=True)` and `mouse_drag_path(humanize=True)` travel to the start along a curve, then drag with a curve (given points stay exact), uneven pauses and a rest before the press. The older humanize_click was removed in 0.25.0: use these.

Real-time input, all trusted `Input.dispatch*Event`: `key_down` and `key_up` (or `press_key(hold_ms=400)`) hold a key, and a held key repeats after 500 ms as a keyboard does (`repeat=False` sends one keydown). `mouse_down`, `mouse_up` and `mouse_drag_path(points)` hold a button and draw a free path with the button's mask on every move (moves are added between points further apart than max_step_px, 5 by default, since a page that counts pointermoves ignores big jumps, and the result says how many moves went out and how the page reacted; verify=False skips that); `mouse_replay(button=...)` does the same for a recorded path, and without a button it sends moves only. `drag_and_drop(steps=, duration_ms=)` names where the pointer ended. Modifiers held with `key_down` (Shift, Control, Alt, Meta) are set on later key and mouse events, and every result lists what is still held. A held key or button is let go when the browser or the tab closes and when the person presses Take over, and the next result says so. All of them work as steps in `batch_actions` and `workflow_run`: `key_down`, `wait_for_function(poll_ms=20)` until the page is where you want it, `key_up`, with no model round trip between reading and pressing.
</details>

<details>
<summary><b>Waiting and checks</b> (14)</summary>

`wait_and_click`, `wait_for_pixel`, `wait_for`, `wait_for_change`, `wait_for_function`, `wait_for_navigation`, `wait_for_network_idle`, `wait_for_request`, `wait_for_response`, `wait_for_url`, `assert_clickable`, `assert_element_visible`, `assert_text_present`, `assert_url_matches`

`wait_for_change(selector="#answer", stable_ms=800)` waits until a text has changed and then stayed the same that long: an answer that streams in, search results that follow typing, a total that is worked out again.

`wait_for_pixel(region, condition)` waits on the screen, on the server, with no round trip per frame (on_timeout "result" returns a met:false result on a miss instead of an error; each box of regions may carry its own then_key or then_click; a whole viewport over 4 million device pixels, such as 1440x813 at devicePixelRatio 2, is searched at 1 image px per CSS px and says so): changed (differs from the first frame), color (pixels near a colour; returns their centroid and box), gone (that colour stayed away for stable_ms) or stable (no change for stable_ms). `find_by_image(region=, timeout_ms=)` and `click_at_image` search one area in memory and wait until the template appears. Positions are viewport CSS pixels, so `mouse_click_xy` takes them, and save_as in `workflow_run` keeps them. The frames come from the screencast when possible (about 16 ms a frame, measured on a local canvas page, headless) and otherwise from clipped captures (35 to 100 ms); every result names the source and the ms per frame it measured. This reads the screen, not the page. With no region it searches the whole viewport. components=True splits the matched pixels into connected objects (bbox, centroid and area each, largest first, small noise dropped), regions=[...] judges several boxes in one wait and says which met, frame_age_ms says how long ago the frame that met the condition reached the server, and then_key or then_click (with press_after_ms, counted from the frame) sends a real key or click on detection with no round trip and reports when it went out. Stream mode, duration_ms (up to 120000), keeps watching instead of stopping at the first detection: each box of regions is a lane that acts on every false-to-true edge (edge "rising", or "level"), with a per-lane cooldown_ms (default 80, a double press is refused and counted), press_after_ms that delays only that lane, and hold_ms that holds the key until the condition ends or the time is up. The whole loop runs on the server in one call on one screencast, and the reply is a press log (frame time, frame age, when the key was sent, lane, pixels), per-lane counts, frames seen, frames dropped and the longest gap between frames (note_dwell_ms says how long a note stays in its box, so a gap that could hide a note is named). A press is timed from where the note is, not only from the frame: a box with hit_y (the line to press at) and velocity_px_s, or velocity "measure" (the lane's note speed from successive frames of the leading edge), presses at the frame's time plus the distance left over the speed, and each row says detected_y, the speed and its source, and the planned delay; a note seen past the line is pressed at once and marked late. A press sent more than 25 ms after its planned time is marked late with its cause and counted. By default the reply is a summary (per-lane counts, suppressed, late, timing, gaps, the slowest and the unsent rows) and the whole press log is a private file under the exports folder (press_log_file); log="inline" puts the log in the reply. A cancelled call, a stopped workflow and Take over end it and let go of the keys it holds.

`wait_for_function(expression, then_key="ArrowLeft")` presses a real key as soon as the page's own check holds, with no round trip. With `press_value=True` the expression returns the keys to press, read ahead from the page: `[{key, in_ms, hold_ms}]`, up to 200 of them within 60 s, each sent at its time and reported with how late it was.
</details>

<details>
<summary><b>Recording</b> (2)</summary>

`record_start`, `record_stop`

`record_start` records the active tab to an MP4 in `~/.mcp-stealth/recordings/` (mode 0600). It has two methods. The default, `method="screencast"`, takes a picture from Chrome each time the page changes and writes the MP4 in the server, so it can draw a ring and captions and cut idle time; it reaches 60 frames a second up to 1920 wide (a 60 fps video gave 59.7) and about 25 at 3840 wide. `method="tab_capture"` lets Chrome encode the tab itself (H.264, with AAC sound when `audio=True`): 59 frames a second at 1920x1080 and at 3840x2160 on a 60 fps page (a playing 4K60 video gave 52), at the page's own size, with no ring, no caption and no idle cut; it needs `browser_launch(record_audio=True)` and is described below. The ring and the captions are drawn on the video frames by the server; nothing is added to the page. `captions="below"` (default) puts the captions in a strip below the page, so they never cover it; `"over"` draws a bar over the page's bottom rows only while a caption shows, and `"off"` draws none (the rings stay). fps goes up to 60 and max_width up to 3840: for a 1920x1080 page launch with `window_width=1920, window_height=1167` (the window keeps 87 px for its own bar, headless too; 1080 gave a page 992 px high), and for sharper text launch headless with `extra_args=["--force-device-scale-factor=2"]` and record with max_width=2560 (a form measured 1.5 times the size, a scrolled page 1.4 times when scaled to 1920). A pause longer than max_idle (default 2 s, 0 keeps real time) is shortened in the file, and the result says how much was cut. `record_stop` reports the codec, the frames received, written and dropped, the longest time the picture did not change, the video's length and the session's, and what it could not do.

Sound: launch with `browser_launch(record_audio=True)` and call `record_start(audio=True)`. The sound comes from Chrome's own tab capture, started in an isolated world the page's scripts cannot see, so video with DRM is recorded too (tested on a Widevine stream). While it records, the sound does not play on the speakers. With ffmpeg installed, `record_stop` puts the sound into the MP4 (AAC); without it the MP4 has no sound, the sound is kept as .webm file(s) beside it with the time each starts, and both `record_start` and `record_stop` say how to install ffmpeg (`brew install ffmpeg`, `apt install ffmpeg`, `winget install ffmpeg`). Measured on a page that beeps and flashes together: the sound was 50 to 93 ms behind the picture, steady over the recording. Limits: a recording with sound keeps real time (no idle cut); each navigation ends the page's recorder and the next page gets a new one, so about a second around a navigation has no sound; starting the capture gives the page a user activation, as a click would; and with record_audio=True Chrome is not muted and accepts a page's request to capture its own tab without asking, so launch with it only to record.

Tab capture: `record_start(method="tab_capture")`, with `audio=True` for the sound in the same file. Chrome's encoder writes the picture and the sound together, so the MP4 has its sound without ffmpeg (the sound measured 93 to 126 ms behind the picture, steady across a navigation). fps defaults to 60 and max_width to 3840; the capture is never larger than the page's own pixels, so a 1280x720 page gives a 1280x720 file. A page that paints less often gives fewer frames (fps_in_file in the result). As with the sound, each navigation starts a new part: with ffmpeg the parts are joined into one MP4 and about half a second to a second around each navigation is missing; without ffmpeg each page is its own MP4 and the result lists them. A 4K recording asks Chrome for about 60 Mbit/s, which Chrome treats as a target: a playing 4K60 video came out at 100 Mbit/s, about 12 MB a second (448 MB for 36 s). `annotate=True` and a max_idle above 0 are refused, since the frames never pass through the server.
</details>

<details>
<summary><b>Handing over to a person</b> (2)</summary>

`request_human_help`, `wait_for_human`
</details>

<details>
<summary><b>Images and files</b> (9)</summary>

`screenshot`, `screenshot_burst`, `screenshot_element`, `inspect_image`, `save_pdf`, `get_viewport_size`, `set_viewport_size`, `wait_for_download`, `download_list`

`inspect_image` accepts local files only under the managed screenshots and assets directories. A page cannot select a local file, even in those directories. Non-image errors report size, content type and status, not the body.

`screenshot_burst(region, count, interval_ms, combine)` takes up to 300 frames of a region in one call and combines them on the server: lighten (per-pixel maximum, which shows text hidden under a flashlight swept by points), darken, sheet (a contact sheet) or none (one PNG a frame). The result gives the interval reached against the one asked for. max_dimension shrinks the frames, and track=True with a color follows each object of that colour between frames and returns its positions and a velocity in CSS pixels per second (objects that cross swap ids; the reply lists the frames where tracks touched or merged). The result says when the call began (started_epoch), first_frame_after_ms from the call's start, source_open_ms and whether a screencast of the tab was already running; the first screencast of a tab sends its first frame 90 to 160 ms late, and a note says so. drag={from, to} turns a 360 degree view by mouse between frames, numbers the sheet and says after how many drags the turn completed and the degrees of each frame; with track=True, the reply also says how often objects go by in each lane.

`screenshot(marks=True)` draws a box and a number on each clickable element in view (60 at most, those in open shadow roots and iframes included) and lists them. Number 7 is ref `e7`, so `click(ref="e7")` needs no coordinates. Elements with something over them get no number and are counted. A plain element that only a script listens to (a custom dropdown, a map pin) and a card or row that can be dragged are numbered too. Refs of an earlier `browser_snapshot` stay valid.

`screenshot(region="changed")` crops to the pixels that differ from the tab's last picture (a screenshot, the last frame of `screenshot_burst`, or a `region="mark"`), 12 CSS px padded, and says `no change since <picture>, <age>` with no picture when nothing changed. The first call only records a baseline and returns the whole viewport. Changes under 40 CSS px squared (a text caret) are counted in the result and ignored; several separate areas come back as one box with each area listed. A scroll, a viewport size or a device pixel ratio change since the baseline is named and the whole viewport is returned instead. A baseline that was a region screenshot compares only that region, and the result says so. `region="mark"` records the whole viewport with no picture. `region="content"` trims uniform margins of any one colour and keeps 8 px round what is left. Each reports the crop box in viewport CSS pixels and works with scale=, format=, `output_mode="inline_image"` and as a step in `workflow_run` and `batch_actions`.
</details>

<details>
<summary><b>JavaScript</b> (3)</summary>

`evaluate`, `inject_init_script`, `app_state`
</details>

<details>
<summary><b>Network capture</b> (6)</summary>

`network_start`, `network_get`, `network_save_status`, `auth_capture`, `export_curl`, `export_har`
</details>

<details>
<summary><b>Request interception</b> (4)</summary>

`intercept_start`, `intercept_log`, `intercept_stop`, `dry_run`
</details>

<details>
<summary><b>HTTP without a browser</b> (7)</summary>

`http_request`, `http_request_status`, `http_request_cancel`, `http_request_retry`, `http_request_with_session`, `http_session_cookies`, `session_warmup`
</details>

<details>
<summary><b>Search and research</b> (9)</summary>

`web_search`, `site_search`, `scrape_markdown`, `smart_fetch`, `deep_research`, `social_research`, `social_digest`, `github_read`, `youtube_read`
</details>

<details>
<summary><b>Cookies and storage</b> (15)</summary>

`cookie_list`, `cookie_set`, `cookie_delete`, `cookie_import`, `cookie_export`, `localstorage_get`, `localstorage_set`, `sessionstorage_get`, `cache_clear`, `indexeddb_list`, `indexeddb_delete`, `storage_state_save`, `storage_state_load`, `storage_snapshot`, `storage_diff`

`storage_state_save` reads localStorage with its document origin. `storage_state_load` restores it only if the document still has that origin; a cross-origin redirect counts as a failed restore.

cookie_export writes the format of the Cookie-Editor extension by default, so a file pastes into Cookie-Editor, StorageAce or any tool that takes that JSON. Other formats: playwright (the format before 0.29.2), netscape (cookies.txt for yt-dlp, curl, wget) and header (name=value pairs for one URL). scope picks the cookies: page (what Chrome sends to the open tab, the default without url), site (a domain with all its subdomains, the default with url), host (that host and its parent domains only) or all. url takes several sites separated by commas. cookie_import reads all of these formats and then checks the browser: a cookie Chrome refused is named in the result.

`localstorage_set` sets or clears either store: `area="session"` for sessionStorage, `clear=True` to empty it. The older localstorage_clear, sessionstorage_set and sessionstorage_clear were removed in 0.25.0: use this.
</details>

<details>
<summary><b>Anti-bot and identity</b> (11)</summary>

`detect_anti_bot`, `detect_and_bypass`, `click_turnstile`, `verify_cf`, `solve_captcha`, `solve_recaptcha_ai`, `solve_turnstile_oscursor`, `fingerprint_audit`, `fingerprint_rotate`, `identity_pin`, `identity_show`
</details>

<details>
<summary><b>Vision</b> (4)</summary>

`vision_locate`, `vision_describe`, `vision_ocr`, `vision_check`
</details>

<details>
<summary><b>DevTools</b> (16)</summary>

`console_start`, `console_stop`, `console_get`, `console_clear`, `get_page_errors`, `performance_trace_start`, `performance_trace_stop`, `performance_metrics`, `performance_timeline`, `web_vitals`, `coverage_start`, `coverage_stop`, `memory_heap_snapshot`, `emulate_network`, `emulate_cpu`, `emulate_device`
</details>

### What the main tools do

<details>
<summary><b>Tools for agents</b></summary>

These keep token use down and remove guesswork when an agent drives a page.

| Tool | What it does |
|------|--------------|
| `describe_page` | A short JSON summary of title, headings, fields, actions and errors, far smaller than `accessibility_snapshot`. `iframes` lists the rendered iframes, largest first and at most five (current document URL and size, even with an empty `src`), only when there are any. `media_failed` and `media_note` appear only when a video or audio element failed to load: each names the (masked) URL and what a one-byte request from the page got, and says when a Cloudflare challenge answered instead of the file (open that URL once with `tab_new`, then reload); `navigate` adds the same `MEDIA:` line. `refused_requests` names the page's own requests that were refused, see below. `wait_stable=True` reports a quiet DOM interval; use `ready_text=` or `ready_selector=` for a visible readiness condition (both share the `max_wait` cap) |
| `smart_fill` | Fills a form by label text with fuzzy matching, and returns close candidates when a label is not found |
| `paste_text` | Sends the full paste event sequence, for frameworks that ignore a plain input event (untrusted events). With `html=` it gives a rich editor a trusted paste (real copy and paste key presses, headless) or a trusted drop (`method="drop"`, no clipboard, also headed) carrying text/html, and reports whether the page's event was trusted and which formatting tags the editor kept or dropped |
| `form_introspect` | Per-field detail: label, framework binding, validation state and constraints; use `selector=` (the old `form_selector=` spelling is accepted) |
| `click_and_wait` | Clicks and waits for navigation, URL, text, selector, request, `dom_change`, network activity or a download. `auto` succeeds only on positive evidence; otherwise it returns an error naming the watched signals, timeout, weak/excluded requests, and form validity; requests only to URLs the page also polls, or sent within 2 s of the page loading, read as `not verified`; auto returns on the first signal, not at the timeout; `expect="frame"` waits for a new child frame (a 3-D Secure challenge, out-of-process included) and reports its URL and how long after the click |
| `record_start`, `record_stop` | Record the active tab as an MP4 (H.264 where this machine can write it, else MPEG-4) for a tutorial. Chrome sends a frame only when the page changes, so the file repeats the last picture to keep a constant rate (`fps`, 1 to 60, default 10; Chrome sends up to 60 a second at 1920 wide and about 25 at 3840 wide). max_width is 320 to 3840 (default 1280). `annotate=True` (default) draws an orange ring for 0.6 s at each mouse press and a caption for each step, below the page by default (`captions`: `below`, `over` or `off`) (`Open example.com/signup`, `Click "Sign in"`, `Type into Email: john@...`, `Press Enter`). A caption never shows a value for a password field, a field with a secret-looking name or label (card, code, PIN, token) or a field it could not read; a typed value is cut to 40 characters, and a URL loses its query and fragment. The video still shows whatever the page itself shows. One recording per browser instance, of the tab active at the start; `max_seconds` (default 300, at most 1800) stops and saves by itself. max_idle (default 2.0, 0 or 0.5 to 60) shortens any pause with no click, no new caption and no real change of the picture to that many seconds; a blinking text caret is not a change, and the result gives duration_s (the video), session_s, idle_cut_s and idle_cuts. A caption appears when its step starts and stays until the next one. `record_stop` returns path, bytes, codec, fps, duration, session length, idle cut, frames received, written and dropped, the longest gap, the annotations drawn, the start and end URL and notes (a closed tab, a long gap, the limit). No frame at all is an error and leaves no file. `browser_close` and the other close tools finish a running recording first and name the file. `audio=True` (needs `browser_launch(record_audio=True)` or `spawn_browser(record_audio=True)`, refused with `testing_mode` or `profile_mode="light"`, which mute Chrome) records the tab's sound too, through Chrome's tab capture in an isolated world; it keeps real time (`max_idle` 0) and starts again on each new page. With ffmpeg the sound goes into the MP4, without it into .webm file(s) beside it with `starts_at_s`, and the result says how to install ffmpeg; the result gives `audio.merged`, `audio.segments`, `audio.max_volume_db` and a note when the sound is silent. `method="tab_capture"` (same launch flag) has Chrome encode the tab: fps 1 to 60 (default 60), max_width default 3840 and never above the page's pixels, the sound in the same MP4, no annotations and no idle cut; the result gives `fps_in_file`, `parts`, `part_log`, `joined_by_ffmpeg` and `files` when the parts are separate MP4s |
| `wait_for_download` | Waits for the next tracked browser download and returns filename, confined path, bytes, SHA-256 and state |
| `download_list` | Lists downloads tracked for this MCP session, including in-progress and terminal states |
| `set_permission` | Answers a page's permission request (camera, microphone, geolocation, notifications and more) as denied, granted or prompt, for one origin, then reads what the page sees. Session only. On an attached or the person's own browser, only a denial for one origin |
| `workflow_run` | Many steps in one call, with `foreach`, `if`, `save_as` and `${var}`. Use `save_as: "name[]"` in a loop to collect every parsed result; `${name}` and `${name[0].field}` reference the list. Discovery with `detect_content_pattern` can precede `extract_structured` in the same call. Vars above 200,000 characters are reported as large; in a run that finished, vars above 300,000 characters have their collected lists written whole to a private export file (replaced in vars with file, item count and character count) and then the largest remaining values cut to `{cut: true, variable, characters, head, note}`, listed in `vars_cut`, so a report does not reach megabytes. A tool step takes `fields: ["met", "regions.pressed"]` (dotted paths into its JSON result; a path through a list applies to every item): `save_as`, `${last}` and the report keep only those fields, the entry says the size before and any path the result did not have. Before the first step runs, every literal argument value (no `${...}` in it) is checked against the tool's advertised schema, so `combine="bogus"` on `screenshot_burst` is refused with the choices and a wrong type is named; steps under `continue_on_error` are left to the run. No code runs on the server, and `start_at="3.2.1"` resumes from a nested step. The result starts with `run_id`; `workflow_status` shows the run while it goes. `output="summary"` (default) returns counts per tool, failed steps, the results of readers, of `save_as` steps and of the last step. Collected steps point to `name[index]` instead of repeating the item; a successful summary leaves out `last.value` when it repeats the last collected item. `"failures"` returns counts and failed steps, and `"full"` lists the steps up to 200 and counts the rest in `completed_omitted`. After a failure all modes keep vars whole for resume, including large collected lists, and a `sleep` step pauses `{"seconds": 3}` or a random `{"min": 6, "max": 11}`, at most 300 s `min_gap_ms` (0 to 5000) spaces the steps, for a page that ignores input while it animates. `output="failures"` on a run without a failure still returns the `save_as` values (`saved`, bounded) and `last_result`. A tool result that is a plain number is saved as a number; a digit string that would lose digits as one stays text. |
| `workflow_status` | Shows a `workflow_run` that is going, finished or was cancelled: its state, the step it is on, steps executed, ok and failed, the last step's result line, how it ended and what is still held. Every `workflow_run` result starts with a `run_id` (give your own with `run_id=` to find a run you moved to the background). A client's cancellation ends the step in flight and the client hears only "Request cancelled"; here `cut_off_step` says which step that was. `stop=True` asks a running run to stop before its next step. Runs are remembered for the life of the server (the last 30). |
| `app_state` | Reads the state a React, Vue 2 or Vue 3 app keeps behind an element, for when the DOM lags the app: components from the element up (or from the root down), the large arrays, objects and strings in their props, state and hooks with paths such as `react:0.hooks[3]`, and `path=` reads one in full. Reading only: no setter, hook, method or computed value is called. Values under secret-named keys read `*** (N chars)` (`reveal_values=True` shows them). Production React minifies component names; a Vue 3 production build is read through its mounted vnode tree and shows no setup state of `<script setup>` components; Angular, Svelte and Preact are named, not read; no framework found is said plainly. |
| `storage_snapshot`, `storage_diff` | Compare cookies, storage and URL before and after an action |
| `wait_for` | `frame_url=` waits for a frame whose URL matches a regex, cross-origin frames included. A frame filled by a form post, as 3-D Secure does, has no `src` in the page, so a selector cannot find it |
| `list_frames` | Every frame with its URL. `max_url_len` (default 200, 0 for whole URLs) cuts a long URL and `url_cut` says how much went |
| `server_status` | The start-up profile cleanup shows the first 5 rows of each list and, for a longer one, the count and total size (`kept_with_data_more` and the like). `profile_report` lists every profile left. `cdp` names the current browser's DevTools host, port and websocket URL (null with no browser), and says so when the host is not a loopback address |
</details>

<details>
<summary><b>Search and research</b></summary>

These run without a browser and without a search API key, and use the stealth browser only when a page looks blocked or empty.

| Tool | What it does |
|------|--------------|
| `web_search` | Search results as title, URL and snippet. Bing by default, with Brave, DuckDuckGo and Exa as options. Without a browser first; an empty or unrelated result retries through the browser when one runs, and `browser_escalation` says whether it did. When another engine supplied the results, `results_from` names it |
| `site_search` | One site's own search as rows of named fields, in one call: Tokopedia (price, rating, sold, shop, city), Google Maps (rating, reviews, address, coordinates) and YouTube (channel, views, length). Tokopedia and Google Maps need a running browser. A page it can no longer read is an error, not "no results" |
| `scrape_markdown` | One URL as clean markdown, 70 to 98% smaller than the raw HTML |
| `smart_fetch` | Tries HTTP first and moves to the browser only when blocked |
| `deep_research` | Searches, fetches the top sources and returns markdown with citations |
| `social_research` | Who sells or makes something and how much attention it gets, across Reddit, Threads, Facebook and X. `cookie_files` re-imports your sessions on each call, which login-walled platforms need |
| `social_digest`, `github_read`, `youtube_read` | A Reddit community digest, GitHub repos and issues through the API, and YouTube metadata with transcripts |
</details>

<details>
<summary><b>HTTP with a browser fingerprint</b></summary>

`http_request` presents the TLS handshake of Chrome, Firefox or Safari. A pending call names `http_request_status(request_id=...)` first; the request may still complete, so do not resend. Slow calls return a request ID, which you follow with `http_request_status` or stop with `http_request_cancel`. `http_request_retry` replays a request only when you ask, and connection, read and unknown failures stay distinct. `http_request_with_session` reuses browser cookies and a bearer token seen earlier on the same origin. Both accept only http and https, send text arguments exactly as given, and take `reveal_values=True` to show credentials in the response. Redirects are followed up to 30 as before, with browser cookies scoped as before, but your own headers only go to the origin you asked for (scheme, host and port): `headers_not_forwarded` names any left behind, `redirects` lists each hop (also when a later hop fails), and a 303, or a 301 or 302 after a POST, continues as a GET without the body, as browsers do. `session_warmup` browses naturally before reaching a target.
</details>

<details>
<summary><b>Network capture and interception</b></summary>

`network_start` and `network_get` capture requests with headers and, on demand, response bodies. Chrome drops a body when its page navigates away, and `network_get` then says so. `network_start(keep_bodies=True)` has Chrome keep bodies outside the page so they can still be read: they stay in Chrome's memory for that tab until it closes, up to 64 MB in all, the oldest dropped first (`CAPTURE_BODY_BUFFER_BYTES` and `CAPTURE_BODY_MAX_BYTES` change it), and the result says so. It is off by default. Calling `network_start` again forgets the earlier requests, so later calls cannot look up their bodies, and a `network_get` still running across it returns an error instead of an old body. `network_get(resource_type="xhr,fetch")` leaves out documents, scripts and images, and `max_url_len` (default 200, 0 for whole URLs) cuts long URLs and says how much went. `fields` (`["status", "response_body.data.id"]`) returns only those fields, a JSON body's own included, and `limit=1` is the latest request. A reply over 50,000 characters leaves out the oldest entries and says how many. `export_curl` turns a captured request into a `curl` command and an `http_request` call. Prefer the second, because plain curl sends curl's own TLS fingerprint. `export_har` writes the capture to a HAR file.

Capture covers only this tab's CDP session, not out-of-process iframes, workers or service workers; `block_ads` and `save_bodies` use separate connections with their own target coverage. Capture is bound to the tab where it starts; selecting another tab does not move or stop it.

`network_get(full=True)` marks request headers `headers_source: "wire"` when Chrome reports what it sent for that request. If it reports only the page's headers, the source is `"page"` with a note: a missing header does not mean it was not sent. `export_har` records the same distinction in `request._headersSource` and masks credential fields, including cookies from the network.

`network_start(save_bodies=[{"url_pattern": "*/api/v4/pdp/*", "name": "pdp", "extract": ["data.item.title", "data.item.models[].{name,price}"]}])` writes the response bodies of matching URLs to `~/.mcp-stealth/exports/<date>/<name>.jsonl`, one JSON line per response (`{"meta": {request_url, page_url, ts, status, mime}, "body": ...}`), and nothing of a body to the transcript. It is for the JSON a page loads for itself behind headers only its own scripts can sign, for many pages in a row. It covers every tab and popup of the browser, past navigations and reloads, and also a popup that opens the API URL itself. `extract` keeps only some fields: `a.b` a key at each dot, `a[]` each element of a list, `{x,y}` at the end those keys; a path that finds nothing is null and named in `meta.missing`. The files are masked as `network_get` shows them (`reveal_values` as there), 0600, a new file past 50 MB. A plain `network_start()` leaves saving on; `save_bodies=[]`, closing the browser or the server's exit stop it. `network_save_status()` gives per name what matched, was saved, is pending and was not saved and why, the files with their size, and the last record's meta and top-level keys. Saving is refused in the person's own browser (the launcher's, or one reached with `attach_to_chrome`).

`intercept_start` pauses matching requests at the CDP layer to observe, cancel or mock them, including XHR and anything a page captured before your script ran. It turns itself off after a deadline, so a forgotten intercept cannot hang the page. When Chrome refuses to turn it off, `intercept_stop` is an error and `intercept_log` still shows it active: the handler then lets every request through, and calling `intercept_stop` again, or the deadline, tries again. Starting one on another tab meanwhile is refused. `dry_run` is the preset for exploring a logged-in account: it blocks POST, PUT, PATCH and DELETE and records what each would have sent, while reads keep working.
</details>

<details>
<summary><b>Anti-bot</b></summary>

`detect_anti_bot` identifies Cloudflare, DataDome, PerimeterX, Akamai, Kasada and Imperva on the current page. `detect_and_bypass` also applies the best approach this server has. `click_turnstile` and `verify_cf` click a Turnstile checkbox, with template matching as a fallback. `fingerprint_audit` compares the page with workers and frames, reports profile and browser observations, and names what it cannot measure. `identity_pin` keeps a stable identity and proxy per instance, and with `geo_match=True` a timezone, language and geolocation that match the proxy's exit address. `mouse_drift`, `mouse_record`, `mouse_replay`, `click(humanize=True)` and `type_text(humanize=True)` add natural movement and typing. The older name `humanize_type` is no longer listed; a call to it still works.

`solve_turnstile_oscursor(url=None, timeout_s=50.0)` tries a different path for an interactive full-page challenge. It opens a fresh headed Chrome without a CDP client, locates the checkbox in an OS screenshot, clicks with the real desktop cursor, then waits eight seconds before attaching CDP to read cookies. It transfers only site cookies through the storage-state loader and reports success only after the main browser returns HTTP 200 with no detected challenge. A click or a clearance cookie alone is not proof of access. An unsuccessful challenge is reported, not retried automatically.

- Launch the main browser first. Omit `url` to use its active tab. The main browser and sidecar need the same IP route and natural user agent; an explicit main-browser proxy or a user-agent mismatch is refused.
- This tool intentionally takes focus and moves the shared OS cursor. Keep the desktop free during the call. A per-user OS lock prevents simultaneous solver calls across server processes, but cannot stop a person or another desktop program from moving the pointer.
- macOS: run it with `uvx 'mcp-stealth-chrome[os-cursor]'` or install it with `uv tool install 'mcp-stealth-chrome[os-cursor]'` (`uv sync --extra os-cursor` for development). Without the extra the tool stops before doing anything and says the module is missing. Grant the controlling app or terminal **Accessibility** and **Screen Recording** in System Settings. `server_status` reports `os_cursor.available` without moving anything; right after a start it may say `still being measured` for a moment. The Python helper `os_input.is_available(prompt=True)` can request the Accessibility prompt; the MCP tool never changes permissions by itself.
- **Windows and Linux: not field-tested.** Windows uses native SendInput. Linux requires X11 and `xdotool`, or the `os-cursor` extra's python-xlib/XTEST fallback. Native Wayland is refused.
- `timeout_s` must be at least 16 seconds and bounds the attempt, not process cleanup. A standalone run takes about 16 to 20 seconds, but inside the MCP server native input and screen capture run slower: 35 timed out during scoring and 50 passed, so 50 is the default. Only the tool's own temporary profile, screenshot and mode-600 cookie file are overwritten and deleted. Overwriting is best effort, not a secure-erasure guarantee on SSD or copy-on-write storage. Cookies already transferred to the main browser remain there until expiry or deletion.
- Verification: a macOS local fixture passed native input, cookie handoff and main-browser HTTP 200 through a real MCP client. On `nopecha.com/demo/cloudflare` it passed 3 of 3 with `timeout_s=40` from one macOS machine and one IP, checked from the main browser (see Test results). This is not a claim of reliable Cloudflare access elsewhere.
</details>

<details>
<summary><b>DevTools</b></summary>

`performance_timeline` and `web_vitals` give load timing and Core Web Vitals without a trace. `performance_trace_start` saves a trace you can open in DevTools, and `coverage_start` shows unused JS and CSS. `memory_heap_snapshot` saves a V8 heap snapshot. `emulate_network`, `emulate_cpu` and `emulate_device` throttle and emulate, and `wait_for_network_idle` waits until no request is in flight.
</details>

<details>
<summary><b>Speed, memory and disk</b></summary>

| Option | Effect |
|--------|--------|
| `browser_snapshot(mode="fast")` | Skips computed styles, 2 to 3 times faster |
| `browser_snapshot(mode="viewport")`, `max_elements`, `container_selector` | Returns less on long pages |
| `browser_snapshot(diff_from_last=True)`, `delta=True` | Near-instant on an unchanged page, or marks only what changed |
| `browser_snapshot(changes_only=True)` | Returns only added, changed and gone elements and new page text since the previous snapshot; unchanged elements keep their refs |
| `screenshot(format="jpeg")`, `region`, `region_selector` | Smaller files and faster crops. Base64 output stays opt-in; inline/base64 results report `inline_bytes` and keep the full artifact on disk |
| `browser_launch(profile_mode="light")` | No images, background Chrome services or Chrome's built-in component extensions, for ordinary pages. It also drops the "Google" speech voices, which pages can see. Keep the default on protected sites |
| Every launch | Chrome's default apps (Google Docs Offline, Web Store Payments) are not installed. On a fresh profile, one page took 10 processes and about 0.9 GB instead of 12 and 1.1 GB, measured on one machine. Pages cannot tell the difference: `fingerprint_audit` reads the same |
| `navigate` | Looks for a Cloudflare challenge once after load and waits only when something points at one. Opening a local page went from 669 ms to 63 ms |
| `browser_close` | Asks Chrome to quit over CDP and returns when its processes are seen gone, about 0.75 s. Chrome writes its cookies on the way out, so a login made just before the close is kept; ended with a signal, as before, it lost cookies set in the last 30 seconds. A Chrome that does not exit within 5 seconds is still ended with a signal. Programs Chrome starts that are not part of the browser, such as the system updater, are left alone |
| Headless | The reported screen is your display's size, or 1920x1080 when it cannot be read, so the window fits its screen. Headless Chrome otherwise reports 800x600 with a 1280x800 window. `fingerprint_audit` warns when a window is larger than its screen |
| `browser_launch(testing_mode=True)` | Faster regression runs, with less stealth |
| `profile_report`, `profile_cleanup` | Size and use of every profile, and cleanup of caches. Cleanup previews unless `confirm=True`, and refuses main and named profiles and anything in use |
</details>

## Limits

- DataDome, Kasada, PerimeterX/HUMAN and ChatGPT's managed Turnstile are hard to pass with open source tools. A session saved after a manual login is the most reliable option, and commercial services may be needed in production.
- Datacenter IPs and fresh profiles get blocked more often. For search engines, a warm profile with `engine="brave"` returns the most, and an empty result page usually comes from the environment.
- Headless is easier to detect, so keep `headless=false` on difficult sites.
- A Chrome profile can only be open once at a time. A second browser on the same profile moves to a separate one and says so.
- Closed shadow roots cannot be read.
- The browser is driven through a DevTools port on 127.0.0.1. Any program running on the same computer, under any account, can find that port (a scan of every local port took 8.3 s) and read the browser's cookies in plain text through it, without the Keychain prompt that guards the cookie file. Web pages cannot: Chrome refuses a page's connection to it (the server no longer passes nodriver's `--remote-allow-origins=*`) and blocks public pages from local addresses. `--remote-allow-origins` in `extra_args` is kept only for named origins on this computer (`http://localhost:3000`, `http://127.0.0.1:8080`), and the launch result and `server_status.remote_allow_origins` say so; `*` or another host is refused. Do not keep accounts in a browser this server drives whose loss you could not undo, such as your main email, banking, crypto wallets or a password manager.
- On Windows, tests saw Google Chrome read back none of a profile's cookies after a relaunch, so a login may not survive a restart there. Linux and macOS keep them. This is being looked into.

## Configuration

### API keys

✅ 183 of the 191 tools need no key. These eight do:

| Tools | Key | Approximate cost |
|-------|-----|------------------|
| `solve_recaptcha_ai`, `vision_locate`, `vision_describe`, `vision_ocr`, `vision_check` | A vision model: OpenAI-compatible, Anthropic, or local Ollama | $0.001 to $0.03 per call (`vision_ocr(frames=N)` makes N calls; `read_timeout_s`, 2 to 60, default 25, bounds each read and a read that timed out is reported, not voted) |
| `solve_captcha` (Turnstile, reCAPTCHA v2 and v3, hCaptcha) | [CapSolver](https://capsolver.com) | $0.80 to $1.00 per 1000 |

`solve_recaptcha_ai` suits low volume with your own key. `solve_captcha` suits production, since a dedicated service handles more challenge types.

Add the key to the `env` block of the server config, or keep it in the macOS Keychain (`mcp-stealth-chrome keys set OPENAI_API_KEY`, see Settings). Environment keys are sent only to their paired environment address or the provider default. If a call supplies a different `base_url`, it must also supply its own `api_key`; otherwise the call is rejected before any request.

```json
"env": { "OPENAI_API_KEY": "sk-...", "OPENAI_MODEL": "your-vision-model" }
"env": { "ANTHROPIC_API_KEY": "sk-ant-...", "ANTHROPIC_MODEL": "your-vision-model" }
"env": { "OPENAI_BASE_URL": "https://api.groq.com/openai/v1", "OPENAI_API_KEY": "gsk_...", "OPENAI_MODEL": "your-vision-model" }
"env": { "OPENAI_BASE_URL": "http://localhost:11434/v1", "OPENAI_API_KEY": "ollama", "OPENAI_MODEL": "your-local-vision-model" }
"env": { "CAPSOLVER_KEY": "CAP-..." }
```

- ✅ Works: any current model that accepts images
- ❌ Fails: text-only models

Always set the model name. The built-in fallback may be out of date.

Any provider with `/v1/chat/completions` and `image_url` support works.

Order of use: arguments to the tool, then `OPENAI_*`, then `AI_VISION_*` (deprecated, it logs a warning), then `ANTHROPIC_*`.

### One server for many clients

By default each client starts its own server over stdio. With `--http`, one server handles them all, and each connection (`Mcp-Session-Id`) gets its own instances, tabs and logs. Another session's instance is refused until that session calls `instance_release`.

```bash
mcp-stealth-chrome --http                # http://127.0.0.1:8765/mcp
```

The server can act as whoever is logged in to its browsers, so access is restricted:

- ✅ A bearer token is always required, from `MCP_STEALTH_TOKEN` or `~/.mcp-stealth/http-token` (created mode 600 on first run, never printed). Send it as `Authorization: Bearer <token>`.
- ✅ Only loopback is allowed unless you pass `--allow-remote`. The token then travels unencrypted without a TLS proxy. Behind a proxy or on a wildcard address, name what clients use with `--allowed-host`.
- ✅ Host and Origin checks stay on, which blocks DNS rebinding from a web page.

<details>
<summary><b>Things to know</b></summary>

- A second session's default browser gets its own profile without the first session's logins. Use `instance_release` or `clone_chrome_profile` to share.
- Subagents on one connection count as one session and share state.
- Each session runs its own Chrome, so this saves server processes and not browser memory.
- When a client ends its session, its browsers wait to be claimed or closed by the idle timeout.
- Request interception and performance tracing work for one session at a time.
</details>

### Settings

Your own preferences live in one file, `~/.mcp-stealth/settings.json`, shared by every server on the machine. Change them from the overlay bar's **⋯** menu, or with the command:

```bash
uvx mcp-stealth-chrome settings                          # each setting, its value and where it came from
uvx mcp-stealth-chrome settings set overlay_bar compact
uvx mcp-stealth-chrome settings reset overlay_bar        # back to the default (reset alone: all of them)
```

A change applies to the next launch, and the overlay's bar, light, lock, cursor and fade-out time change at once on a browser already open. Choosing **Hidden** for the bar takes the **⋯** menu away with it (the bar still shows for a request for help or while you hold the browser); `settings reset overlay_bar` brings it back. Each setting has an environment variable of its own; one set in an MCP server's config wins over the file for that server (the list and `server_status.settings` show it as `env`), and the **⋯** menu shows it as fixed.

### Keys and proxy logins in the Keychain

On macOS an API key does not have to be written in an MCP config. Keep it in your login Keychain:

```bash
uvx mcp-stealth-chrome keys                              # which names are set, and where; never a secret's value
uvx mcp-stealth-chrome keys set OPENAI_API_KEY           # asks for the value, or reads it from standard input
uvx mcp-stealth-chrome keys remove OPENAI_API_KEY
uvx mcp-stealth-chrome keys set-proxy shop1              # asks for http://user:password@host:port
uvx mcp-stealth-chrome keys check-proxy shop1            # where it leaves from (one request to ipinfo.io)
uvx mcp-stealth-chrome keys remove-proxy shop1
```

- The names are `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL`, `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL`, `CAPSOLVER_KEY` and `EXA_API_KEY`. A key is read when a tool needs it, so no restart is needed.
- The environment wins. A key kept here is sent only to the address kept here (`OPENAI_BASE_URL`) or the provider's default.
- `set-proxy` pins the proxy to that instance and keeps only its login in the Keychain. The login goes to that exact proxy: when an agent pins another one, it is not used. A launch that cannot read it stops instead of going out without the proxy. A browser that is already running without it loads no page for a launch until it is closed.
- No tool can write or show these. A program running as you can still ask the Keychain for them, as it could read a config file.

### Profile inventory

`mcp-stealth-chrome profiles` is a read-only inventory of profile folders and MCP servers in the configured data folder. The default is a short table of name, state, server PID/client, browser PID and kind; use `--json` for machine-readable output, `--watch` to redraw about every two seconds (with `--json`, one JSON object per line), and `--sizes` to request slow folder-size calculations. Server and browser PIDs are validated with their recorded start times; stale records are never shown as running. The command never writes, deletes, or signals anything.

Example from a temporary data folder:

```text
$ mcp-stealth-chrome profiles --json
{"profiles": [{"name": "profile", "kind": "main", "state": "not_running"}], "servers": [], "identities": []}
```

| Setting | Values | Default | What it does | Variable |
|---------|--------|---------|--------------|----------|
| `agent_overlay` | on, off | off | The overlay on every visible launch: a light, a bar with **Take over**, a lock (macOS, `os-cursor` extra) | `MCP_STEALTH_AGENT_OVERLAY` |
| `overlay_bar` | full, compact, hover, off | full | The bar: a small one, one shown only while the pointer is over the window, or none while the agent works (then no lock either, since the bar's button is how you take over). Help requests and your hold always show it | `MCP_STEALTH_OVERLAY_BAR` |
| `overlay_light` | on, off | on | The light around the window | `MCP_STEALTH_OVERLAY_LIGHT` |
| `overlay_lock` | on, off | on | Keeps clicks off the page while the agent works | `MCP_STEALTH_OVERLAY_LOCK` |
| `agent_cursor` | on, off | off | The agent's cursor in the overlay (the bar's arrow button turns it on or off for one browser) | `MCP_STEALTH_AGENT_CURSOR` |
| `overlay_hide_after` | seconds, 1 to 86400 | 90 | Quiet time before the overlay fades out (not while a request for help or your hold shows) | `MCP_STEALTH_OVERLAY_HIDE_AFTER` |
| `dock_icon` | on, off | off | Visible browsers on new profiles run from Google Chrome Beta with the project icon, or Brave Beta with its own (macOS). See "Own Dock icon" under What tool results tell you | `MCP_STEALTH_DOCK_ICON` |
| `chrome_prompts` | off, on | off | Suppress Chrome's Save password and sign-in interception bubbles in profiles created or owned by this server, and in throwaway profiles also the leaked-password window, which blocks all input; `on` restores values this setting wrote | `MCP_STEALTH_CHROME_PROMPTS` |
| `antibot_tripwire` | pause, warn, off | pause | A site's verification page after a navigation or between workflow steps: stop and ask you, say so and go on, or nothing. See "A site's verification page" under What tool results tell you | `MCP_STEALTH_ANTIBOT_TRIPWIRE` |
| `upload_files` | safe, anywhere | safe | `upload_file` refuses hidden home folders, Library, server data, likely credential files and most paths outside your home; `anywhere` keeps the old behavior. Set it only when you intend to upload a protected file | `MCP_STEALTH_UPLOAD_FILES` |
| `antibot_rules` | your rules, per host | none | Your own verification pages, besides the built-in ones. Example below | `MCP_STEALTH_ANTIBOT_RULES` |
| `extensions` | folders | none | Unpacked extensions loaded into every browser this server starts, Chrome and Brave, temporary profiles too. Example below | `MCP_STEALTH_EXTENSIONS` |
| `page_masks` | list of `{site, selector or box, path, label}` | none | Parts of a site the agent must never read. `site` matches the host and its subdomains, `path` is an optional glob, `box` is `[x, y, width, height]` in viewport CSS pixels. The agent can add a mask with `page_mask`, never remove one: use `mcp-stealth-chrome settings masks list` and `masks remove N` | `MCP_STEALTH_PAGE_MASKS` |
| `tools` | `all`, or comma-separated groups | all | Tools advertised to the MCP client. Naming any group includes `core`; this is discovery only, not a security boundary | `MCP_STEALTH_TOOLS` |

For a smaller list, run `mcp-stealth-chrome settings set tools core` or add groups, for example `core,research`. Reconnect the MCP client: most clients read the list once per connection. `server_status.tools` shows what's hidden. Calls by name, including `batch_actions` and `workflow_run` steps, still reach unlisted tools.

Each row shows what a client receives for that setting, including `core` once. Sizes are compact UTF-8 JSON of the tool list returned to a client over stdio, with tokens estimated at four bytes each. The sizes include the annotations, which most clients keep from the model: without them `all` is 154,843 bytes and `core` 37,091.

| `tools` | What's listed | Tools | Bytes | Estimated tokens |
|---|---|---:|---:|---:|
| `core` | Everyday browsing, forms, recovery and human handoff | 41 | 40,845 | 10,211 |
| `browse` | Core plus more tab, viewport, upload, download, recording, permission, screen-reading and export controls | 68 | 66,570 | 16,642 |
| `research` | Core plus search, site search, extraction, HTTP and workflows | 67 | 69,240 | 17,310 |
| `stealth` | Core plus identity, mouse and vision tools | 69 | 64,987 | 16,247 |
| `debug` | Core plus inspection, network capture and performance tools | 81 | 70,963 | 17,741 |
| `profiles` | Core plus browser instances, profiles and storage | 70 | 64,625 | 16,156 |
| `all` | Every registered tool | 191 | 173,005 | 43,251 |

Your own extensions: list the folders that hold their `manifest.json`, as a JSON list or one absolute path, at most 20. Each launch names what it loaded and every folder it did NOT load, with the reason (not found, no manifest.json, or Chrome's own error). Only you set this list; no tool can, so a page that steers the agent cannot add one. A folder inside the server's data folder (`~/.mcp-stealth`) is refused, because tools write files there, and so is the whole list when the settings file sits in one of its output folders. Keep the extension where only you write, not in Downloads, where pages can save files. A browser that was already running (reused or reattached) keeps the extensions it started with, and the result says so. `privacy=True` loads the list too: it keeps nothing of the session, but your extensions are your choice.

```bash
mcp-stealth-chrome settings set extensions '["/Users/me/code/my-extension"]'
```

Your own verification pages, per host (a host covers its subdomains): `url` holds regular expressions searched in the path and query, never the host; `text` holds words of the page, in any case, read only on that host. At most 50 hosts, 20 patterns a list, 200 characters a pattern; a value with anything wrong is refused whole.

```bash
uvx mcp-stealth-chrome settings set antibot_rules '{"example.com": {"url": ["^/verify/", "[?&]scene=crawler_"], "text": ["Verify to continue"]}}'
```

### Environment variables

Set in the MCP server's config. The ones most people set:

| Variable | Purpose |
|----------|---------|
| `BROWSER_IDLE_TIMEOUT` | Seconds before an idle `spawn_browser` instance or HTTP-mode browser closes. Default 600, 0 means never |
| `MCP_STEALTH_TOKEN` | Token for HTTP mode |
| `MCP_STEALTH_DATA_DIR` | Folder used instead of `~/.mcp-stealth` for profiles, screenshots, exports and the rest. Chrome keeps your real home folder. The HTTP token stays in `~/.mcp-stealth` |

<details>
<summary><b>Advanced and internal variables</b> (35): limits, folders, tests and API keys</summary>

| Variable | Purpose |
|----------|---------|
| `BROWSER_IDLE_REAPER_INTERVAL` | How often idle browsers are checked. Default 60 |
| `BROWSER_LAUNCH_TIMEOUT`, `BROWSER_NAV_TIMEOUT`, `TOOL_ACTION_TIMEOUT` | Time limits for launching, navigating, and single actions |
| `CAPTURE_MAX_EVENTS`, `CAPTURE_MAX_INDEXED` | Size of the capture buffers |
| `MCP_STEALTH_APP_DIR` | Folder of the Chrome copy left by 0.13.0, which is removed. Default `~/.mcp-stealth/app` |
| `MCP_WINDOWLESS_CLOSE_SECONDS` | Seconds a visible browser may have no window before it is ended as quit. Default 3 |
| `MCP_STEALTH_QUIT_WATCHER` | Set to `0` to leave quitting to the server alone, without the per-browser watcher process |
| `MCP_STEALTH_CLOSE_WAIT` | Seconds a browser asked to quit is given to write its state and exit before it is ended with a signal. Default 5 |
| `MCP_STEALTH_PROFILE_REMOVE_WAIT` | Seconds a privacy profile's removal keeps trying after its browser has gone, while Windows still holds its files open. Default 15 on Windows, 0 elsewhere (three quick tries) |
| `MCP_STEALTH_PROFILE_GC` | Set to `0` to turn off the cleanup of leftover profiles when the server starts |
| `MCP_STEALTH_TABS_DIR` | Folder for the saved tab lists of `restore_tabs`. Default `~/.mcp-stealth/window-state` |
| `MCP_STEALTH_TAB_RECORD_DEBOUNCE` | Seconds after a tool call before the open tabs are saved. Default 2, 0 turns it off |
| `MCP_STEALTH_TAB_RECORD_PERIOD` | Seconds between saves of the open tabs while a browser runs. Default 30, 0 turns it off |
| `MCP_STEALTH_BRAVE_PATH` | Brave's executable, when it is not where Brave installs itself |
| `MCP_STEALTH_RESTORE_TABS_MAX_DAYS` | A saved tab list older than this is not reopened. Default 30, 0 means no limit |
| `MCP_STEALTH_RESTORE_TABS_MAX` | Tabs kept in a saved list. Default 30 |
| `MCP_STEALTH_RESTORE_TABS_MAX_PERSON` | Tabs kept for a browser you opened from the Dock launcher. Default 300 |
| `MCP_STEALTH_KEEP_ALIVE_MAX_HOURS` | Hours a browser kept with `keep_alive=True` may run with no server before its watcher ends it. Default 24, at most a year; anything not a positive finite number means 24 |
| `MCP_STEALTH_KEEP_ALIVE_DIR` | Folder for the records of kept browsers. Default `~/.mcp-stealth/keep-alive` |
| `MCP_STEALTH_LAUNCHER_DIR` | Where `install-launcher` builds the Dock launcher. Default `~/Applications` |
| `MCP_STEALTH_LAUNCHER_ACTIVATE` | Set to `0` so `open` leaves the browser behind the app in use instead of bringing it forward (tests) |
| `MCP_STEALTH_LAUNCHER_EXTRA_ARGS` | A JSON list of extra browser flags for `open`, used by tests |
| `MCP_STEALTH_ADBLOCK_DIR` | Folder for the filter lists and engine of `block_ads`. Default `~/.mcp-stealth/adblock` |
| `MCP_STEALTH_SETTINGS` | The settings file. Default `~/.mcp-stealth/settings.json` (in `MCP_STEALTH_DATA_DIR` when that is set) |
| `MCP_STEALTH_OVERLAY_DIR` | Folder for the files the server shares with the overlay. Default `$TMPDIR/mcp-stealth-overlay` |
| `MCP_STEALTH_OVERLAY_IDLE_AFTER` | Seconds without a tool call after which the agent counts as idle and the overlay's lock goes. Default 20 |
| `MCP_STEALTH_OVERLAY_CORNER` | The window corner the overlay's light follows: `<box>` or `<box>,<n>` (a superellipse; `n=2` is a circle). Default `37,4` on macOS 26 (measured), `10,2` before |
| `MCP_STEALTH_CLOSED_PROBE_MAX_NODES` | Largest document, in elements, whose closed shadow roots `browser_snapshot` reads through the DOM domain. 0 turns it off. Default 5000 |
| `MCP_STEALTH_ADBLOCK_DOWNLOAD_TIMEOUT` | Seconds a list download may take in all. Default 20 |
| `MCP_STEALTH_ADBLOCK_MAX_BYTES` | Largest list accepted, in bytes. Default 16 MB |
| `MCP_STEALTH_ADBLOCK_STALL` | Seconds ad blocking may go unanswered before it turns itself off for that browser. Default 3 |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL` | Vision model through any OpenAI-compatible API |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | Vision model through Anthropic |
| `CAPSOLVER_KEY` | Enables `solve_captcha` |
| `EXA_API_KEY` | Exa as a `web_search` engine. This and the six names above can be kept in the macOS Keychain instead (`mcp-stealth-chrome keys`) |
| `GITHUB_TOKEN`, `GH_TOKEN` | Higher rate limit for `github_read` |
| `RESEARCH_PROXY` | Proxy for the research tools |
</details>

## Development

```bash
git clone https://github.com/RobithYusuf/mcp-stealth-chrome
cd mcp-stealth-chrome
uv sync
uv run mcp-stealth-chrome                # stdio server
uv run pytest tests/ -q                  # fast tests
MCP_E2E=1 uv run pytest tests/ -q        # adds the real Chrome tests
```

CI runs on macOS, Ubuntu and Windows:

- the fast tests, with Python 3.11 and 3.13
- an install of the built wheel without `uv.lock`, then `server_status` through a real MCP client
- the real Chrome tests, headless

Tests that need a visible window or Chrome Beta run only on a developer's Mac.

[AGENTS.md](AGENTS.md) and the topic guides in [docs/agents/](docs/agents/) record the rules and platform facts behind the code.

## Related

[mcp-camoufox](https://github.com/RobithYusuf/mcp-camoufox) offers the same tool names and snapshot format on Firefox, for sites where Chromium is harder to get through.

Built with [nodriver](https://github.com/ultrafunkamsterdam/nodriver), [curl_cffi](https://github.com/lexiforest/curl_cffi), [FastMCP](https://github.com/modelcontextprotocol/python-sdk), [OpenCV](https://opencv.org) and [adblock-rust](https://github.com/brave/adblock-rust) (MPL-2.0, through the [python-adblock](https://github.com/ArniDagur/python-adblock) bindings). The EasyList and EasyPrivacy lists are by the EasyList authors (https://easylist.to) and are downloaded at run time. [stealth-browser-mcp](https://github.com/vibheksoni/stealth-browser-mcp) covers UI cloning and network hooks.

## License

MIT. See [LICENSE](LICENSE).
