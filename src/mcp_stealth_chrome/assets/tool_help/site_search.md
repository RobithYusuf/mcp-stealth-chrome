Search one site with its own search page and get the results as rows of named fields, in one call. Each site has a
recipe: where its search is, how a result is read, and what the page says when it has none.

site:
  tokopedia    name, price (rupiah, a number), was (the price before a discount), rating, sold ("30+", "3rb+", as the
               site rounds it), shop, city, url, ad (true on an advert whose link goes through the ad server).
               Needs a running browser. The price is the one on the search page: on three products compared
               (23 Dec 2026) the product page showed Rp25.000 less, so open the product before quoting a price.
  google_maps  name, rating, reviews, category, address (the short line of the result card), lat, lng, url (a lasting
               link by place id), ad (true on a sponsored place). Needs a running browser. A search that fits one place opens that place:
               the row then holds its name, position and url only.
  youtube      title, channel, views, length, published, url, live (true on a stream; views is then null). Videos
               only, over HTTP, no browser. The title is the one YouTube shows, which may be its translation:
               6 of 20 titles for "resep rendang" and 11 of 20 for "receta de paella" were not the original.
               youtube_read(video, want="info") is the next step for one video.

query: what a person would type in the site's search field.
  On google_maps, write the city so that it cannot be read as something else: "bakso malang" is also a kind of bakso, and
  gave 20 places around the connection's own location (Semarang), "bakso di Kota Malang" 20 in Malang. lat and lng show it.
limit: rows wanted, 1 to 60. The browser recipes scroll until there are that many or nothing new loads (25 s at most).
YouTube gives one page, about 20.

The browser recipes move the active tab to the search page and leave it there, so you can go on from it (open a
result, set a filter, extract_structured). They start no browser: without one the error says so.

Returns {site, query, url, count, rows}, plus:
  naming_the_query  how many rows have a word of the query in their name or title (not on google_maps, where places are
                    found by their kind). Tokopedia and YouTube show unrelated items when nothing fits, without
                    saying so: 0 comes with a note, and then the rows are probably not what was asked for.
  left_out          rows dropped because a field every result has was missing.
  note              "the site says it found nothing" with count 0: only when the page itself says that.
A field the site did not show is null, never a guess.

"recipe_failed: ..." is an error, not an empty answer: the page loaded and no result could be read, half of the
results lack a field that all should have, or the site moved the tab to a login or a check. Look at the page (it is
still open after a browser recipe), read it with extract_structured, or use web_search. Do not report "no results".

A site with page masks is refused (see page_mask). For several queries, use foreach in workflow_run with a random
sleep step between the searches.
