Run many tool steps in one call, with branching, loops and earlier results.

A tool step: {"tool": "fill", "args": {...}, "save_as": "x", "label": "...", "continue_on_error": false}
A step key the engine does not read (on_error, max_rounds, timeout_ms) is refused before anything runs, and
the refusal names the keys that kind of step takes. continue_on_error: true makes every failure of that step
a counted, ignored one (ok false, ignored true, the message kept in the entry and in ${last}): a tool that
fails or is unknown, a ${...} that cannot be read, a bad condition. On a foreach, repeat_until or if it does
the same for the steps inside it, and the run goes on after the block.
So is a value past a tool's fixed limit (screenshot_burst count=130 for a sheet of 100), in a step inside a loop too.

save_as stores a step's result, parsed as JSON when it is JSON. Any string in args may then reference it
as ${x}, ${x.field} or ${x[0].name}; a string that is exactly one reference keeps its type. An index may be
another variable, one level deep: ${rows[${i}].name} (the index must hold a whole number; any other nesting
is refused with a message). ${last.ok},
${last.value} and ${last.text} describe the previous step. A reference to something undefined fails the
step and lists what is defined.
To collect across a loop, use `save_as: "name[]"`: each result is appended to a list created on
first use, parsed as JSON like plain save_as. An existing non-list `name` is a step error.
Collected lists support `${name}` and `${name[0].field}` references. Vars above 200,000
characters are reported as large; a successful collection above 1,000,000 characters is written
whole to a private export file and replaced in vars by its file, item count and character count.

Loop: {"foreach": "${rows}", "as": "row", "steps": [...]} sets ${row} and ${row_index} for each item.

Repeat until: {"repeat_until": <condition>, "steps": [...], "max_iterations": 100, "max_seconds": 60,
"save_as": "loop"}. Runs the steps, then tests the condition (the same dicts `if` takes, on variables the
steps saved), and stops when it holds, so it runs at least once; "check_first": true tests before the first
round. The condition reads variables, never code: save a value in the loop (an evaluate step with save_as "n")
and test it, as in {"repeat_until": {"value": "${n}", "gte": 3}, "steps": [...]}; {"js": ...} is not a
condition. ${iteration} is the round from 0. Bounds, always on: max_iterations (default 100, at most 1000)
and max_seconds, the time bound in seconds (default 60, at most 600: a loop of about 2.5 minutes sets
"max_seconds": 200), tested between rounds, so a round that began is not cut off; a value outside them is
refused. A press_key step inside a repeat_until sends the key without the page check unless the step names
verify itself, and its result ends "not verified: inside repeat_until (verify=True checks it)": the check
cost 100 ms a press on a page that reacts and 1 s on one that does not, too slow to follow a page in real
time. wait_and_click does the same (its check adds about 90 ms a click). Outside a repeat_until both check as they always did. The entry says rounds, how it stopped (condition met, max_iterations, time limit,
error, paused) and ms.
The entry also says how long each inner step took (step_ms: median and longest over the rounds), the time between
one step's end and the next one's start in the server (between_steps_ms), and `slowed` when a step's last rounds took
at least twice as long as its first, and 20 ms more. A loop that slowed is shown in output="failures" too.
A bound reached before the condition held is a FAILED step ("the condition was never
met"; continue_on_error keeps going), unless the loop says "bound_ok": true, for "do this for 60 s, or until
...": then it is ok, and the entry and save_as still say which bound ended it; an inner step's failure stops it as stop_on_error says. save_as stores
{rounds, stopped_by, seconds}. It may sit inside foreach, if and another repeat_until, and a foreach inside it.

Branch: {"if": <condition>, "then": [...], "else": [...]}. Conditions are {"value": "${x}", "<op>": y}
with op one of equals, not_equals, contains, not_contains, matches (regex), gt, gte, lt, lte, truthy,
falsy; or {"exists": "${x.y}"}, {"all": [...]}, {"any": [...]}, {"not": {...}}. There is no expression
language and nothing is evaluated as code on the server.
equals and not_equals: a value and its text are one (0 and "0", true and "true", [1] and "[1]"), since
save_as turns the text a tool returned into a number, true, null or JSON where it can. "007" stays text, so
it is not 7.
contains and not_contains test by the type of "value": an array has an element equal to the wanted value
(strict, except that a number and its digits as text are one: 1 and "1"; true is not 1), a string has the
wanted text inside it (a number is looked for as its digits), an object has the wanted key. A number,
true or null cannot be tested, nor can an array or object be looked for inside a string or object: that
is an error naming the type, not false. A step that saved JSON (save_as parses it) is an array or object,
so {"value": "${ids}", "contains": 7} works on a saved list.

Step limit: a run executes at most 2000 tool steps. Each tool step that runs counts once, so a foreach
over 100 rows of 3 steps is 300, and every round of a repeat_until counts its steps again (a loop of
1000 rounds of 3 steps stops during round 667). if, foreach and repeat_until entries themselves do not count.
At the limit the run stops before the next step, whatever stop_on_error says: stopped_by "step_limit",
failed_at and resume_with name the step that did not run, vars are whole, and the reply lists
keys and buttons still held. Nothing is let go for you, as after any other stop (a failure, a pause,
repeat_until's time limit): key_up and mouse_up do it. Split a longer job into runs and pass vars back.

Pictures: a screenshot step with output_mode "inline_image" sends its picture back with this reply as an
image block (the first 4, about 2 MB of base64 in all). The others stay files, and the JSON key
inline_images lists which were attached and the paths of those that were not.

Pause: {"tool": "sleep", "args": {"seconds": 3}}, or {"min": 6, "max": 11} for a uniform random pause in
that range. At most 300 s a step: the whole workflow is one call, and a client gives up on a call after
its own time limit.

Example, submitting a form once per row of data taken from the page:
  [{"tool": "evaluate", "args": {"expression": "JSON.stringify(window.rows)"}, "save_as": "rows"},
   {"foreach": "${rows}", "as": "row", "steps": [
     {"tool": "fill", "args": {"selector": "#name", "value": "${row.name}"}},
     {"if": {"value": "${row.active}", "truthy": true}, "then": [
       {"tool": "check", "args": {"selector": "#active"}}]},
     {"tool": "click", "args": {"selector": "#save"}}]}]

Args:
    steps: the steps above
    start_at: where to begin: a top-level index, or a dotted path from a failure report ("3.2.1" is step
        3, item 2 of its loop, inner step 1). One that does not exist is refused.
    stop_on_error: stop at the first failure (default). If False, keep going and report every result.
    vars: starting variables. Pass the `vars` of a failure report when resuming: nothing is kept between
        calls.
    output: "summary" (default): counts per tool, every failed or ignored step, and the result of each
        step with save_as, each reader (the get_* tools, query_selector_all, extract_*, browser_snapshot,
        describe_page, search_page, detect_content_pattern, evaluate) and the last step; vars only as this run set or changed
        them, and last without its text when its value holds it and no step failed or was ignored.
        A collected step points to name[index] instead of repeating the result, and a step whose save_as value
        has 200 characters or more says "vars.<name>". A successful summary omits last.value when it repeats that
        value.
        "failures": counts and failed or ignored steps; a run without a failure also returns `saved`, the
        values its save_as steps wrote (each cut past 2000 characters to its head and its tail, 10000 together, and it says so),
        and `last_result`, the last step's result, or "saved.<name>" when that step saved it. The note and
        the counts per tool come only with a failed or ignored step. Both shorter forms also show a step
        that succeeded with a caution: the page had scrolled since it was last measured, a button answered with an
        animation (a refused one often shakes), a drag began beside the canvas, a picture moved the page. The first
        10, the same sentence at most 3 times; cautions_not_shown counts the rest. An action after which the page did
        not change (a click on a dead button, a drag that did not land, a key nothing listened to) is an ok step too:
        no_page_change counts them per tool, and the first 3 of each tool (6 in all) are in shown. "full": the steps up to 200 (the rest counted) and every var.
        After a failure every mode keeps the whole vars and what a resume needs.

min_gap_ms: at least this many ms (0 to 5000) between the end of one tool step and the start of the next,
    the result says how much it waited. Chrome delivers every click, even a few ms apart; a page that
    ignores input while a tile flips or re-renders does not, so a run of clicks on such a page needs a gap,
    and often a pause before the first click too (Human Benchmark's Visual Memory ignores input for about
    100 ms after the tiles turn: a 50 ms gap still lost the first click, a 300 ms wait before it lost none).

run_id: a name for this run (1 to 40 letters, digits, . - _), else wf- and six hex digits. The result
    carries it as run_id. workflow_status(run_id) shows the run while it goes (the step it is on, steps
    done and failed, the last result), after it ended, and after a client cancelled the call, which
    otherwise leaves no trace of where it stopped; workflow_status(run_id, stop=True) stops it before its
    next step. A cancelled call (MCP notifications/cancelled) ends the step in flight where it awaits,
    stops any press or stroke it was sending, and lets go of nothing held; the client is told only
    "Request cancelled".

Before the first step runs, every tool step's tool name and argument names are checked (steps inside if,
foreach and repeat_until too; a step with ${...} in its args by the names it has). One or more refused
steps end the call with all of them named and "nothing ran", so a typo in step 9 does not cost the
time-critical steps before it.

A site's verification page (antibot_tripwire, default pause) stops the run before its next step whatever
stop_on_error says: status antibot_paused, paused_at, paused_path, antibot (trigger, page, next), whole vars
and resume_with, which re-runs a navigation that reached the page, else starts at the step after it.

A tool's text that is a plain number (5, 3.5) is saved as a number; a digit string that would lose
something as one (a 17 digit id, "007", "1.50") stays the string the tool returned. A number that
reaches a text parameter through ${name} is passed as its own digits.

Returns JSON. full: completed (capped at 200 entries, the rest counted), total and vars. summary and
failures: output names the mode, shown holds the steps kept, not_shown counts the rest, vars_unchanged
names input vars left out; past the 200 cap they still show failed or ignored steps (the first 100, the
rest counted in failed_or_ignored_not_shown). A step's result over 500 characters is cut, at a line break
where one is near, and ends with how much was left out. Each step has ms, how long its tool call took. On failure also failed_at, failed_path,
failure_context and resume_with. With stop_on_error=False, failed_count counts every failure, also past
that cap, and failed_paths lists the first 100. Steps the failed step depended on are not re-run on
resume, so check that any state they left on the page still holds.

Tools: navigate, reload, go_back/forward, click, click_text, click_role, fill, fill_form, type_text,
paste_text, press_key, select_option, check, uncheck, hover, scroll, scroll_to, mouse_click_xy,
mouse_drift, mouse_move, drag_and_drop, mouse_down, mouse_up, mouse_drag_path, mouse_replay, key_down,
key_up, smart_fill, wait_for*, wait_and_click, screenshot, evaluate, get_text, get_attribute, get_url, get_links,
get_html, search_page, find_by_image, click_at_image, wait_for_pixel, screenshot_burst, query_selector_all, extract_table, extract_structured, detect_content_pattern,
browser_snapshot, accessibility_snapshot, form_introspect, inspect_element, scrape_page, list_frames,
frame_evaluate, describe_page, site_search, vision_locate, assert_*, storage_*, cookie_import, storage_state_load,
and sleep.
A ${name} that is null fails the step when its argument needs a value, and in the middle of a text always; the
error names the variable and nothing is done. It used to be typed as the word None. An argument whose default is
null is left out instead. Test one first with {"value": "${name}", "truthy": true}.
