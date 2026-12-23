"""The site_search page scripts in a real Chrome, on local copies of the pages' structure. Needs MCP_E2E=1."""
import asyncio
import contextlib
import dataclasses
import http.server
import json
import os
import pathlib
import threading

import pytest

from mcp_stealth_chrome import server, site_search as recipes

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")
FIX = pathlib.Path(__file__).parent / "fixtures" / "site_search"


class _Site(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_a):
        pass

    def do_GET(self):
        path = self.path
        if "gone" in path:
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
            return
        if "nothing" in path:
            body = ("Oops, produk nggak ditemukan" if path.startswith("/search") else "Google Maps can't find nothing")
        elif "changed" in path:         # the same page after a redesign: prices and the list are written differently
            body = (FIX / "tokopedia.html").read_text(encoding="utf-8").replace("Rp", "IDR ") if path.startswith("/search") else \
                (FIX / "google_maps.html").read_text(encoding="utf-8").replace('role="feed"', 'role="list"')
        elif path.startswith("/search"):
            body = (FIX / "tokopedia.html").read_text(encoding="utf-8")
        elif path.startswith("/maps/search"):
            body = (FIX / "google_maps.html").read_text(encoding="utf-8")
        else:
            body = "Log in"
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        with contextlib.suppress(OSError):
            self.wfile.write(data)


@pytest.fixture(scope="module")
def answers():
    """Every search once, in one browser and one event loop."""
    from mcp_stealth_chrome.tools import site_search as tool
    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    base, kept, wait = f"http://127.0.0.1:{site.server_port}", dict(recipes.RECIPES), tool.EMPTY_WAIT
    for name, path in (("tokopedia", "/search?q={q}"), ("google_maps", "/maps/search/{q}?hl=en")):
        recipes.RECIPES[name] = dataclasses.replace(kept[name], url=base + path, hosts=("127.0.0.1",))
    tool.EMPTY_WAIT = 2.0

    async def run():
        out = {}
        started = await server.browser_launch(headless=True, persistent=False)
        assert not started.startswith("Error"), started
        try:
            for name in ("tokopedia", "google_maps"):
                for query in ("ssd", "nothing", "changed", "gone"):
                    out[name, query] = await tool.site_search(name, query, 7)
        finally:
            await server.browser_close()
        return out
    try:
        yield asyncio.run(run()), base
    finally:
        tool.EMPTY_WAIT = wait
        recipes.RECIPES.update(kept)
        site.shutdown()


def test_products_are_read_and_more_are_loaded_by_scrolling(answers):
    out, base = answers
    got = json.loads(out["tokopedia", "ssd"])
    assert got["count"] == 7 and got["naming_the_query"] == 7
    assert got["rows"][0] == {"name": "SSD Merek 1 NVMe 1TB", "price": 1250000, "was": 9000000, "rating": 4.1,
                              "sold": "10+", "shop": "Toko 1", "city": "Kota 1", "url": f"{base}/shop-1/ssd-1"}
    unrated, advert = got["rows"][3], got["rows"][4]
    assert (unrated["rating"], unrated["sold"], unrated["was"]) == (None, None, None)
    assert (unrated["shop"], unrated["city"]) == ("Toko 4", "Kota 4")
    assert advert["ad"] is True and advert["url"] == f"{base}/shop-5/ssd-5"
    assert len({r["url"] for r in got["rows"]}) == 7


def test_places_are_read_with_their_coordinates(answers):
    out, _ = answers
    got = json.loads(out["google_maps", "ssd"])
    assert got["rows"][0] == {"name": "Kopi Satu", "rating": 4.6, "reviews": 4625, "category": "Coffee shop",
                              "address": "Jl. Braga No.81", "lat": -6.9174648, "lng": 107.6091855,
                              "url": "https://www.google.com/maps/place/?q=place_id:ChIJabc_-1"}
    advert, second = got["rows"][1:3]
    assert advert["ad"] is True and (advert["rating"], advert["category"]) == (4.9, "Cafe")
    assert "ad" not in second
    assert (second["rating"], second["category"], second["address"]) == (None, "Cafe", "Jl. Dua No.2")


@pytest.mark.parametrize("site", ["tokopedia", "google_maps"])
def test_none_changed_and_moved_are_told_apart(answers, site):
    out, _ = answers
    assert json.loads(out[site, "nothing"])["note"] == "the site says it found nothing"
    assert out[site, "changed"].startswith("Error: recipe_failed: the page loaded")
    assert "moved the tab to another page" in out[site, "gone"] and "/login" in out[site, "gone"]
