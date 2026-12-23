"""site_search: what a recipe's rows are worth, and the replies that must never read as "no results".

Fixed samples only, no live site. tests/test_site_search_e2e.py runs the page scripts in Chrome."""
import asyncio
import json

import pytest

from mcp_stealth_chrome import page_masks, site_search as recipes
from mcp_stealth_chrome.tools import research, site_search as tool

TOKO, MAPS, TUBE = (recipes.RECIPES[k] for k in ("tokopedia", "google_maps", "youtube"))


def _video(i, title="Resep rendang", **over):
    return {"videoRenderer": {"videoId": f"id{i}", "title": {"runs": [{"text": title}, {"text": f" {i}"}]},
                              "ownerText": {"runs": [{"text": "Dapur"}]},
                              "viewCountText": {"simpleText": "13,388,835 views"}, "lengthText": {"simpleText": "7:50"},
                              "publishedTimeText": {"simpleText": "5y ago"}, **over}}


PAD = "<p>filler</p>" * 60        # a 200 with next to nothing in it counts as a check


def _page(*items):
    return "<html><script>var ytInitialData = " + json.dumps({"contents": {"list": list(items)}}) + ";</script>" + PAD + "</html>"


def _run(monkeypatch, html, status=200, **kw):
    async def fetch(url, **_k):
        return status, html, {}
    monkeypatch.setattr(research, "_fetch_http", fetch)
    return asyncio.run(tool.site_search("youtube", kw.pop("query", "resep rendang"), **kw))


def test_a_video_becomes_a_row_of_named_fields(monkeypatch):
    out = json.loads(_run(monkeypatch, _page(_video(1), _video(2))))
    assert out["count"] == 2 and out["naming_the_query"] == 2 and "note" not in out
    assert out["rows"][0] == {"title": "Resep rendang 1", "channel": "Dapur", "views": 13388835, "length": "7:50",
                              "published": "5y ago", "url": "https://www.youtube.com/watch?v=id1"}


def test_the_second_form_of_the_page_is_read_too(monkeypatch):
    """2 of 80 live searches held the data in a JSON element, and read as a changed page."""
    data = json.dumps({"contents": [_video(1), _video(2)]})
    page = (f'<html><script id="yt-initial-data" type="application/json" nonce="n">{data}</script><script>'
            "if (ytDataEl) {try {window['ytInitialData'] = JSON.parse(ytDataEl.textContent);} catch (e) {}}"
            f"f(a.ytInitialData);</script>{PAD}</html>")
    assert json.loads(_run(monkeypatch, page))["count"] == 2


def test_a_live_video_and_one_without_views_do_not_get_an_invented_count():
    live = _video(1, viewCountText={"runs": [{"text": "1,204"}, {"text": " watching"}]})
    rows = recipes.youtube_rows(_page(live, _video(2, viewCountText={"simpleText": "No views"}),
                                      _video(3, viewCountText=None)))["rows"]
    assert rows[0]["views"] is None and rows[0]["live"] is True
    assert rows[1]["views"] == 0 and rows[2]["views"] is None


@pytest.mark.parametrize("html", [
    "<html>nothing here" + PAD + "</html>",
    _page(),
    _page({"newVideoShape": {"id": "x"}}),
    _page(_video(1, title="a", ownerText=None), _video(2, ownerText=None), _video(3)),
])
def test_a_changed_page_is_an_error_and_never_no_results(monkeypatch, html):
    out = _run(monkeypatch, html)
    assert out.startswith("Error: recipe_failed:") and 'not "no results"' in out and "youtube.com/results" in out


def test_no_results_only_when_the_site_says_so(monkeypatch):
    out = json.loads(_run(monkeypatch, _page({"messageRenderer": {"text": {"simpleText": "No results found"}}})))
    assert out["count"] == 0 and out["rows"] == [] and out["note"] == "the site says it found nothing"


def test_a_refused_or_unreachable_site_is_an_error(monkeypatch):
    assert "HTTP 429" in _run(monkeypatch, "slow down", status=429)
    assert "could not be reached" in _run(monkeypatch, "", status=None)


def test_unrelated_items_are_named_as_such(monkeypatch):
    out = json.loads(_run(monkeypatch, _page(_video(1, "Funny clips")), query="zxqv 9182"))
    assert out["naming_the_query"] == 0 and "check these" in out["note"]


def test_the_limit_is_kept_and_incomplete_rows_are_counted(monkeypatch):
    page = _page(*[_video(i) for i in range(5)], _video(9, ownerText=None))
    out = json.loads(_run(monkeypatch, page, limit=3))
    assert out["count"] == 3 and len(out["rows"]) == 3 and out["left_out"].startswith("1 result")
    assert json.loads(_run(monkeypatch, page, limit=0))["count"] == 1


def test_places_found_by_their_kind_are_not_judged_by_their_name():
    out = recipes.verdict(MAPS, "kopi bandung", [{"name": "Sejiwa", "url": "u"}], False, 20)
    assert out == {"count": 1, "rows": [{"name": "Sejiwa", "url": "u"}]}


@pytest.mark.parametrize("recipe,url,ok", [
    (TOKO, "https://www.tokopedia.com/search?q=x", True),
    (TOKO, "https://www.tokopedia.com/login?ld=x", False),
    (TOKO, "https://tokopedia.com.evil.example/search?q=x", False),
    (MAPS, "https://www.google.com/maps/place/X/data=1", True),
    (MAPS, "https://consent.google.com/m?continue=https://www.google.com/maps/search/x", False),
    (MAPS, "", False),
])
def test_a_tab_that_ended_elsewhere_is_noticed(recipe, url, ok):
    assert recipes.on_site(recipe, url) is ok


def test_the_query_cannot_add_parameters():
    assert recipes.RECIPES["tokopedia"].address("a&b=c/d #1") == "https://www.tokopedia.com/search?q=a%26b%3Dc%2Fd%20%231"


class _Tab:
    """Gives the readings in turn, the last one again and again."""
    def __init__(self, *readings, url="https://www.tokopedia.com/search?q=x"):
        self.readings, self.url, self.scrolls = list(readings), url, 0

    async def evaluate(self, script, **_k):
        if script.startswith("JSON.stringify([location.href"):
            return json.dumps([self.url, "Title"])
        if script == TOKO.more:
            self.scrolls += 1
            return None
        now = self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]
        return json.dumps(now) if isinstance(now, dict) else now


def _rows(n):
    return {"rows": [{"name": f"ssd {i}", "price": 1, "url": f"u{i}"} for i in range(n)], "none": False, "end": False}


@pytest.fixture
def browser(monkeypatch):
    monkeypatch.setattr(tool, "LOOK_EVERY", 0.001)
    monkeypatch.setattr(tool, "EMPTY_WAIT", 0.05)
    monkeypatch.setattr(tool.BrowserState, "is_up", staticmethod(lambda: True))

    def use(tab, moved="ok"):
        async def navigate(url):
            return moved
        monkeypatch.setattr(tool._srv, "navigate", navigate)
        monkeypatch.setattr(tool.BrowserState, "active_tab", staticmethod(lambda: tab))
        return asyncio.run(tool.site_search("tokopedia", "ssd", 20))
    return use


def test_it_scrolls_until_the_limit_and_survives_a_reading_that_failed(browser):
    tab = _Tab(None, _rows(0), _rows(8), object(), _rows(16), _rows(24))
    out = json.loads(browser(tab))
    assert out["count"] == 20 and tab.scrolls == 5


def test_it_stops_when_nothing_new_loads(browser):
    tab = _Tab(_rows(8))
    assert json.loads(browser(tab))["count"] == 8 and tab.scrolls == tool.STILL_ROUNDS


def test_a_page_with_no_card_is_a_failed_recipe(browser):
    out = browser(_Tab(_rows(0)))
    assert out.startswith("Error: recipe_failed:") and "(Title)" in out


def test_a_login_page_is_named(browser):
    out = browser(_Tab(_rows(0), url="https://www.tokopedia.com/login"))
    assert "moved the tab to another page" in out and "tokopedia.com/login" in out


def test_a_failed_navigation_is_passed_on(browser):
    assert browser(_Tab(_rows(3)), moved="Error: net::ERR") == "Error: net::ERR"


def test_a_browser_recipe_starts_no_browser(monkeypatch):
    monkeypatch.setattr(tool.BrowserState, "is_up", staticmethod(lambda: False))
    out = asyncio.run(tool.site_search("google_maps", "kopi"))
    assert out == "Error: google_maps needs a running browser: browser_launch, then call this again"
    assert asyncio.run(tool.site_search("youtube", "  ")).startswith("Error: empty query")


def test_a_masked_site_is_refused_before_anything_is_fetched(monkeypatch):
    monkeypatch.setattr(page_masks, "fetch_blocked", lambda url: "youtube.com" in url)

    async def never(*_a, **_k):
        raise AssertionError("fetched")
    monkeypatch.setattr(research, "_fetch_http", never)
    assert "page masks" in asyncio.run(tool.site_search("youtube", "x"))
