"""Audit a throwaway headless Chrome on loopback, including real worker setup failures."""
import asyncio
import http.server
import importlib.util
import json
import os
import threading
import time

import pytest

from _protocol import SAFE_ARGS
from mcp_stealth_chrome import server
from mcp_stealth_chrome.identity import reduced_user_agent

pytestmark = pytest.mark.skipif(os.environ.get('MCP_E2E') != '1', reason='needs real Chrome')


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Set-Cookie', 'audit_test=not_in_report; Path=/; HttpOnly')
        self.end_headers()
        self.wfile.write(b'<!doctype html><title>Original page</title>')

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope='module')
def site():
    with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Site) as httpd:
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        yield f'http://127.0.0.1:{httpd.server_port}/'
        httpd.shutdown()


@pytest.fixture(scope='module')
def loop():
    with asyncio.Runner() as runner:
        yield runner.run


@pytest.fixture
def run(loop, tmp_path, monkeypatch):
    for key, name in [('DATA_DIR', 'data'), ('SETTINGS', 'settings.json'), ('ADBLOCK_DIR', 'adblock')]:
        monkeypatch.setenv('MCP_STEALTH_' + key, str(tmp_path / name))
    monkeypatch.setattr(server, 'IDENTITIES_DIR', tmp_path / 'data' / 'identities')
    # The data folder is read at import, so the variable above does not move the main profile:
    # without these the persistent case launched on the person's own ~/.mcp-stealth/profile (and
    # failed on an empty fallback whenever their server held it).
    monkeypatch.setattr(server, 'PROFILE_DIR', tmp_path / 'data' / 'profile')
    monkeypatch.setattr(server, 'PROFILES_ROOT', tmp_path / 'data' / 'profiles')
    # network_start(save_bodies=...) writes under EXPORT_DIR, also read at import: it wrote the
    # test's records into the person's ~/.mcp-stealth/exports.
    from mcp_stealth_chrome.tools import monitoring
    monkeypatch.setattr(monitoring, 'EXPORT_DIR', tmp_path / 'data' / 'exports')

    def invoke(name, **kwargs):
        text = loop(server.mcp._tool_manager._tools[name].fn(**kwargs))
        assert not text.startswith('Error:'), text
        return text

    try:
        yield invoke
    finally:
        invoke('browser_close')
        # The persistent launch made this test's folder the session's profile affinity, which
        # outlives the close; later in-process tests would resolve to it.
        from mcp_stealth_chrome import state
        state.set_profile_affinity(None)


async def _live_registrations():
    from nodriver.cdp import service_worker as cdp_sw
    tab = server.BrowserState.active_tab()
    scopes = []

    def updated(event):
        # Chrome's own component extensions keep registrations of their own; only web origins
        # are the probe's.
        scopes.extend(r.scope_url for r in event.registrations
                      if not r.is_deleted and r.scope_url.startswith(('http://', 'https://')))

    tab.add_handler(cdp_sw.WorkerRegistrationUpdated, updated)
    try:
        await tab.send(cdp_sw.enable())
        await asyncio.sleep(1)
        await tab.send(cdp_sw.disable())
    finally:
        tab.remove_handler(cdp_sw.WorkerRegistrationUpdated, updated)
    return scopes


@pytest.mark.parametrize('case', ['default', 'fingerprint', 'no_worker_identity', 'probe_failure', 'wrong_identity',
                                 'block_ads', 'save_bodies', 'persistent'])
def test_audit_contexts(case, run, site, monkeypatch, loop, tmp_path):
    if case == 'no_worker_identity':
        monkeypatch.setattr(server.worker_identity, 'begin', lambda *_: None)
    if case == 'block_ads' and importlib.util.find_spec('adblock') is None:
        pytest.skip('needs the adblock extra: uv sync --extra adblock')
    fingerprint = {'user_agent': reduced_user_agent('140')} if case == 'fingerprint' else None
    persistent = case == 'persistent'
    run('browser_launch', url=site, headless=True, persistent=persistent, extra_args=SAFE_ARGS,
        block_ads=case == 'block_ads', fingerprint=fingerprint,
        proxy='http://127.0.0.1:1' if case == 'probe_failure' else None)
    if case == 'save_bodies':
        started_capture = run('network_start', save_bodies=[{'url_pattern': '*', 'name': 'audit'}])
        assert not started_capture.startswith('Error:'), started_capture
    # A launch on the person's own profile is the failure this case must never repeat.
    used = str(getattr(server.BrowserState.browser.config, 'user_data_dir', '') or '')
    assert used and str(tmp_path) in used or not persistent, used
    original = server.BrowserState.active_tab()
    if case == 'probe_failure':
        async def fail(_browser):
            raise RuntimeError('probe unavailable')
        monkeypatch.setattr(server, '_open_background_tab', fail)
    if case == 'wrong_identity':
        run('fingerprint_rotate', user_agent=reduced_user_agent('130'))
    started = time.monotonic()
    text = run('fingerprint_audit')
    report = json.loads(text)
    print(f'{case}: {(time.monotonic() - started) * 1000:.1f} ms; critical: {report["critical"]}')
    assert 'audit_test' not in text and 'not_in_report' not in text and 'passed' not in report
    fp = report['fingerprint']
    assert fp['mode'] == 'headless' and fp['profile']['kind'] == ('main' if persistent else 'temporary')
    assert fp['profile']['cookies']['site'] == 1 and fp['profile']['cookies']['overall'] >= 1
    assert any('headed avoids' in w for w in report['warnings'])
    if not persistent:
        assert any('reCAPTCHA v3' in w for w in report['warnings'])
    assert any('headless=False' in step for step in report['next'])
    assert all(label in ' '.join(report['not_checked']) for label in ('TLS', 'IP reputation', 'TCP/IP', 'Behaviour'))
    assert server.BrowserState.active_tab() is original
    if persistent:
        # The profile's service worker database is LevelDB: a deleted registration stays in its
        # log as a tombstone until compaction, so its files change. What must not remain is a
        # live registration, which Chrome itself lists on ServiceWorker.enable.
        assert loop(_live_registrations()) == []
    assert run('get_url') == site
    assert run('evaluate', expression='navigator.serviceWorker.getRegistrations().then(rs => rs.length)') == '0'
    assert 'Original page' in run('tab_list')
    contexts = fp['contexts']
    if case in ('probe_failure', 'wrong_identity'):
        assert all('error' in contexts[k] for k in ('service_worker', 'same_origin_frame', 'cross_origin_frame'))
        assert any('service_worker not measured' in m for m in report['not_checked'])
        if case == 'probe_failure':
            assert not report['critical']
            assert any('service_worker not measured' in item for item in report['not_checked'])
        else:
            assert 'identity not verified' in contexts['service_worker']['error']
        return
    if case == 'no_worker_identity':
        for name in ('shared', 'service_worker'):
            assert 'error' not in contexts[name], (name, report['not_checked'])
            assert any(c.startswith(name + ' fullVersionList:') for c in report['critical']), report
            assert any(c.startswith(name + ' platformVersion:') for c in report['critical']), report
        assert any('request_human_help' in s for s in report['next'])
        return
    page = contexts['page']
    if case in ('block_ads', 'persistent'):
        measured = all(not contexts[scope].get('error') for scope in
                       ('service_worker', 'same_origin_frame', 'cross_origin_frame'))
        assert measured, report
    if case == 'save_bodies':
        if contexts['dedicated'].get('error'):
            assert any(item.startswith('dedicated not measured:') for item in report['not_checked'])
        else:
            assert contexts['dedicated'].get('user_agent') == page['user_agent']
    if fingerprint:
        assert page['user_agent'] == fingerprint['user_agent']
    for key in ('user_agent', 'brands', 'platform', 'hint_platform', 'full_version_list', 'platform_version',
                'languages', 'timezone', 'hardware_concurrency', 'device_memory'):
        assert page[key], key
        for scope in ('dedicated', 'shared', 'service_worker', 'same_origin_frame', 'cross_origin_frame'):
            assert contexts[scope].get(key) == page[key], (scope, key, contexts[scope], report['not_checked'])
    assert not report['critical'], report['critical']
