"""The `extensions` setting: folders only the person lists, loaded into every browser this server
starts. extra_args cannot load an extension (test_launch_flags), so this is the one way in."""

import asyncio
import http.server
import json
import os
import re
import sys
import threading
from pathlib import Path

import pytest

from _protocol import SAFE_ARGS, Client
from mcp_stealth_chrome import brave, extensions, server, settings

SETTING = settings.BY_KEY["extensions"]


def _abs(*parts):
    """An absolute folder on this OS: a leading / is not absolute on Windows, where it has no drive."""
    return os.path.join(os.path.abspath(os.sep), *parts)


@pytest.mark.parametrize("raw, expected", [
    (json.dumps([_abs("a", "b"), _abs("a", "b"), _abs("c")]), (_abs("a", "b"), _abs("c"))),
    (_abs("one", "path"), (_abs("one", "path"),)),
    ([os.path.join(_abs("x"), ".", "y")], (_abs("x", "y"),)),
    ("", ()),
])
def test_absolute_folders_are_taken(raw, expected):
    assert settings.parse(SETTING, raw) == (True, expected)


@pytest.mark.skipif(sys.platform != "win32", reason="a path with no drive is only 'not absolute' on Windows")
def test_a_path_with_no_drive_is_not_absolute_on_windows():
    """settings.parse_paths keeps its absolute-path rule: "/a/b" names no drive there, so it is refused."""
    assert settings.parse(SETTING, "/a/b") == (False, None)


@pytest.mark.parametrize("raw", [
    "relative/folder", '["/a", 3]', "[not json", ["/a"] * (settings.PATH_COUNT + 1), "/a\x00b",
    {"/a": 1}, "/" + "x" * settings.PATH_LENGTH,
])
def test_a_list_with_any_bad_entry_is_refused_whole(raw):
    assert settings.parse(SETTING, raw) == (False, None)


def test_the_home_folder_is_expanded():
    ok, value = settings.parse(SETTING, '["~/ext"]')
    assert ok and value == (os.path.join(os.path.expanduser("~"), "ext"),)


def test_the_default_is_none():
    assert settings.resolve("extensions") == {"value": (), "source": "default"}
    assert settings._shown(()) == "none" and settings._shown(("/a", "/b")) == "2 folders"


def test_no_tool_can_write_the_settings():
    """The list is the person's: a tool that wrote settings would let a page that steers the agent
    add an extension folder. Only settings.py (the command) and the overlay's menu write them."""
    package = Path(server.__file__).parent
    writers = [p.relative_to(package).as_posix() for p in sorted(package.rglob("*.py"))
               if p.name not in ("settings.py", "_agent_overlay.py")
               and re.search(r"settings\.(write|set_value|_merge_and_replace)\(", p.read_text(encoding="utf-8"))]
    assert writers == []


class _FakeConnection:
    def __init__(self, answer):
        self.answer, self.sent = answer, []

    async def send(self, generator):
        request = next(generator)
        self.sent.append(request)
        reply = self.answer(request["params"]["path"])
        if isinstance(reply, Exception):
            raise reply
        try:
            generator.send(reply)
        except StopIteration as done:
            return done.value


class _FakeBrowser:
    def __init__(self, answer):
        self.connection = _FakeConnection(answer)


def _extension(folder, name="Probe"):
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"manifest_version": 3, "name": name, "version": "1"}))
    return folder


def test_each_folder_is_named_loaded_or_not_with_the_reason(tmp_path):
    good = _extension(tmp_path / "good")
    refused = _extension(tmp_path / "refused", name="__MSG_appName__")
    empty = tmp_path / "empty"
    empty.mkdir()
    a_file = tmp_path / "file"
    a_file.write_text("x")

    def answer(path):
        return {"id": "abcdef"} if path == str(good.resolve()) else RuntimeError("Manifest is not valid")

    browser = _FakeBrowser(answer)
    folders = (str(good), str(refused), str(empty), str(a_file), str(tmp_path / "missing"))
    note = asyncio.run(extensions.load(browser, folders))
    assert "loaded Probe (abcdef)" in note, note
    assert f"{refused} (Manifest is not valid)" in note, note
    assert f"{empty} (no manifest.json in it)" in note and f"{a_file} (not a folder)" in note, note
    assert f"{tmp_path / 'missing'} (not found)" in note, note
    assert note.count("NOT loaded") == 1, note
    # Only folders that hold a manifest reach Chrome, by their resolved path.
    assert [r["params"]["path"] for r in browser.connection.sent] == [str(good.resolve()), str(refused.resolve())]


def test_nothing_is_said_or_sent_when_the_setting_is_empty():
    browser = _FakeBrowser(lambda path: {"id": "x"})
    assert asyncio.run(extensions.load(browser, ())) == ""
    assert browser.connection.sent == []


def test_a_failure_inside_the_loader_is_a_note_not_a_failed_launch(monkeypatch):
    async def broken(browser):
        raise OSError("disk gone")
    monkeypatch.setattr(extensions, "load", broken)
    note = asyncio.run(server._load_extensions(object()))
    assert note.startswith(" [extensions from your settings: NOT loaded (") and "disk gone" in note, note


# ── Real browsers, over a real MCP client ───────────────────────────────────

e2e = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="starts a real browser (MCP_E2E=1)")


class _Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<!doctype html><title>plain</title><p>plain</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("ext")
    ext = root / "marker-ext"
    ext.mkdir()
    (ext / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "Marker", "version": "1",
        "content_scripts": [{"matches": ["http://127.0.0.1/*"], "js": ["mark.js"], "run_at": "document_start"}],
    }))
    (ext / "mark.js").write_text("document.documentElement.dataset.markerExtension = 'ran';")
    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Page)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    missing = root / "not-there"
    client = Client(env={"MCP_STEALTH_DATA_DIR": str(root / "data"),
                         "MCP_STEALTH_EXTENSIONS": json.dumps([str(ext), str(missing)])})
    yield client, f"http://127.0.0.1:{site.server_address[1]}/", missing
    client.call("close_all_instances", _timeout=60)
    client.close()
    site.shutdown()


def _marked(client, url):
    nav = client.call("navigate", _timeout=60, url=url)
    assert not nav.failed, nav.text
    return client.call("evaluate", expression="document.documentElement.dataset.markerExtension || 'absent'").text


@e2e
@pytest.mark.parametrize("product", ["chrome", "brave"])
def test_the_listed_extension_runs_in_a_launched_browser(world, product):
    if product == "brave" and brave.find_brave() is None:
        pytest.skip("Brave is not installed")
    client, url, missing = world
    launched = client.call("browser_launch", _timeout=120, headless=True, persistent=False, browser=product,
                           extra_args=SAFE_ARGS)
    try:
        assert not launched.failed, launched.text
        assert "extensions from your settings: loaded Marker (" in launched.text, launched.text
        assert f"NOT loaded: {missing} (not found)" in launched.text, launched.text
        assert "ran" in _marked(client, url)
        again = client.call("browser_launch", _timeout=120, headless=True, persistent=False, browser=product,
                            extra_args=SAFE_ARGS)
        assert not again.failed and "not loaded again" in again.text, again.text
    finally:
        client.call("browser_close", _timeout=60)


@e2e
def test_the_listed_extension_runs_in_a_spawned_browser(world):
    client, url, _missing = world
    spawned = client.call("spawn_browser", _timeout=120, instance_id="ext-spawn", headless=True,
                          persistent=False, extra_args=SAFE_ARGS)
    try:
        assert not spawned.failed, spawned.text
        assert "extensions from your settings: loaded Marker (" in spawned.text, spawned.text
        switched = client.call("switch_instance", instance_id="ext-spawn")
        assert not switched.failed, switched.text
        assert "ran" in _marked(client, url)
    finally:
        client.call("close_instance", _timeout=60, instance_id="ext-spawn")


@e2e
def test_extra_args_still_cannot_load_one(world):
    client, _url, _missing = world
    refused = client.call("browser_launch", _timeout=60, headless=True, persistent=False,
                          extra_args=["--load-extension=/tmp/x"])
    assert refused.failed and "nothing was started" in refused.text, refused.text


# ── Review fixes (OMP, 10 Dec 2026) ─────────────────────────────────────────

@pytest.mark.skipif(sys.platform == "win32", reason=(
    "os.path.expanduser('~name') raises on POSIX when there is no such user, and on Windows only "
    "swaps the name into the profiles folder; see the Windows test below"))
def test_a_home_folder_of_no_user_is_refused_not_raised():
    assert settings.parse(SETTING, '["~definitely-no-such-user-zzzz/ext"]') == (False, None)


@pytest.mark.skipif(sys.platform != "win32", reason="expanduser('~name') never fails on Windows")
def test_a_home_folder_of_no_user_is_taken_and_reported_missing_at_launch_on_windows():
    ok, value = settings.parse(SETTING, '["~definitely-no-such-user-zzzz/ext"]')
    assert ok and len(value) == 1 and os.path.isabs(value[0])
    assert extensions._problem(Path(value[0])) == (None, "not found")


def test_a_folder_inside_the_data_folder_is_never_loaded(tmp_path, monkeypatch):
    """Tools write there at a caller's filename (screenshot, save_pdf, cookie_export, ...), so a
    page steering the agent could replace the manifest before the next launch."""
    data = tmp_path / "data"
    monkeypatch.setenv("MCP_STEALTH_DATA_DIR", str(data))
    inside = _extension(data / "exports" / "my-ext")
    outside = _extension(tmp_path / "code" / "my-ext")
    browser = _FakeBrowser(lambda path: {"id": "ok"})
    note = asyncio.run(extensions.load(browser, (str(inside), str(outside))))
    assert f"{inside} (inside the server's data folder" in note, note
    assert [r["params"]["path"] for r in browser.connection.sent] == [str(outside.resolve())]


def test_a_link_from_outside_into_the_data_folder_is_refused_too(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("MCP_STEALTH_DATA_DIR", str(data))
    target = _extension(data / "screenshots" / "ext")
    link = tmp_path / "looks-elsewhere"
    link.symlink_to(target)
    browser = _FakeBrowser(lambda path: {"id": "ok"})
    note = asyncio.run(extensions.load(browser, (str(link),)))
    assert "inside the server's data folder" in note and browser.connection.sent == [], note


def test_a_settings_file_in_a_folder_tools_write_lists_nothing(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("MCP_STEALTH_DATA_DIR", str(data))
    exposed = data / "exports" / "settings.json"
    monkeypatch.setenv("MCP_STEALTH_SETTINGS", str(exposed))
    monkeypatch.delenv("MCP_STEALTH_EXTENSIONS", raising=False)
    ext = _extension(tmp_path / "code" / "ext")
    settings.write({"extensions": [str(ext)]})
    browser = _FakeBrowser(lambda path: {"id": "ok"})
    note = asyncio.run(extensions.load(browser))
    assert "NOT loaded: the settings file" in note and browser.connection.sent == [], note
    # The default place, directly in the data folder, is out of every output tool's reach.
    monkeypatch.setenv("MCP_STEALTH_SETTINGS", str(data / "settings.json"))
    settings.write({"extensions": [str(ext)]})
    assert "loaded Probe (ok)" in asyncio.run(extensions.load(browser))


def test_an_already_running_browser_says_the_list_was_not_loaded_again(monkeypatch):
    monkeypatch.setenv("MCP_STEALTH_EXTENSIONS", "")
    assert extensions.not_reloaded_note() == ""
    monkeypatch.setenv("MCP_STEALTH_EXTENSIONS", json.dumps([_abs("somewhere", "ext")]))
    assert "not loaded again" in extensions.not_reloaded_note()


def test_a_pause_keeps_what_the_launch_set_up():
    from mcp_stealth_chrome import antibot
    trip = server._Trip(mode="pause", repeat=True, where="pending",
                        verdict=antibot.Verdict(trigger="rule", url="https://a.test/verify",
                                                host="a.test", path="/verify"))
    note = " [extensions from your settings: loaded Marker (abc)]"
    text = server._tripwire_render(trip, "browser_launch", "launched", launched=True, launch_notes=note)
    assert text.startswith("Error: antibot_paused") and text.endswith("Launch notes:" + note), text
    assert "Launch notes" not in server._tripwire_render(trip, "browser_launch", "launched", launched=True)


def test_a_case_variant_of_the_data_folder_is_still_the_data_folder(tmp_path, monkeypatch):
    """Round 2: on a case-insensitive volume /x/DATA/exports is /x/Data/exports, and a comparison by
    name alone let it through. The check also compares the folders themselves."""
    data = tmp_path / "Data"
    monkeypatch.setenv("MCP_STEALTH_DATA_DIR", str(data))
    _extension(data / "exports" / "ext")
    variant = tmp_path / "DATA" / "exports" / "ext"
    if not variant.exists():
        pytest.skip("this volume tells names apart by case")
    monkeypatch.setattr(extensions.state, "DATA_ROOT", data)
    browser = _FakeBrowser(lambda path: {"id": "ok"})
    note = asyncio.run(extensions.load(browser, (str(variant),)))
    assert "inside the server's data folder" in note and browser.connection.sent == [], note


def test_a_fresh_launch_that_pauses_keeps_its_notes(monkeypatch):
    """Round 2: _launch_result returned the pause before _tripwire_render, so a new launch's notes
    were still dropped there."""
    from types import SimpleNamespace
    from mcp_stealth_chrome import antibot
    trip = server._Trip(mode="pause", repeat=True, where="pending",
                        verdict=antibot.Verdict(trigger="rule", url="https://a.test/verify",
                                                host="a.test", path="/verify"))
    note = " [extensions from your settings: loaded Marker (abc)]"
    plan = SimpleNamespace(profile_info={}, used_fallback=False, dock_note=note)
    req = SimpleNamespace(url="https://a.test/")
    text = server._launch_result(req, plan, {}, suffix="", verify_suffix="", health_suffix="",
                                 place_suffix="", restore_suffix="", trip=trip)
    assert text.startswith("Error: antibot_paused") and text.endswith("Launch notes:" + note), text


def test_the_default_settings_file_under_another_spelling_is_still_trusted(tmp_path, monkeypatch):
    """Round 3: the top-level exception compared names, so a case variant of the data folder in
    MCP_STEALTH_SETTINGS refused the person's own list."""
    data = tmp_path / "Data"
    data.mkdir()
    variant = tmp_path / "DATA"
    if not variant.exists():
        pytest.skip("this volume tells names apart by case")
    monkeypatch.setenv("MCP_STEALTH_DATA_DIR", str(data))
    monkeypatch.setattr(extensions.state, "DATA_ROOT", data)
    monkeypatch.setenv("MCP_STEALTH_SETTINGS", str(variant / "settings.json"))
    monkeypatch.delenv("MCP_STEALTH_EXTENSIONS", raising=False)
    ext = _extension(tmp_path / "code" / "ext")
    settings.write({"extensions": [str(ext)]})
    note = asyncio.run(extensions.load(_FakeBrowser(lambda path: {"id": "ok"})))
    assert "loaded Probe (ok)" in note, note


def test_reuse_without_an_agent_tab_says_the_list_was_not_loaded_again(monkeypatch):
    """Round 3: the browser_launch path for a running browser whose active tab is not the agent's
    returned without the note, on a pause too."""
    monkeypatch.setenv("MCP_STEALTH_EXTENSIONS", json.dumps([_abs("somewhere", "ext")]))
    from mcp_stealth_chrome.tools import navigation
    async def paused(**kwargs):
        return "Error: antibot_paused: tab_new reached a verification page"
    monkeypatch.setattr(navigation, "tab_new", paused)
    text = asyncio.run(server._reuse_without_an_agent_tab("not yours.", "https://a.test/", None, None, None))
    assert text.startswith("Error: antibot_paused:") and "not loaded again" in text, text
    text = asyncio.run(server._reuse_without_an_agent_tab("not yours.", "", None, None, None))
    assert "not loaded again" in text, text
