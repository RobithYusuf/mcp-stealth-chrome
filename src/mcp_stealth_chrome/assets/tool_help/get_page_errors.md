Uncaught JS exceptions captured since console_start(), WITH the capture status.

Returns {attached, total, errors}. `attached` false + empty means NOT MONITORED, not
"no errors": exceptions are only seen on a tab console_start() has armed. After
console_stop it says "not monitored since <time>" and keeps what was captured before.
In console_start's quiet mode an error carries its message, file and line, not a stack.

"refused_requests" (present only when there is one) names the page's own refused requests, as describe_page does;
it does not need console_start().

allow_on_masked_page: a page the person masked (see page_mask) is open, or was in this session. What this
    tool returns (captured or stored data) cannot be traced to the masked parts, so it is refused. True
    runs it anyway, and the answer may hold masked content.
