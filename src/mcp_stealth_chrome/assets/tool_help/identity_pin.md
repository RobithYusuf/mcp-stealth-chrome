Persist a stable identity + proxy for one browser instance, one per account.

Future browser_launch/spawn_browser calls for that instance apply the pin
automatically; a browser already running keeps its identity until it is launched
again. Omitted fields preserve an existing pin. Fields never set follow the real
browser, so pinning only a proxy leaves the identity as it is.

fingerprint fields: user_agent, platform, timezone (IANA, "Asia/Jakarta"),
accept_language ("id-ID,id,en-US,en"), geolocation ("lat,lon" or "lat,lon,accuracy_m";
what navigator.geolocation answers once the person allows a site to ask, no
permission is given), webrtc (Chrome's policy: "disable_non_proxied_udp" sends WebRTC
only through the proxy, also "default", "default_public_interface_only",
"default_public_and_private_interfaces"), dnt ("1" sends Do Not Track, "0" does not),
screen ("1512x982", headless only: a visible browser shows the real display). The
language, webrtc and dnt are written into the profile at launch, so pages and their
workers read the same values.

geo_match=True: looks up where the pin's proxy leaves the internet with one HTTPS
request to ipinfo.io sent through that proxy (no proxy: this machine's own address),
then pins the timezone, language and geolocation of that place, and webrtc
"disable_non_proxied_udp" when there is a proxy. Fields passed in fingerprint win.
A lookup that fails changes nothing. A rotating proxy (a|b, {session}) has no single
exit and is refused; run it again after changing the proxy.

browser: "chrome" or "brave", the browser browser_launch and spawn_browser use for this
instance when their browser is left out (one passed there wins, and the result says so).
Each keeps its own profile folder, so moving an account to the other browser starts it
without that account's logins. "" removes it (Chrome again).

A proxy login the person keeps in the macOS Keychain (`mcp-stealth-chrome keys set-proxy <instance>`)
shows as "proxy_login": "keychain" beside a proxy without a login. Pinning other fields, or the same
proxy again, keeps it; another proxy goes without it, and the notes say so.
