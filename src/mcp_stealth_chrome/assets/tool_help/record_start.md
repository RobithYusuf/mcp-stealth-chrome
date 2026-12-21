Start recording the active tab as an MP4, for a tutorial or a bug report.

Call it before the first step and call record_stop at the end. It records the tab that is
active now, even if you switch tabs later; one recording per browser instance, and starting a
second one is an error that names the first. The file goes to the recordings folder in the
data folder (mode 0600; filename picks the name, it must be a plain name ending .mp4).

method: "screencast" (default) or "tab_capture".
    "screencast": Chrome sends the server a picture each time the page changes, and the server writes
    the MP4, drawing the click rings and captions (annotate) and cutting idle time (max_idle). Up to 60
    frames a second at 1920 wide and below (a 60 fps video: 59.7 arrived); at 3840 wide Chrome sends
    only about 25 a second, so a higher fps repeats frames there.
    "tab_capture": Chrome encodes the tab itself (H.264, and AAC with audio=True, in one MP4). 59 frames
    a second at 3840x2160 and at 1920x1080 (measured on a 60 fps page; a playing 4K60 video gave 52), the sound from the same
    recorder (0.09 to 0.13 s behind the picture, steady), and video with DRM is captured too. It needs a browser launched with
    browser_launch(record_audio=True) (or spawn_browser), keeps real time, and draws no ring or caption
    (annotate=True is refused). Each navigation ends the page's recorder and the next page gets a new one:
    with ffmpeg installed the parts are joined in one MP4 and about half a second to a second around each
    navigation is missing; without ffmpeg each page is its own MP4. Starting it gives the page a user
    activation, as a click would. The file has as many frames as the page painted, up to fps
    (fps_in_file in the result): a still page gives few.
fps: frames a second, 1 to 60. Default 10 for "screencast" (a constant rate: a picture the page did not
    change is repeated), 60 for "tab_capture".
max_width: widest frame, 320 to 3840; a frame is never wider than the page's pixels. Default 1280 for
    "screencast", 3840 for "tab_capture" (the page's own size, never scaled up). For a 1920x1080 page
    launch with window_width=1920, window_height=1167: the window keeps 87 px for its own bar, headless
    too (1080 gave a 992 px page); 3840x2247 gives a 3840x2160 page. A page of odd height is recorded
    one row shorter, and with tab_capture also a pixel or two narrower (Chrome keeps its shape). For sharper text launch headless with
    extra_args=["--force-device-scale-factor=2"] (a headed window on a Retina screen already draws at 2x)
    and set max_width to the page's width times 2, or 1920 for a smaller file. max_seconds: the recording
    stops and saves itself at this length (default 300, at most 1800).
max_idle: seconds of a still picture the video keeps (default 2.0, and 0 with audio; 0 keeps real
    time, else 0.5 to 60). An agent thinks for seconds between steps; any stretch with no click ring, no new caption and
    no real change of the picture longer than this is shortened to it. A blinking text caret is not
    a change. The result says how much was cut (idle_cut_s, idle_cuts) and the session's real length
    (session_s) against the video's (duration_s).
annotate: "screencast" only (default on there, off for "tab_capture"). Draws on the frames in the
    server, never in the page: an orange ring where the agent
    presses and a caption for each action, in a strip added below the page so it never covers it ("Click "Sign in"", "Type into Email: john@...",
    "Open example.com/signup"). A password field, or a field with a secret name or a card or code
    field, shows no value, and so does a field the server could not read. The video still shows
    whatever the page itself shows, so a secret the page displays is in the file. Captions use
    plain ASCII letters.
captions: where the captions go when annotate is on. "below" (default): a strip added below the
    page, so the file is taller than the page and nothing is covered. "over": a bar over the page's
    bottom rows, only while a caption shows; the file is the page's size, and the bar can hide what
    is at the bottom of the page then. "off": no captions and no strip; the click rings stay.
audio: also record the tab's sound (default false). With "tab_capture" the sound is in the same
    recorder as the picture and in the MP4 without ffmpeg. With "screencast" it needs a browser launched with
    browser_launch(record_audio=True) (or spawn_browser(record_audio=True)) and not muted, and keeps real
    time (max_idle 0). It uses Chrome's own tab capture, started in an isolated world the page's scripts
    cannot see; video with DRM is captured too. While it records, the sound does not play on the
    speakers. Each navigation ends the page's recorder and a new one starts on the next page, so about a
    second around a navigation has no sound. Starting it gives the page a user activation, as a click
    would. With ffmpeg installed, record_stop puts the sound into the MP4; without it the sound is kept as
    .webm file(s) beside the MP4 and the result says how to install ffmpeg. The result says whether the
    capture started (audio.armed) and why not.

The result says whether a first frame arrived. The file is written when record_stop runs, or
when the browser is closed, or at max_seconds.
