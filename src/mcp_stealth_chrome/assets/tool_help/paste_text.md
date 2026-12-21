Paste text, or formatted html, into a field or a rich editor.

html= (or method="paste" / "drop") gives the page a TRUSTED paste or drop (isTrusted true) that
carries text/html, which is what an editor such as TipTap, ProseMirror, Lexical or Quill reads
to keep bold, italic, links and fonts. The result says whether the page's event was trusted and
which formatting tags the editor kept or dropped (the editor's own html is read back and its
tags compared with the html asked for). An editor that drops a tag is an error naming it.
  method="paste": a real Meta/Ctrl+C with commands copy (a one-shot capturing listener fills the
    clipboard data, the page's own copy handlers never see it), then a real Meta/Ctrl+V with
    commands paste. Headless only: headless Chrome keeps that clipboard inside the process
    (the macOS pasteboard did not change). In a headed or attached browser the clipboard is the
    person's own, so it is refused there.
  method="drop": a real drag and drop (Input.dispatchDragEvent) at the field's centre. No
    clipboard is used, so it is the way in a headed browser. It inserts where it lands.
  method="auto" (default): paste in a headless browser, drop in a headed one, when html is given.
  method="synthetic": the old way below, UNTRUSTED events (isTrusted false); the default for
    plain text without html, since it also sets the value of a framework-controlled input.
replace=True selects everything in the editor first. With a paste that is the selection the paste
replaces. A drop cannot replace, so the editor is emptied first with a real select-all and Backspace
(the way fill empties a rich editor, read back; the clipboard is not used) and then dropped into; if it
cannot be emptied nothing is dropped. A page that listens only for paste events does not see a drop,
and the result says so. The key presses reach the page as keydown and keyup of Meta/Ctrl+C and
Meta/Ctrl+V (and of the select-all and Backspace before a replacing drop).
In an iframe, pass the frame's own element; the clipboard path was measured in the top page.

The synthetic path: set field value by simulating a paste event sequence.

Use when fill / type_text don't register on modern frameworks (SolidJS
runes, Svelte 5 runes, some Qwik forms) that ONLY listen for paste
events or beforeinput with inputType:'insertFromPaste'.

Sequence dispatched (mimics a real Cmd-V):
  1. focus
  2. ClipboardEvent('paste', {clipboardData: 'text/plain': text})
  3. InputEvent('beforeinput', {inputType: 'insertFromPaste', data: text})
  4. native value setter (HTMLInputElement / HTMLTextAreaElement)
  5. InputEvent('input', {inputType: 'insertFromPaste', data: text})
  6. Event('change')

Args:
    text: value to paste
    ref: element ref from browser_snapshot
    selector: CSS selector
    submit: if True, simulate Enter keypress after paste
    html: formatted content to paste; text is then its plain-text form (may be "" to derive it)
    method: auto, paste, drop or synthetic, as above
    replace: select everything in the editor before a paste
