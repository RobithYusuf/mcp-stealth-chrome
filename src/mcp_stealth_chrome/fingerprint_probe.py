"""Read the same browser fields in pages, workers and frames. No external test site."""
from __future__ import annotations

import asyncio
import contextlib
import json
import secrets

# Keep an empty hint distinct from a missing one: an empty list/string in a
# worker opposite a populated page is precisely the disagreement of interest.
_FIELDS = r"""
async function readIdentity() {
  const n = navigator, u = n.userAgentData;
  const brands = list => list.map(b => b.brand + '/' + b.version);
  const result = {
    user_agent: n.userAgent, platform: n.platform, languages: n.languages.join(','),
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    hardware_concurrency: n.hardwareConcurrency, device_memory: n.deviceMemory,
    brands: u && brands(u.brands), hint_platform: u && u.platform
  };
  if (u) {
    try {
      const high = await u.getHighEntropyValues(['fullVersionList', 'platformVersion']);
      if (high.fullVersionList) result.full_version_list = brands(high.fullVersionList);
      result.platform_version = high.platformVersion;
    } catch (_) {} // Policy may withhold high-entropy fields only.
  }
  return result;
}
"""

FIELDS = {
    'user_agent': 'userAgent', 'brands': 'brands', 'full_version_list': 'fullVersionList',
    'platform_version': 'platformVersion', 'platform': 'platform', 'hint_platform': 'userAgentData.platform',
    'languages': 'navigator.languages', 'timezone': 'timezone',
    'hardware_concurrency': 'hardwareConcurrency', 'device_memory': 'deviceMemory',
}
LOCAL = ('service_worker', 'same_origin_frame', 'cross_origin_frame')

WORKERS = "(async () => {" + _FIELDS + r"""
  async function probe(shared) {
    let url, worker, timer;
    try {
      const script = readIdentity.toString() + (shared ? `
        onconnect = async e => {
          try { e.ports[0].postMessage(await readIdentity()); } finally { self.close(); }
        };` : `\nreadIdentity().then(data => postMessage(data));`);
      url = URL.createObjectURL(new Blob([script], {type:'text/javascript'}));
      worker = shared ? new SharedWorker(url) : new Worker(url);
      return await new Promise(resolve => {
        timer = setTimeout(() => resolve({error:'no worker reply'}), 5000);
        worker.onerror = () => resolve({error:'worker did not start (check worker-src policy)'});
        (shared ? worker.port : worker).onmessage = e => resolve(e.data);
      });
    } catch (_) { return {error:'worker unavailable (check origin and worker-src policy)'}; }
    finally {
      clearTimeout(timer);
      if (worker) shared ? worker.port.close() : worker.terminate();
      if (url) URL.revokeObjectURL(url);
    }
  }
  const page = await readIdentity();
  // Start the dedicated and shared probes in sequence. Body saving and adblock both
  // auto-attach workers; sequential startup avoids their setup clients racing this blob.
  const dedicated = await probe(false);
  const shared = await probe(true);
  return JSON.stringify({page, dedicated, shared});
})()
"""

_SERVICE = _FIELDS + r"""
self.onmessage = e => e.waitUntil(readIdentity().then(data => e.ports[0].postMessage(data)));
"""

# Registration code lives only in the server's page, never in an evaluation
# on the user's origin. A random directory is both the URL and the SW scope.
_PAGE = "<!doctype html><title>Local browser audit</title><body><script>" + _FIELDS + r"""
async function service() {
  let reg, channel, timer;
  try {
    reg = await navigator.serviceWorker.register('./sw.js');
    const timeout = new Promise((_, reject) => { timer = setTimeout(reject, 3000); });
    const ready = await Promise.race([navigator.serviceWorker.ready, timeout]);
    if (ready.scope !== reg.scope) return {error:'unexpected service worker scope'};
    channel = new MessageChannel();
    const reply = new Promise(resolve => { channel.port1.onmessage = e => resolve(e.data); });
    ready.active.postMessage('read', [channel.port2]);
    return await Promise.race([reply, timeout]);
  } catch (_) { return {error:'no service worker reply'}; }
  finally {
    clearTimeout(timer);
    if (channel) channel.port1.close();
    if (reg && !await reg.unregister()) throw Error('unregister failed');
  }
}
async function frame(origin) {
  const child = document.createElement('iframe');
  let listen, timer;
  try {
    return await new Promise(resolve => {
      listen = e => {
        if (e.source === child.contentWindow && e.origin === origin) resolve(e.data);
      };
      addEventListener('message', listen);
      timer = setTimeout(() => resolve({error:'no frame reply'}), 3000);
      child.src = origin + location.pathname + 'frame';
      document.body.appendChild(child);
    });
  } finally {
    clearTimeout(timer);
    removeEventListener('message', listen);
    child.remove();
  }
}
async function collect() {
  const worker = async shared => {
    let url, handle, timer;
    try {
      const script = readIdentity.toString() + (shared ?
        `onconnect=e=>readIdentity().then(v=>{e.ports[0].postMessage(v);self.close();});` :
        `readIdentity().then(v=>postMessage(v));`);
      url = URL.createObjectURL(new Blob([script], {type:'text/javascript'}));
      handle = shared ? new SharedWorker(url) : new Worker(url);
      return await new Promise(resolve => {
        timer = setTimeout(() => resolve({error:'no worker reply'}), 5000);
        handle.onerror = () => resolve({error:'worker did not start'});
        (shared ? handle.port : handle).onmessage = e => resolve(e.data);
      });
    } catch (_) { return {error:'worker unavailable'}; }
    finally {
      clearTimeout(timer); if (handle) shared ? handle.port.close() : handle.terminate();
      if (url) URL.revokeObjectURL(url);
    }
  };
  const worker = async shared => {
    let url, handle, timer;
    try {
      const script = readIdentity.toString() + (shared ?
        `onconnect=e=>readIdentity().then(v=>{e.ports[0].postMessage(v);self.close();});` :
        `readIdentity().then(v=>postMessage(v));`);
      url = URL.createObjectURL(new Blob([script], {type:'text/javascript'}));
      handle = shared ? new SharedWorker(url) : new Worker(url);
      return await new Promise(resolve => {
        timer = setTimeout(() => resolve({error:'no worker reply'}), 5000);
        handle.onerror = () => resolve({error:'worker did not start'});
        (shared ? handle.port : handle).onmessage = e => resolve(e.data);
      });
    } catch (_) { return {error:'worker unavailable'}; }
    finally {
      clearTimeout(timer); if (handle) shared ? handle.port.close() : handle.terminate();
      if (url) URL.revokeObjectURL(url);
    }
  };
  const [service_worker, same_origin_frame, cross_origin_frame, dedicated, shared] = await Promise.all([
    service().catch(() => ({error:'could not confirm service worker removal'})),
    frame(location.origin), frame(CROSS_ORIGIN), worker(false), worker(true)
  ]);
  return JSON.stringify({service_worker, same_origin_frame, cross_origin_frame, dedicated, shared});
}
</script>"""


@contextlib.asynccontextmanager
async def loopback_page():
    """Two ports give distinct trustworthy origins. Serve only this call's static files."""
    prefix = '/' + secrets.token_hex(16) + '/'
    files = {}
    clients = set()

    async def respond(reader, writer):
        clients.add(writer)
        try:
            head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 3)
            host = '127.0.0.1:%d' % writer.get_extra_info('sockname')[1]
            lines = head.decode('latin1').split('\r\n')
            method, path, _ = lines[0].split(' ')
            if method != 'GET' or 'host: ' + host not in (line.lower() for line in lines[1:]):
                return
            item = files.get((host, path))
            if not item:
                writer.write(b'HTTP/1.1 404 Not Found\r\nConnection: close\r\n\r\n')
            else:
                mime, data = item
                writer.write((f'HTTP/1.1 200 OK\r\nContent-Type: {mime}\r\nContent-Length: {len(data)}\r\n'
                              'Cache-Control: no-store\r\nConnection: close\r\n\r\n').encode())
                writer.write(data)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ValueError):
            pass  # A speculative socket may close without sending a request.
        finally:
            clients.discard(writer)
            writer.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(writer.wait_closed(), 1)

    async with contextlib.AsyncExitStack() as stack:
        async def listen():
            server = await stack.enter_async_context(await asyncio.start_server(respond, '127.0.0.1', 0))
            return '127.0.0.1:%d' % server.sockets[0].getsockname()[1]

        main, cross = await listen(), await listen()
        page = _PAGE.replace('CROSS_ORIGIN', json.dumps('http://' + cross))
        frame = ('<!doctype html><script>' + _FIELDS +
                 f'readIdentity().then(data => parent.postMessage(data, "http://{main}"));</script>')
        files[main, prefix] = ('text/html', page.encode())
        files[main, prefix + 'sw.js'] = ('text/javascript', _SERVICE.encode())
        files[main, prefix + 'frame'] = files[cross, prefix + 'frame'] = ('text/html', frame.encode())
        try:
            yield 'http://' + main + prefix
        finally:
            for writer in clients:
                writer.close()
            await asyncio.gather(*(asyncio.wait_for(w.wait_closed(), 1) for w in clients),
                                 return_exceptions=True)
