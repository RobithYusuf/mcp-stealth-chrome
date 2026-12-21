Clear a field and type into it with real key presses, then read it back.

A value the page only formatted (a card mask adding spaces, a date mask adding "/") is
filled and says how it reads; a value the page cut or changed is an error. Readonly,
disabled and contenteditable=false fields are reported as not editable with the value
actually read after the attempt.

A rich editor (contenteditable: ProseMirror, TipTap, Lexical, Quill, Slate, Draft) is emptied
first with a real select-all and Backspace, so the editor's own model drops the old text; if
it cannot be emptied the fill stops with an error and types nothing.

Input types color, date, time, datetime-local, month, week and range are set without
opening the native picker: the value goes through the value setter and an input and a
change event are dispatched. Those events are not trusted (isTrusted=false) and the result
says so. The value is checked for the type (color #rrggbb, date YYYY-MM-DD, range a number)
and the browser's own value is read back: a range keeps to its min, max and step.
Lengths over a value with emoji or combining marks also give the grapheme count.

humanize=True types with the same human rhythm as type_text (mean_delay seconds between keys
on average, keys held and overlapping). The special input types above are set in one step
and ignore it.
