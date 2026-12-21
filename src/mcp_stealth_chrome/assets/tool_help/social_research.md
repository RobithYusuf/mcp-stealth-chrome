Social-media market/competitor research: WHO sells or makes X, and HOW loud the buzz is.

Sweeps social platforms and the web for a topic with OSINT: Google/Bing `site:<platform>` dorks (no login,
clean, NON-personalized), plus native in-platform search when a browser session exists, which adds recall,
engagement (likes/views) and recent posts but is personalized to your account. Use both.

For login-walled platforms (Threads / Facebook / X / Instagram) import session cookies first, then call
this with use_browser=True. Reddit works without login.
    browser_launch()
    cookie_import(file_path="cookies.json")   # export via Cookie-Editor while logged in

Args:
    platforms: comma list of reddit,threads,facebook,x,instagram,tiktok,linkedin.
    cookie_files: e.g. "threads.json,x.json,fb.txt", re-imported at the start of EVERY call, so a browser
        crash or restart (which drops the session) needs no manual re-import.
    scroll: times to scroll each native feed to load more posts (default 3); e.g. 6-8 for deeper coverage,
        0 for a fast above-the-fold read.
    read_posts: 0-5 (default 0). When >0, opens the top-N dork posts per platform and reads each post's full
        content and visible comments/replies, one extra navigation per post. 0 = listings only.

Returns {topic, platforms:[{name, dork_results:[{title,url,snippet}], native_excerpt,
posts:[{title,url,content}], needs_cookies}], cookies_hint, method}: dork_results are titles and links,
native_excerpt the feed text with engagement (likes/votes/comments), posts the top posts' body and
comments when read_posts>0.
