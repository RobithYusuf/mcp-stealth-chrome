"""Download lifecycle tools."""
from __future__ import annotations

import json

from .. import downloads as _downloads
from ..helpers import err, ok
from .._app import mcp


@mcp.tool()
async def wait_for_download(timeout: float = 30.0) -> str:
    """Wait for the next browser download that began since the last action.

    Returns filename, confined path, bytes, SHA-256, URL, state and total bytes. A timeout
    says no download was seen; that does not prove the action will not start one later.
    Canceled downloads include Chrome's observable terminal state and any server size-cap reason.
    """
    if timeout < 0:
        return err("wait_for_download: timeout must be non-negative; nothing was waited for")
    try:
        if not _downloads.tracking_active():
            return err("download tracking was not active for this browser; nothing was measured")
        record, _seen = await _downloads.wait(timeout)
        if record is None:
            return err(_downloads.result_for(None, timeout))
        return ok(json.dumps(record, indent=2, sort_keys=True))
    except Exception as exc:
        return err(f"wait_for_download: {exc}")


@mcp.tool()
async def download_list() -> str:
    """List downloads tracked in this MCP session, including in-progress and terminal states."""
    try:
        if not _downloads.tracking_active():
            return err("download tracking was not active for this browser; nothing was measured")
        return ok(json.dumps(_downloads.list_downloads(), indent=2, sort_keys=True))
    except Exception as exc:
        return err(f"download_list: {exc}")
