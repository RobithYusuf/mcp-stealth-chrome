See a workflow_run that is going, has ended, or was cancelled; optionally stop it.

Without run_id: this session's runs, the ones still going first (at most 30 are remembered; a
server restart forgets them), each in short form. With run_id: that run in full. A run reports
its state (running, finished, failed, paused, stopped, cancelled, errored), seconds elapsed, the
step it is on (path, tool, label, how long), steps executed, ok, failed and ignored, the last
step's result line (cut at 200 characters, as the step's own tool returned it), how it ended
(failed_at, paused_at, resume point), and `held`: the keys and buttons held down on the active
tab right now.

A call the client cancelled (MCP notifications/cancelled) ends the step in flight where it waits
and the client hears only "Request cancelled": this is where to see which step that was
(cut_off_step), how many steps ran before it and what is still held. That step may have acted
already; steps after it never ran.

The run id comes from the workflow_run result, or from the run_id you gave workflow_run. A call you
moved to the background has no result yet: give run_id up front, or list the runs here.

stop=True (with run_id) asks a running run to stop before its next tool step. The step in
flight finishes (a long sleep or wait runs to its end), nothing held is let go, and the run's own
result then says stopped_by "stop_requested" with the vars and start_at to resume. The reply says
only that the stop was asked for, never that the run has stopped: ask again for its state.

Args:
    run_id: the run to show (or stop). Left out, the list.
    stop: ask that run to stop before its next step.
