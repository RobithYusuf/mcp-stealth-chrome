"""Text the server reads or writes is UTF-8 on every OS, not the machine's code page.

Windows opens a text file as cp1252 unless told otherwise: a Chrome Preferences or Local State file
with a non-ASCII profile name, a cookie file or a token then fails to read (UnicodeDecodeError) or is
read wrong. The tests that read the package's own sources must say it too.
"""

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "mcp_stealth_chrome"


def _without_encoding(root: Path) -> list[str]:
    found = []
    for source in sorted(root.rglob("*.py")):
        tree = ast.parse(source.read_bytes(), filename=str(source))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("read_text", "write_text")
                    and not any(k.arg == "encoding" for k in node.keywords)
                    and not any(isinstance(a, ast.Constant) and isinstance(a.value, str)
                                and node.func.attr == "read_text" for a in node.args)):
                found.append(f"{source.relative_to(root).as_posix()}:{node.lineno}")
    return found


def test_no_source_reads_or_writes_text_in_the_machine_code_page():
    # launcher.py and dock_icon.py are macOS only and write ASCII, but say it anyway: none is exempt.
    assert _without_encoding(PACKAGE) == []


def test_the_scan_sees_a_call_without_an_encoding(tmp_path):
    (tmp_path / "bad.py").write_text("from pathlib import Path\nPath('x').read_text()\n", encoding="utf-8")
    (tmp_path / "good.py").write_text("from pathlib import Path\nPath('x').read_text(encoding='utf-8')\n",
                                      encoding="utf-8")
    assert _without_encoding(tmp_path) == ["bad.py:2"]
