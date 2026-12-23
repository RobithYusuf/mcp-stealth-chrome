Execute a flat list of actions in order and report each one.

Each action: {type: click|fill|type|wait|press|navigate, ...params}, or the name
of any workflow_run tool with its arguments alongside, such as
{"type": "select_option", "selector": "#c", "value": "x"}, or
{"type": "sleep", "seconds": 2} ({"min": 6, "max": 11} pauses a random time in that range, at most 300 s).
The six short names (click, fill, type, press, wait, navigate) pass every other key on
to their tool, and a key the tool does not take fails that action by name.
Add "stop_on_error": true to an action to stop there if it fails.
Each result line ends with how long its action took, in ms. A result longer than 400 characters is cut, and the line
says how many more there were; workflow_run with save_as keeps the whole value.
A screenshot action with output_mode "inline_image" sends its picture back with this reply as an image
(the first 4, about 2 MB of base64 in all); the others stay files, and a last line names their paths.
A site's verification page (antibot_tripwire, default pause) stops the batch before its next action:
an error starting "antibot_paused:" with what fired and resume_with.
Example: [{"type":"click","ref":"e3"},{"type":"fill","ref":"e4","value":"x"}]

min_gap_ms: at least this many ms (0 to 5000) between the end of one action and the start of the next.
A page that ignores input while a tile flips drops clicks sent a few ms apart; Chrome does not.

For branching, loops or using one step's result in another, use workflow_run.
