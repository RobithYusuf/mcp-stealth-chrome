Extract visible text from a screenshot or element with a vision model.

One read of one screenshot is the default (scope, selector). For text that wobbles, turns or
flickers, which one frame misreads, pass frames=N (2 to 9): N frames of the region are taken
interval_ms apart (0 to 2000, so the longest look is 18 s; region is {x, y, width, height}
in viewport CSS pixels, default the whole viewport) and each is read by the vision model in
its own call, so N provider calls are made and billed. The reads are combined by a vote on
each character position, case sensitive; a read of another length is outvoted, not mixed in
(see ocr_vote). The result gives the text, confidence (unanimous, majority, weak), agreement
(share of reads equal to the text), every frame's read, the frames that disagreed and the
positions that split. A read that failed is listed with its error, and the text is then from
the others. When the frames are the same picture only one is read and the result says so;
a region of one flat colour is not sent to the provider at all. frames and region cannot be
combined with selector or scope="page". read_timeout_s (2 to 60, default 25) is how long one
frame's read may take in all; the frames are captured first on their schedule, then read three
at a time, so the reads take at most ceil(frames / 3) x read_timeout_s. A read that timed out is
listed with its error and is not a vote, and the result starts with "provider timed out on N of
M reads" (provider_timeouts). It applies when frames or region is given; a plain one-screenshot read keeps its 60 s. A slow model on turning 3D letters is better served by a
screenshot_burst sheet read by eye.

Environment keys are used only with their paired environment address or provider default; a different base_url requires api_key.
