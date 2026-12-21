Enter a Reddit community and return a clean, STRUCTURED digest of its top
posts — a reproducible, account-independent research surface (uses search/sort,
NOT the personalized 'For you' feed, so the same call yields the same posts for
any account). Needs a running browser (scrolls + clears JS challenges).

Args:
  subreddit : community name ("ChatGPTCoding", "r/LocalLLaMA") or a full URL
  query     : optional — search WITHIN the subreddit instead of browsing it
  sort      : top/hot/new (browse) or relevance/top/new/comments (search)
  window    : time window for top/search (hour..all)
  scrolls   : how many times to scroll to lazy-load more posts
  max_posts : cap on returned posts

Returns {surface, mode, sort, window, count, posts:[{title,url,votes,comments,age}], note}.
The `surface` label states exactly what was read so results are auditable.
