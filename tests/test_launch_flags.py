"""extra_args that would run a program on this machine, write page text outside the temporary
folder, or open DevTools to the network are refused before anything starts.

Measured on Chrome 158 (macOS): --renderer-cmd-prefix, --utility-cmd-prefix and --gpu-launcher
ran the program they name. The protocol tests below need no browser while the guard holds; with
the guard gone, the launch starts Chrome and the program writes the marker, so they fail.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest

from _protocol import Client, run_mark
from mcp_stealth_chrome import server, state

RUNNERS = ["--renderer-cmd-prefix", "--utility-cmd-prefix", "--gpu-launcher"]


@pytest.mark.parametrize("arg", [
    "--renderer-cmd-prefix=/bin/sh -c x", "-renderer-cmd-prefix=x", "--Utility-Cmd-Prefix=x",
    "--gpu_launcher=x", "  --gpu-launcher=x ", "--browser-subprocess-path=/tmp/x",
    "--remote-debugging-address=0.0.0.0", "--remote-debugging-address", "--log-file=~/.zshrc",
    "--log-net-log=relative.json", "--log-file", "--trace-startup-file=/etc/x",
    # From the review of 10 Dec 2026: extensions, a DevTools front end, a plugin path, another bind
    # switch, and unknown members of each kind caught by their ending.
    "--load-extension=/tmp/ext", "--disable-extensions-except=/tmp/ext", "--custom-devtools-frontend=file:///x",
    "--ppapi-plugin-path=/tmp/x", "--remote-debugging-host=0.0.0.0", "--future-helper-cmd-prefix=x",
    "--some-new-launcher=x", "--crash-dumps-dir=/Users/x", "--some-new-dir=~/Library/LaunchAgents",
    "--some-new-file=/Users/x/.zshrc", "--some-new-log=/Users/x/.profile",
    # Any origin, a remote one, one hidden in a list, an empty value, a user name on loopback.
    "--remote-allow-origins=*", "--remote-allow-origins=https://evil.test",
    "--remote-allow-origins=http://localhost:3000,*", "--remote-allow-origins", "--remote-allow-origins=",
    "--remote_allow_origins=*", "--remote-allow-origins=http://evil.test@127.0.0.1",
    "--remote-allow-origins=http://127.0.0.1.evil.test", "--remote-allow-origins=file://",
])
def test_a_switch_that_runs_writes_or_listens_is_refused(arg):
    refusal = server._dangerous_switch_refusal(["--no-first-run", arg])
    assert refusal.startswith("extra_args refused, nothing was started"), arg


@pytest.mark.parametrize("arg", [
    "--use-mock-keychain", "--disable-features=PaintHolding", "--host-resolver-rules=MAP * ~NOTFOUND",
    "--remote-debugging-address=127.0.0.1", "--remote-debugging-address=[::1]", "--lang=de-DE",
    f"--log-file={Path(tempfile.gettempdir()) / 'x' / 'chrome.log'}",
    f"--log-net-log={Path(tempfile.gettempdir()) / 'net.json'}", "renderer-cmd-prefix", "https://a.test/",
    "--user-data-dir=/Users/x/profile", "--profile-directory=Profile 1", "--disable-extensions",
    "--remote-debugging-host=127.0.0.1", "--enable-logging=stderr", "--net-log-capture-mode=Everything",
    "--remote-allow-origins=http://localhost:3000", "--remote-allow-origins=http://127.0.0.1:9,https://[::1]:8443",
])
def test_ordinary_switches_and_logs_in_the_temp_folder_pass(arg):
    assert server._dangerous_switch_refusal([arg]) == ""


def test_a_link_in_the_temp_folder_to_elsewhere_is_refused(tmp_path):
    link = tmp_path / "log"
    link.symlink_to(Path.home() / ".zshrc")
    assert server._dangerous_switch_refusal([f"--log-file={link}"])


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in program is a shell script")
class TestOverTheProtocol:
    @pytest.fixture(scope="class")
    def env(self, tmp_path_factory):
        root = tmp_path_factory.mktemp("flags")
        marker = root / "ran"
        program = root / "program.sh"
        program.write_text(f"#!/bin/sh\necho ran >> '{marker}'\nexit 1\n")
        program.chmod(program.stat().st_mode | stat.S_IEXEC)
        client = Client(env={"MCP_STEALTH_DATA_DIR": str(root / "data")})
        yield client, program, marker
        client.call("close_all_instances", _timeout=40)
        client.close()

    @pytest.mark.parametrize("flag", RUNNERS)
    def test_browser_launch_refuses_and_runs_nothing(self, env, flag):
        client, program, marker = env
        r = client.call("browser_launch", _timeout=60, headless=True, persistent=False,
                        extra_args=[f"{flag}={program}"])
        assert r.failed and "nothing was started" in r.text, r.text
        assert not marker.exists()

    def test_spawn_browser_refuses_and_runs_nothing(self, env):
        client, program, marker = env
        r = client.call("spawn_browser", _timeout=60, instance_id="flags", headless=True, persistent=False,
                        extra_args=[f"-utility-cmd-prefix={program}"])
        assert r.failed and "nothing was started" in r.text, r.text
        assert not marker.exists()

    @pytest.mark.parametrize("tool", ["workflow_run", "batch_actions"])
    def test_no_step_can_launch_a_browser(self, env, tool):
        """workflow_run and batch_actions call tools from an allowlist without the launch tools, so
        no step reaches extra_args at all."""
        client, program, marker = env
        step = {"tool": "browser_launch",
                "args": {"headless": True, "persistent": False, "extra_args": [f"--gpu-launcher={program}"]}}
        r = (client.call("workflow_run", _timeout=60, steps=[step], output="failures") if tool == "workflow_run"
             else client.call("batch_actions", _timeout=60,
                              actions=[{"type": "browser_launch", **step["args"]}]))
        assert "non-allowlisted tool: browser_launch" in r.text or "unknown action type: browser_launch" in r.text, r.text
        assert not marker.exists()

    def test_a_log_outside_the_temp_folder_is_refused(self, env):
        client, _program, _marker = env
        # A name of its own per run, removed whatever happens: a mutation run that disables the
        # guard lets Chrome write this file, and a leftover then failed every later run.
        target = Path.home() / f".mcp-stealth-flag-test-{uuid.uuid4().hex}"
        try:
            r = client.call("browser_launch", _timeout=60, headless=True, persistent=False,
                            extra_args=["--enable-logging", f"--log-file={target}"])
            assert r.failed and "--log-file" in r.text, r.text
            assert not target.exists()
        finally:
            target.unlink(missing_ok=True)


@pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="starts a real Chrome (MCP_E2E=1)")
@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in program is a shell script")
@pytest.mark.parametrize("flag", RUNNERS)
def test_the_attack_is_real_on_a_plain_chrome(tmp_path, flag):
    """Without this server, Chrome runs the program the switch names. If a Chrome release stops
    doing so, this fails, and the refusals above no longer prove they stop a real attack."""
    chrome = state.find_chrome_binary()
    if not chrome:
        pytest.skip("no Chrome found")
    marker = tmp_path / "ran"
    program = tmp_path / "program.sh"
    program.write_text(f"#!/bin/sh\necho ran >> '{marker}'\nexit 1\n")
    program.chmod(program.stat().st_mode | stat.S_IEXEC)
    profile = tmp_path / "profile"
    plain = subprocess.Popen(
        [chrome, f"--user-data-dir={profile}", "--headless=new", "--use-mock-keychain",
         "--no-first-run", f"{flag}={program}", *run_mark(), "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        while not marker.exists() and time.monotonic() < deadline and plain.poll() is None:
            time.sleep(0.25)
        assert marker.exists(), f"Chrome no longer runs the program named by {flag}"
    finally:
        plain.terminate()
        try:
            plain.wait(timeout=10)
        except subprocess.TimeoutExpired:
            plain.kill()
            plain.wait(timeout=10)
        shutil.rmtree(profile, ignore_errors=True)
