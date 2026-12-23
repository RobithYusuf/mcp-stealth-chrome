Click, then wait for the side-effect to land, telling a successful action from a silent failure (e.g.
an invalid form, where click() returns success but submit never happened).

Args:
    ref / selector / text: element to click (passed to the click tools; text uses click_text fuzzy match)
    expect: what to wait for after the click. One of:
        "navigation"    URL changes
        "url"           URL matches expect_url_pattern (regex)
        "text"          page contains expect_text
        "selector"      expect_selector becomes visible
        "request"       outgoing request matches expect_request_pattern
        "network_idle"  no in-flight requests for 500ms
        "dom_change"   a DOM mutation after the click
        "frame"         a child frame that was not there before the click gets a document (a 3-D Secure
                        challenge or payment frame opened after a Pay click; its src may be empty, as
                        the document often arrives by form POST). Reports its URL and how long after
                        the click, out-of-process frames included. No new frame in `timeout` is an error
        "auto"          watch request, navigation and DOM change at once and return on the first;
                        no signal is not success. A request alone counts only on a page at least
                        2 s old whose own requests over the last 5 s did not go to that URL;
                        otherwise the result is "not verified" and names the requests
    expect_*: target for the matching expect mode
    timeout: max wait for the effect (auto: one budget for every signal)

Text that was already changing by itself before the click (a clock, a countdown, a live price) is no effect: it is
skipped and named under not_counted_changing_by_itself. On a page watched for less than 3.5 s that cannot be known yet;
when only text of an element that was already there changed, the evidence then says "unsure".

Auto does not watch frames: a 3-D Secure challenge comes seconds after the request auto returns
on, so after a Pay click use expect="frame".

Returns JSON {clicked, observed: {what, evidence}, elapsed_ms}.
