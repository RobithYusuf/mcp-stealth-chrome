"""identity_pin as a per-account profile, without a browser: fields, geo_match, profile settings.

The real-Chrome side is tests/test_identity_profile_e2e.py.
"""

import asyncio
import json
import os
import sys

import pytest

from mcp_stealth_chrome import geo_match, identity_prefs, patches, server
from mcp_stealth_chrome.tools import stealth


def pin(**kwargs):
    return asyncio.run(server.mcp._tool_manager._tools["identity_pin"].fn(**kwargs))


@pytest.fixture()
def pins(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "IDENTITIES_DIR", tmp_path)
    monkeypatch.setattr(stealth, "ensure_dirs", lambda: None)
    return tmp_path


BERLIN = {"ip": "203.0.113.7", "country": "DE", "city": "Berlin", "region": "Berlin",
          "timezone": "Europe/Berlin", "loc": "52.5200,13.4050", "service": "ipinfo.io",
          "via": "proxy", "looked_up_at": 1}


# ── fields ────────────────────────────────────────────────────────────────

def test_new_fields_are_checked_and_written_one_way():
    norm = server._normalize_fingerprint({"geolocation": " 52.52 , 13.405 ", "webrtc": "disable_non_proxied_udp",
                                          "timezone": "Europe/Berlin"})
    assert norm == {"geolocation": "52.52,13.405,100", "webrtc": "disable_non_proxied_udp",
                    "timezone": "Europe/Berlin"}
    bad_fields = [({"geolocation": "91,0"}, "outside"), ({"geolocation": "here"}, "lat,lon"),
                  ({"geolocation": "1,2,0"}, "more than 0"), ({"webrtc": "off"}, "webrtc must be")]
    if geo_match._have_zone_database():
        # Without a zone database (Windows without tzdata) a zone is checked by shape only, and
        # "Mars/Base" has the shape of one: see the test below.
        bad_fields.append(({"timezone": "Mars/Base"}, "IANA"))
    for bad, words in bad_fields:
        with pytest.raises(ValueError, match=words):
            server._normalize_fingerprint(bad)
    with pytest.raises(ValueError, match="IANA"):
        server._normalize_fingerprint({"timezone": "Not a zone"})


def test_every_install_has_a_zone_database():
    """Windows has none of its own; the tzdata dependency (Windows only) gives zoneinfo one, so a
    misspelt zone is refused there too and not taken by its shape."""
    assert geo_match._have_zone_database()
    with pytest.raises(ValueError, match="IANA"):
        server._normalize_fingerprint({"timezone": "Asia/Jakrta"})


def test_a_zone_unknown_to_python_is_taken_by_shape_only_without_a_zone_database(monkeypatch):
    monkeypatch.setattr(geo_match, "_have_zone_database", lambda: False)
    monkeypatch.setattr(geo_match, "ZoneInfo", lambda _n: (_ for _ in ()).throw(KeyError(_n)))
    assert server._normalize_fingerprint({"timezone": "Mars/Base"}) == {"timezone": "Mars/Base"}


def test_a_zone_name_is_checked_by_shape_where_python_has_no_zone_database(monkeypatch):
    monkeypatch.setattr(geo_match, "_have_zone_database", lambda: False)
    monkeypatch.setattr(geo_match, "ZoneInfo", lambda _n: (_ for _ in ()).throw(KeyError(_n)))
    assert geo_match.valid_timezone("Europe/Berlin") and geo_match.valid_timezone("UTC")
    assert not geo_match.valid_timezone("Not a zone") and not geo_match.valid_timezone("")


def test_language_for_a_country_and_none_for_an_unknown_one():
    assert geo_match.accept_language_for("id") == "id-ID,id,en-US,en"
    assert geo_match.accept_language_for("GB") == "en-GB,en"
    assert geo_match.accept_language_for("ZZ") is None
    fields, notes = geo_match.fields_from({**BERLIN, "country": "ZZ"})
    assert "accept_language" not in fields and "no language is known" in notes[0]
    assert fields == {"timezone": "Europe/Berlin", "geolocation": "52.52,13.405,100"}


def test_a_rotating_proxy_has_no_single_exit():
    assert "pool" in geo_match.single_exit("http://a:1|http://b:2")
    assert "{session}" in geo_match.single_exit("http://u-{session}:p@h:1")
    assert geo_match.single_exit("http://h:1") is None and geo_match.single_exit(None) is None


def test_the_timezone_goes_to_the_chrome_process(monkeypatch):
    monkeypatch.setattr(server.sys, "platform", "darwin")
    assert server._chrome_env({"timezone": "Europe/Berlin"}) == {"TZ": "Europe/Berlin"}
    monkeypatch.setattr(server.sys, "platform", "win32")
    assert server._chrome_env({"timezone": "Europe/Berlin"}) is None
    assert server._chrome_env({"accept_language": "de-DE"}) is None


# ── geo_match ─────────────────────────────────────────────────────────────

def test_geo_match_pins_the_place_and_caller_fields_win(pins, monkeypatch):
    sent = []

    async def lookup(proxy, **_kw):
        sent.append(proxy)
        return dict(BERLIN)

    monkeypatch.setattr(geo_match, "lookup", lookup)
    out = json.loads(pin(instance_id="a1", proxy="http://u:SECRET@h:1", geo_match=True,
                         fingerprint={"timezone": "Europe/Paris"}))
    assert sent == ["http://u:SECRET@h:1"]
    assert out["fingerprint"] == {"timezone": "Europe/Paris", "accept_language": "de-DE,de,en-US,en",
                                  "geolocation": "52.52,13.405,100", "webrtc": "disable_non_proxied_udp"}
    assert out["geo_match"]["set"] == {"accept_language": "de-DE,de,en-US,en",
                                       "geolocation": "52.52,13.405,100", "webrtc": "disable_non_proxied_udp"}
    assert "SECRET" not in json.dumps(out)
    stored = json.loads((pins / "a1.json").read_text())
    assert stored["geo"]["city"] == "Berlin" and stored["proxy"] == "http://u:SECRET@h:1"
    if os.name != "nt":  # on Windows a mode is only the read-only flag, so a file always reads 0o666
        assert oct(os.stat(pins / "a1.json").st_mode & 0o777) == "0o600"


def test_geo_match_without_a_proxy_says_whose_address_it_is(pins, monkeypatch):
    async def lookup(proxy, **_kw):
        assert proxy is None
        return dict(BERLIN, via="this machine's own connection (no proxy)")

    monkeypatch.setattr(geo_match, "lookup", lookup)
    out = json.loads(pin(instance_id="a2", geo_match=True))
    assert "webrtc" not in out["fingerprint"]
    assert any("this machine's own address" in n for n in out["notes"])


def test_a_failed_lookup_leaves_the_pin_as_it_was(pins, monkeypatch):
    pin(instance_id="a3", fingerprint={"timezone": "Asia/Jakarta"})
    before = (pins / "a3.json").read_text()

    async def lookup(proxy, **_kw):
        raise geo_match.GeoLookupFailed("ipinfo.io answered HTTP 429")

    monkeypatch.setattr(geo_match, "lookup", lookup)
    out = pin(instance_id="a3", geo_match=True)
    assert out.startswith("Error:") and "not changed" in out and "429" in out, out
    assert (pins / "a3.json").read_text() == before


def test_a_new_proxy_drops_the_old_lookup_and_says_so(pins, monkeypatch):
    async def lookup(proxy, **_kw):
        return dict(BERLIN)

    monkeypatch.setattr(geo_match, "lookup", lookup)
    pin(instance_id="a4", proxy="http://h:1", geo_match=True)
    out = json.loads(pin(instance_id="a4", proxy="http://other:2"))
    assert "geo" not in json.loads((pins / "a4.json").read_text())
    assert any("the proxy changed" in n for n in out["notes"])


def test_a_lookup_error_never_shows_the_proxy_login():
    async def go():
        return await geo_match.lookup("http://acct:SENTINEL_PW@127.0.0.1:9", timeout=3)

    with pytest.raises(geo_match.GeoLookupFailed) as caught:
        asyncio.run(go())
    assert "SENTINEL_PW" not in str(caught.value)


# ── profile settings ──────────────────────────────────────────────────────

def _prefs(udd):
    return json.loads((udd / "Default" / "Preferences").read_text())


def test_the_settings_are_written_and_the_old_ones_put_back(tmp_path):
    udd = tmp_path / "udd"
    (udd / "Default").mkdir(parents=True)
    (udd / "Default" / "Preferences").write_text(json.dumps({"intl": {"accept_languages": "en-US,en"},
                                                             "keep": 1}))
    fp = {"accept_language": "de-DE,de;q=0.9", "webrtc": "disable_non_proxied_udp"}
    assert identity_prefs.needs_write(udd, [], fp)
    assert identity_prefs.apply(udd, [], fp) is None
    prefs = _prefs(udd)
    assert prefs["intl"] == {"accept_languages": "de-DE,de", "selected_languages": "de-DE,de"}
    assert prefs["webrtc"] == {"ip_handling_policy": "disable_non_proxied_udp"} and prefs["keep"] == 1
    assert identity_prefs.needs_write(udd, [], {})  # the marker asks for the way back
    note = identity_prefs.apply(udd, [], {})
    assert "put back" in note
    prefs = _prefs(udd)
    assert prefs["intl"] == {"accept_languages": "en-US,en"} and "ip_handling_policy" not in prefs["webrtc"]
    assert not (udd / "Default" / identity_prefs.MARKER).exists()
    assert not identity_prefs.needs_write(udd, [], {})


def test_a_setting_changed_since_is_left_to_whoever_changed_it(tmp_path):
    udd = tmp_path / "udd"
    identity_prefs.apply(udd, [], {"accept_language": "de-DE"})
    prefs = _prefs(udd)
    prefs["intl"]["accept_languages"] = "fr-FR"  # the person, in Chrome's settings
    (udd / "Default" / "Preferences").write_text(json.dumps(prefs))
    note = identity_prefs.apply(udd, [], {})
    assert "left intl.accept_languages" in note
    assert _prefs(udd)["intl"]["accept_languages"] == "fr-FR"


def test_a_marker_that_is_a_link_is_refused(tmp_path):
    udd = tmp_path / "udd"
    (udd / "Default").mkdir(parents=True)
    (tmp_path / "elsewhere.json").write_text("{}")
    (udd / "Default" / identity_prefs.MARKER).symlink_to(tmp_path / "elsewhere.json")
    with pytest.raises(ValueError, match="link"):
        identity_prefs.check(udd, [])


# ── the Chrome process environment ────────────────────────────────────────

def test_chrome_env_reaches_only_the_start_it_was_set_for():
    patches.apply_all()
    script = [sys.executable, "-c", "import os; print(os.environ.get('TZ', 'unset'))"]

    async def spawn():
        proc = await asyncio.create_subprocess_exec(*script, stdout=asyncio.subprocess.PIPE)
        return (await proc.communicate())[0].decode().strip()

    async def go():
        token = patches.CHROME_ENV.set({"TZ": "Europe/Berlin"})
        try:
            inside = await spawn()
        finally:
            patches.CHROME_ENV.reset(token)
        return inside, await spawn()

    inside, after = asyncio.run(go())
    assert inside == "Europe/Berlin"
    assert after == os.environ.get("TZ", "unset")
    assert patches.status()["healthy"]


def test_start_chrome_sets_the_environment_for_its_start_only(monkeypatch):
    seen = []

    async def fake_start(config=None):
        seen.append(patches.CHROME_ENV.get())
        return object()

    class Config:
        host, port = "127.0.0.1", 0
        _mcp_chrome_env = {"TZ": "Europe/Berlin"}

    monkeypatch.setattr(server.nodriver, "start", fake_start)
    monkeypatch.setattr(server, "_record_pid_start", lambda _b: None)
    monkeypatch.setattr(server.run_marker, "mark", lambda _c: None)

    async def go():
        await server._start_chrome(Config())
        return patches.CHROME_ENV.get()

    assert asyncio.run(go()) is None
    assert seen == [{"TZ": "Europe/Berlin"}]


# ── Do Not Track and screen ───────────────────────────────────────────────

def test_dnt_and_screen_are_checked_and_written_one_way():
    assert server._normalize_fingerprint({"dnt": True, "screen": " 1512 X 982 "}) == {"dnt": "1", "screen": "1512x982"}
    assert server._normalize_fingerprint({"dnt": "off"}) == {"dnt": "0"}
    for bad, words in (({"dnt": "maybe"}, "dnt must"), ({"screen": "big"}, "WIDTHxHEIGHT"),
                       ({"screen": "100x100"}, "outside")):
        with pytest.raises(ValueError, match=words):
            server._normalize_fingerprint(bad)


def test_dnt_goes_into_the_profile_and_back_out(tmp_path):
    udd = tmp_path / "udd"
    identity_prefs.apply(udd, [], {"dnt": "1"})
    assert _prefs(udd)["enable_do_not_track"] is True
    assert "Do Not Track on" in identity_prefs.note({"dnt": "1"})
    identity_prefs.apply(udd, [], {})
    assert "enable_do_not_track" not in _prefs(udd)


def test_a_pinned_screen_is_the_headless_screen_and_named_when_not_applied(monkeypatch):
    monkeypatch.setattr(server.sys, "platform", "darwin")
    monkeypatch.setattr(server, "_real_screen", lambda: {"width": 3000, "height": 2000, "top": 0,
                                                          "bottom": 0, "left": 0, "right": 0})
    assert server._headless_screen_arg(1280, 800, [], "1512x982") == "--screen-info={1512x982 workAreaTop=25}"
    assert server._headless_screen_arg(1280, 800, ["--screen-info={800x600}"], "1512x982") is None
    assert server._headless_screen_arg(1280, 800, []) == "--screen-info={3000x2000}"
    fp = {"screen": "1512x982"}
    assert server._screen_note(fp, True, 1280, 800) == " [screen 1512x982]"
    assert "NOT applied" in server._screen_note(fp, False, 1280, 800)
    assert "larger than it" in server._screen_note(fp, True, 1600, 800)
    assert server._screen_note({}, False, 1280, 800) == ""


# ── browser per account, and every pin at once ───────────────────────────

def show(**kwargs):
    return asyncio.run(server.mcp._tool_manager._tools["identity_show"].fn(**kwargs))


def test_a_pinned_browser_is_used_only_when_the_launch_leaves_it_out(pins):
    assert server._pinned_browser("acct", None, False) == ("chrome", "")
    assert not pin(instance_id="acct", browser="Brave").startswith("Error")
    assert json.loads((pins / "acct.json").read_text())["browser"] == "brave"
    chosen, note = server._pinned_browser("acct", None, False)
    assert chosen == "brave" and "from the identity pin of 'acct'" in note
    chosen, note = server._pinned_browser("acct", "chrome", False)
    assert chosen == "chrome" and "as passed" in note and "says brave" in note
    assert server._pinned_browser("acct", "brave", False) == ("brave", "")
    assert server._pinned_browser("acct", None, True) == ("chrome", "")  # privacy ignores pins


def test_pinning_a_browser_keeps_the_rest_and_can_be_removed(pins):
    pin(instance_id="acct", fingerprint={"timezone": "Asia/Jakarta"}, proxy="http://u:SECRETPW@h:1")
    r = pin(instance_id="acct", browser="brave")
    assert "SECRETPW" not in r and "own profile folder" in r, r
    data = json.loads((pins / "acct.json").read_text())
    assert data["fingerprint"] == {"timezone": "Asia/Jakarta"} and data["proxy"].endswith("@h:1")
    assert "browser" in json.loads((pins / "acct.json").read_text())
    pin(instance_id="acct", fingerprint={"dnt": "1"})
    assert json.loads((pins / "acct.json").read_text())["browser"] == "brave"  # left out: kept
    pin(instance_id="acct", browser="")
    assert "browser" not in json.loads((pins / "acct.json").read_text())
    before = (pins / "acct.json").read_text()
    r = pin(instance_id="acct", browser="firefox")
    assert r.startswith("Error") and "nothing was changed" in r
    assert (pins / "acct.json").read_text() == before


def test_every_pin_is_listed_masked_and_an_unreadable_one_is_named(pins):
    pin(instance_id="a1", proxy="http://u:SECRETPW@h:1", browser="brave")
    pin(instance_id="b2", fingerprint={"timezone": "Europe/Berlin"})
    (pins / "broken.json").write_text("{not json")
    (pins / "a1.json.123.tmp").write_text("x")
    listed = json.loads(show(all_instances=True))
    assert listed["count"] == 3 and "SECRETPW" not in json.dumps(listed)
    by_id = {p["instance_id"]: p for p in listed["pins"]}
    assert by_id["a1"]["browser"] == "brave" and by_id["a1"]["proxy"].endswith("@h:1")
    assert by_id["b2"]["browser"] == "chrome" and by_id["b2"]["fingerprint"] == {"timezone": "Europe/Berlin"}
    assert "unreadable" in by_id["broken"] and by_id["a1"]["running_here"] is False
    assert "SECRETPW" in show(all_instances=True, reveal_values=True)
    assert show(instance_id="a1", all_instances=True).startswith("Error")


def test_no_pin_is_an_empty_list_and_a_missing_one_names_the_others(pins):
    assert json.loads(show(all_instances=True))["pins"] == []
    pin(instance_id="a1", browser="brave")
    r = show(instance_id="nobody")
    assert r.startswith("Error") and "pinned: a1" in r, r


def test_another_sessions_pins_are_counted_not_shown(pins, monkeypatch):
    pin(instance_id="mine", browser="brave")
    pin(instance_id="theirs", browser="chrome")
    monkeypatch.setattr(server.BrowserState, "foreign_instance",
                        classmethod(lambda cls, iid: "foreign" if iid == "theirs" else None))
    listed = json.loads(show(all_instances=True))
    assert [p["instance_id"] for p in listed["pins"]] == ["mine"] and "1 pin(s)" in listed["other_sessions"]
