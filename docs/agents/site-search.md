# site_search recipes

Part of the agent guide: [AGENTS.md](../../AGENTS.md) says when to read this. Its rules bind like the rest of the guide. Add what you learn about this topic here, not to AGENTS.md.

`site_search.py` holds the recipes and `verdict`; `tools/site_search.py` is the one tool. A new site is a `Recipe`, never a
new tool: 190 tools are listed already.

## Rules that must hold

- A page that cannot be read is an error (`recipe_failed:`), never `count: 0`. `none` is true only when the site's own
  words say so. Every recipe needs a test for a changed layout, for no results, and for being moved to another page.
- Read a card by what it holds (`Rp` and digits, a `/maps/place/` link, `terjual`), not by class names: Tokopedia's are
  hashed and change with a release.
- `need` lists the fields every result has. When half of the rows lack one, the whole answer is refused; fewer are
  dropped and counted in `left_out`. A field that is often missing is not in `need` and is null.
- Tokopedia and YouTube fill a search without matches with unrelated items and do not say so. `naming_the_query` counts
  the rows with a word of the query; `by_words=False` is for a site whose results do not name what was searched.
- `on_site` compares the host and the first part of the path: `consent.google.com` is Google and is not Maps.
- The tool starts no browser and handles no login or check: it names where the tab ended.
- Recipes for sites that need a login, or that ask for a human check at once (Shopee and Reddit did on 23 Dec 2026), do
  not belong here.

## Facts, 23 Dec 2026

- YouTube serves its data in two forms: `var ytInitialData = {...}`, and a `<script id="yt-initial-data"
  type="application/json">` element read by a later script. The second came in 2 of 80 searches and read as a changed page;
  a first fix from a guess (an empty object earlier in the page) left it as it was, and only a caught page showed why.
- YouTube translates titles, and `hl` does not stop it (en, id, is, zu and sw gave the same share). oEmbed has the
  original, at one request per video, so it is documented and not done.
- Tokopedia's HTML has no products over HTTP. The shop and city are the last two texts of a card, side by side.
- A Google Maps url without `!19s<place id>` is long and holds session data; `/maps/place/?q=place_id:<id>` opens the
  same place.

## Testing

`tests/test_site_search.py` (fast, a fake tab and made-up pages) and `tests/test_site_search_e2e.py` (the page scripts in real
Chrome on `tests/fixtures/site_search/`, loopback only). No suite asks a live site: try a changed recipe live by hand, with several
queries, and compare some rows with the pages they link to.
