"""The audit distinguishes disagreements, missing data and measured empty values."""
import asyncio
from types import SimpleNamespace

import pytest

from mcp_stealth_chrome import server
from mcp_stealth_chrome.tools import diagnostics as audit


def test_missing_hints_are_not_empty_hints():
    contexts = {'page': {'platform_version': '14.0.0', 'full_version_list': ['Chrome/158']},
                'shared': {'platform_version': '', 'full_version_list': []},
                'service_worker': {'error': 'unavailable'}}
    critical, checked, missing = [], [], []
    audit._compare_contexts(contexts, False, critical, checked, missing)
    assert {s.split(':')[0] for s in critical} == {'shared platformVersion', 'shared fullVersionList'}
    assert not checked
    assert 'service_worker not measured: unavailable' in missing


@pytest.mark.parametrize('folder, kind', [('profile', 'main'), ('brave-profile', 'main'),
    ('profiles/profile', 'named'), ('brave-profiles/profile-pid1', 'named'),
    ('profile-pid99', 'fallback'), ('brave-profile-pid42', 'fallback'), ('profile-pidX', 'custom')])
def test_profile_kind_uses_the_actual_directory(tmp_path, monkeypatch, folder, kind):
    monkeypatch.setattr(server, 'PROFILE_DIR', tmp_path / 'profile')
    monkeypatch.setattr(server, 'PROFILES_ROOT', tmp_path / 'profiles')
    monkeypatch.setattr(server.BrowserState, 'current_profile_dir', tmp_path / folder)
    monkeypatch.setattr(server.BrowserState, 'current_privacy', False)
    assert audit._profile_kind(False) == kind
    assert audit._profile_kind(True) == 'unknown'


def test_site_counts_and_unavailable_cookie_store():
    async def cookies():
        return [SimpleNamespace(domain=d) for d in ('.example.org', 'www.example.org', 'notexample.org')]

    async def broken():
        raise RuntimeError('private cookie details')

    jar = SimpleNamespace(get_all=cookies)
    browser = SimpleNamespace(cookies=jar)
    missing = []
    out = asyncio.run(audit._profile_report(browser, 'www.example.org', False, missing))
    assert out['cookies'] == {'site': 2, 'overall': 3} and not missing
    jar.get_all = broken
    out = asyncio.run(audit._profile_report(browser, 'www.example.org', False, missing))
    assert out['cookies'] == {'site': None, 'overall': None}
    assert 'not measured' in missing[0] and 'private' not in missing[0]


def test_desktop_dimensions_and_permissions():
    fp = dict(mode='headed', outer='1200x820', inner='1200x720', screen='1440x900', avail='1440x875',
              notification_state='prompt', notification_permission='default', plugins=5, mime_types=2,
              canvas_stable=True, webgl_vendor='Mesa', webgl_renderer='ANGLE (Mesa)')
    warnings, missing = [], []

    def check(normal, label, detail, severity='critical'):
        if not normal:
            assert severity == 'warning'
            warnings.append(label)

    audit._check_display(fp, False, check, warnings, missing)
    assert fp['permissions_consistent'] and not warnings and not missing
    fp.update(mode='headless', inner=fp['outer'], avail=fp['screen'], notification_permission='denied',
              plugins=0, mime_types=0, webgl_renderer='ANGLE (SwiftShader)')
    audit._check_display(fp, False, check, warnings, missing)
    assert not fp['permissions_consistent']
    assert {'inner vs outer dimensions', 'available screen area', 'Notification.permission',
            'navigator.plugins', 'navigator.mimeTypes', 'WebGL renderer'} <= set(warnings)


def test_background_target_cleanup_after_discovery_failure():
    from nodriver.cdp import target as cdp_target
    class Conn:
        def __init__(self): self.closed = []
        async def send(self, command, **kwargs):
            command = next(command)
            method = command['method']
            if method == 'Target.createTarget': return cdp_target.TargetID('leaked-target')
            if method == 'Target.getTargets': raise RuntimeError('refresh failed')
            if method == 'Target.closeTarget': self.closed.append('leaked-target'); return True
            return None
    class Browser:
        connection = Conn()
        tabs = []
        async def update_targets(self): raise AssertionError('must not use update_targets')
    with pytest.raises(RuntimeError):
        asyncio.run(server._open_background_tab(Browser()))
    assert Browser.connection.closed == ['leaked-target']


def test_every_probe_script_parses(tmp_path):
    """A syntax error in the probe page leaves readIdentity and collect undefined, so every local
    context reads as "probe tab identity not verified". A duplicated `const worker` did that."""
    import re
    import shutil
    import subprocess
    from mcp_stealth_chrome import fingerprint_probe as probe

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed: the probe scripts are checked with node --check")
    page = probe._PAGE.replace("CROSS_ORIGIN", '"http://127.0.0.1:1"')
    scripts = {
        "workers": probe.WORKERS,
        "service_worker": probe._SERVICE,
        "page": re.search(r"<script>(.*)</script>", page, re.S).group(1),
        "frame": probe._FIELDS + 'readIdentity().then(data => parent.postMessage(data, "http://127.0.0.1:1"));',
    }
    for name, source in scripts.items():
        path = tmp_path / f"{name}.js"
        path.write_text(source)
        checked = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, timeout=30)
        assert checked.returncode == 0, (name, checked.stderr)
