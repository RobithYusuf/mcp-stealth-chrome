Answer a permission a page asks for (camera, microphone, geolocation, notifications...) without the prompt.

name: camera, microphone, geolocation, notifications, midi, clipboard-read, clipboard-write,
persistent-storage, idle-detection, local-fonts, window-management, screen-wake-lock,
display-capture, accelerometer, gyroscope or magnetometer. state: denied, granted or prompt.
origin: scheme://host[:port], default the active tab's; "*" is every origin.

Use denied to refuse a prompt. Grant only when the person asked: camera and microphone then
give the page the real devices, unless Chrome runs with --use-fake-device-for-media-stream
(extra_args). On an attached browser or the person's own, "*" and granted are refused.
The result says what the page reads after (navigator.permissions.query), or that it was not
checked. Measured headless on Chrome 159: the setting is session only (gone after a relaunch
of the same profile); a request made earlier was already rejected, as headless dismisses a
prompt at once and Chrome keeps that as denied in the profile, so prompt lifts it for the
session; a camera request already waiting in a visible browser did not go through when the grant came after it,
and worked after a reload (seen once).

A camera test (measured, Chrome 159): launch with extra_args --use-fake-device-for-media-stream
(a test camera and microphone instead of the real ones) and --use-file-for-fake-video-capture=
<absolute path>.y4m (the camera plays that video), then grant one origin here; another origin
stays denied. Never --use-fake-ui-for-media-stream: it grants EVERY page with no prompt. Chrome
reads the y4m again on each getUserMedia call: replace the file with an atomic rename (write a
new file next to it, then os.replace) and let the page ask again; a stream already open can show
a torn frame. The track's label is the file's path.
