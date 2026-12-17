"""console_start(mode="quiet"): console and error capture that does not enable Runtime.

Why: with the Runtime domain enabled, Chrome serialises a logged Error for DevTools, which runs the
page's Error.prepareStackTrace (measured on Chrome 159: a page sets it, calls console.log(new Error)
and sees the call). The Console domain delivers the text of console calls without that: its
messageAdded carries a formatted string, no argument objects, and the same probe stays false. The
Console domain does not report uncaught exceptions or unhandled rejections (measured, Chrome 159, and
the Log domain does not either), so a document-start script listens for them in the page and sends
each one to the server as a console.debug line that carries a secret prefix.

What the script must not do, because a page could notice: call anything the page can replace after
it ran (JSON.stringify, String methods, a getter of the event), read `error.stack` (that would run the
page's prepareStackTrace for an error the page never read), or change the page's own listeners. It
keeps pristine references from document start and builds its line with string concatenation only.
This module is free of browser imports.
"""
import secrets

# One secret per server process. A page cannot forge a line without knowing it: the script is
# registered through CDP and is not readable from the page.
_TOKEN = secrets.token_hex(8)
PREFIX = f"mcp-stealth-error-{_TOKEN}"
SEP = "\u0001"

_SCRIPT = r"""
(() => {
  try {
    const con = console, dbg = con.debug, ap = Reflect.apply, gopd = Object.getOwnPropertyDescriptor;
    const getter = (proto, name) => { const d = gopd(proto, name); return d && d.get; };
    const gMsg = getter(ErrorEvent.prototype, 'message'), gFile = getter(ErrorEvent.prototype, 'filename');
    const gLine = getter(ErrorEvent.prototype, 'lineno'), gCol = getter(ErrorEvent.prototype, 'colno');
    const gReason = getter(PromiseRejectionEvent.prototype, 'reason');
    const P = "__PREFIX__", S = "\u0001";
    const str = (v) => typeof v === 'string' ? v : (typeof v === 'number' || typeof v === 'boolean') ? '' + v : '';
    const send = (k, t, u, l, c) => { try { ap(dbg, con, [P + S + k + S + t + S + u + S + l + S + c]); } catch (_) {} };
    window.addEventListener('error', (e) => { try {
      if (!e.isTrusted) return;
      send('error', str(ap(gMsg, e, [])), str(ap(gFile, e, [])), str(ap(gLine, e, [])), str(ap(gCol, e, [])));
    } catch (_) {} });
    window.addEventListener('unhandledrejection', (e) => { try {
      if (!e.isTrusted) return;
      const r = ap(gReason, e, []);
      let t = str(r);
      if (!t && r !== null && (typeof r === 'object' || typeof r === 'function')) {
        const d = gopd(r, 'message'); t = d && ('value' in d) ? str(d.value) : '';
      }
      send('rejection', t, '', '', '');
    } catch (_) {} });
  } catch (_) {}
})();
"""


def script() -> str:
    """The document-start script, with this process's prefix in it."""
    return _SCRIPT.replace("__PREFIX__", PREFIX)


def parse_line(text: str):
    """The error a console line carries, or None for an ordinary console message."""
    if not isinstance(text, str) or not text.startswith(PREFIX + SEP):
        return None
    parts = (text[len(PREFIX) + 1:].split(SEP) + ["", "", "", "", ""])[:5]
    kind, message, url, line, col = parts
    if kind == "rejection":
        message = "Unhandled promise rejection: " + (message or "(no message)")
    entry = {"text": (message or "uncaught exception")[:500], "url": url or None,
             "line": int(line) if line.isdigit() else None}
    if col.isdigit():
        entry["column"] = int(col)
    return entry
