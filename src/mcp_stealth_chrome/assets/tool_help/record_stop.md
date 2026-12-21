Stop the recording, write the MP4 and say what it holds.

Returns JSON: method, path, bytes, codec (h264 as avc1 where this machine can write it, else mp4v),
fps, duration_s (the video), session_s (real time), idle_cut_s, idle_cuts, frames_received, frames_written (repeats included), frames_dropped, the longest
gap with no real change of the picture, annotations drawn, the start and end URL of the recorded tab, and notes
(the tab closed, frames stopped, the limit was hit). With audio: audio.merged (the sound is in the MP4),
audio.files (kept beside it, each with starts_at_s, when ffmpeg is missing or the merge failed),
audio.max_volume_db, and a note when the sound is silent. With method="tab_capture": fps_in_file (the
frames the page painted, up to fps), parts and part_log (one per page), joined_by_ffmpeg, files when
the parts are separate MP4s, parts_lost and a warning when a part could not be kept; no frame or annotation
counts. A file that does not read back as video is an error naming it. The file is read back before the result
says it is readable. With no frame at all it is an error and no file is left. After a recording
that stopped by itself (max_seconds, or the browser closed) it returns that result once.
