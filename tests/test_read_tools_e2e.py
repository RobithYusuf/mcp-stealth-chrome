"""What the reading tools leave out, they say; what they return belongs where they put it (real Chrome).

Each case was a wrong answer that looked right: a capped count given as the total, a list cut at its limit
without a word, table cells one column off. Local pages, headless, a throwaway profile. Needs MCP_E2E=1.
"""
import json
import os
import urllib.parse

import pytest

from _protocol import SAFE_ARGS, Client

pytestmark = pytest.mark.skipif(not os.environ.get("MCP_E2E"), reason="needs a real Chrome")


@pytest.fixture(scope="module")
def mcp():
    client = Client()
    reply = client.call("browser_launch", _timeout=90, url="about:blank", headless=True, persistent=False,
                        extra_args=SAFE_ARGS)
    assert not reply.failed, reply.text
    yield client
    client.call("close_all_instances", _timeout=40)
    client.close()


def read(mcp, html, tool, **args):
    page = "data:text/html;charset=utf-8," + urllib.parse.quote("<!doctype html><body>" + html)
    reply = mcp.call("navigate", url=page)
    assert not reply.failed, reply.text
    reply = mcp.call(tool, **args)
    assert not reply.failed, reply.text
    return json.loads(reply.text)


def test_search_page_counts_every_match(mcp):
    found = read(mcp, "<p>needle</p>" * 30, "search_page", text="needle", max_matches=4)
    assert (found["total"], found["shown"], len(found["matches"])) == (30, 4, 4)
    whole = read(mcp, "<p>needle</p>" * 3, "search_page", text="needle")
    assert whole["total"] == 3 and "shown" not in whole


def test_get_links_says_when_it_left_some_out(mcp):
    links = "".join(f"<a href='https://x.test/{i}'>l{i}</a> " for i in range(12))
    cut = read(mcp, links, "get_links", limit=5)
    assert (cut["total"], cut["shown"], len(cut["links"])) == (12, 5, 5)
    assert len(read(mcp, links, "get_links")) == 12


ROWS = [
    ("spans", "<tr><th>A<th>B<th>C</tr><tr><td rowspan=2>r1<td colspan=2>wide</tr><tr><td>b2<td>c2</tr>",
     [{"A": "r1", "B": "wide", "C": "wide"}, {"A": "r1", "B": "b2", "C": "c2"}]),
    ("a span in the last column", "<tr><th>A<th>B</tr><tr><td>a1<td rowspan=3>b</tr><tr><td>a2</tr><tr><td>a3</tr>",
     [{"A": "a1", "B": "b"}, {"A": "a2", "B": "b"}, {"A": "a3", "B": "b"}]),
    ("two spans of different length", "<tr><th>A<th>B<th>C</tr><tr><td rowspan=3>a<td rowspan=2>b<td>1</tr>"
     "<tr><td>2</tr><tr><td>b3<td>3</tr>",
     [{"A": "a", "B": "b", "C": "1"}, {"A": "a", "B": "b", "C": "2"}, {"A": "a", "B": "b3", "C": "3"}]),
    ("a repeated header", "<tr><th>Item<th colspan=2>Price</tr><tr><td>x<td>1<td>2</tr>",
     [{"Item": "x", "Price": "1", "Price (2)": "2"}]),
    ("a plain table", "<tr><th>A<th>B</tr><tr><td>1<td>2</tr>", [{"A": "1", "B": "2"}]),
]


@pytest.mark.parametrize("rows,expected", [r[1:] for r in ROWS], ids=[r[0] for r in ROWS])
def test_extract_table_keeps_cells_under_their_header(mcp, rows, expected):
    assert read(mcp, f"<table>{rows}</table>", "extract_table")["rows"] == expected


def test_extract_table_leaves_out_nested_and_hidden_rows(mcp):
    table = read(mcp, "<table><tr><th>A<th>B</tr><tr><td>1<td><table><tr><td>in1<td>in2</tr></table></td></tr>"
                      "<tr style='display:none'><td>secret<td>row</tr></table>", "extract_table")
    [row] = table["rows"]
    assert row["A"] == "1" and "in1" in row["B"]
    assert table["hidden_rows"] == 1


def test_cookie_set_refuses_an_address_as_the_domain(mcp):
    for domain in ("http://127.0.0.1", "127.0.0.1:8080", "x.test/path"):
        reply = mcp.call("cookie_set", name="d", value="1", domain=domain)
        assert reply.failed and "bare host" in reply.text, reply.text
    assert not mcp.call("cookie_set", name="d", value="1", domain="127.0.0.1").failed
