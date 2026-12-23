"""`mcp-stealth-chrome install-skill`: put the stealth-chrome Claude Code skill where Claude Code
reads skills, so `/stealth-chrome` works and agents learn the tools before using them.

The skill ships inside the package (assets/claude-skill/SKILL.md). It names no AI model and
carries no key: the vision provider for CAPTCHA tools is the user's own (BYOK).

Where it goes, first match wins:
  --dir PATH                     PATH/stealth-chrome/SKILL.md
  --project                      ./.claude/skills/stealth-chrome/SKILL.md
  $CLAUDE_CONFIG_DIR/skills      when that variable is set
  ~/.claude/skills               otherwise

A copy the person edited is never replaced without --force, and then the old one is kept beside it
as SKILL.md.bak.
"""
from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path
from typing import Optional

NAME = "stealth-chrome"

# sha256 of every SKILL.md an earlier release shipped. A copy that still matches one was never
# edited, so an upgrade replaces it without --force and keeps no .bak. Add the outgoing version's
# hash here whenever SKILL.md changes (tests/test_skill_install.py checks it is listed).
SHIPPED = {
    "11cef8e6829d86f2659cb40b7f7939404f1aa49e607bdc3a8d1a5e1475ed9472",  # 0.25.11
    "c1cf3b05784dcb4dcf0c25c8aebe08ecf87e8360bab86b858dc53103048a3008",  # 0.25.12 to 0.25.14
    "bacb72dddab1b30e54f5dfbbfff7f0ff6ffa38789ae4f999142e5c60209434de",  # 0.25.15 to 0.25.17
    "1b9ec4b21dd6a5afb8a3a9fcbd348ff0e837d5a420e8a483b313c0cc0a5d9cb1",  # 0.25.18 to 0.26.0
    "906e1d76857435acc6bc19d80f1de3920f5cee48207fc3e3ae559079757a0351",  # 0.26.1 to 0.27.0
    "c55975b4b07e471f6d862a0305fcfdd578cbf725ecb32cb5e98f6f43cb314c38",  # 0.27.1
    "bc00ba580c6a17ab4aa3c35fb4d1865c9fb8f4a6ca635a995458562c2ee92258",  # outgoing workflow collection update
    "3b96f26f5e18be9ede5ceb4eaf9f2df1eeadb2f0ca2ec96479bf33eaadef241d",  # outgoing workflow collection update
    "f4569a4c58b0c9c3b2ce1ab996152d3410e7d145ef33097a6480936c5706cef5",  # outgoing FedCM account chooser update
    "96d63aed441334bf2b3af6ef7202fd2681923c7cc1ff6be7ad98484fc97162d7",  # 0.29.0
    "984e8899db847e8bf31fbf6ef63cb673f738738ea8215dbb3085eee6401910c5",  # 0.29.1 to 0.29.2
    "456dd607d3a7fa15e1c9869497a0f0ec53e921fe04eec8f1e2ecd29797a89d69",  # 0.30.0 to 0.33.0
    "fa1b3dcd80f700b1ee5840c40bfe0d6589b49e552115d4b13809d5461dbb3aa9",  # 0.34.0
    "1a01b4062dfdc23cbf48dd1638e6032176cd5470ae4a51b1dd84bcd2ce2f0e53",  # 0.34.1
    "e0e490489369e3f5b5bc746d4172714ad00082e09e24a6a1c0a6261321037116",  # 0.35.0
    "b612ff055078ef9ac4c256b8595c5be781d15e8de3c1599454fc7e1394b0bfde",  # 0.36.0 to 0.39.0
    "21efa6f6159a033ba3455e11e6f1f3cd2751964521dc0a56f7800723eb0ce367",  # 0.40.0
    "fad2fca9c948657cea25291ebbc0cec12bbeea651bbad17aa620d193555de9e3",  # 0.41.0
    "5f82da1083babbcdc7f60effc1b21add2f8af8432eadb617668724c6f03d7000",  # 0.42.0
    "1dac7c6a8512e951c282453004c46013d693fbacc18307d6f49c97480e7838a1",  # 0.42.1
    "477d40005a439c72ff526878dba8bed6b2eb550c7059faf4456923f6c21e4395",  # 0.42.2
    "d37632ee988665b0b6781db84e0b4f792f7043094244945ff1e355b99aecf8bf",  # 0.43.0
    "f545e00ee3816ff3c96bc54277cfbcd39bf7c25959634a6e5cf58b7685611672",  # 0.44.0 to 0.44.3
    "b28483c87e3a26fe441ce18dcbadfbadbf553e93b6bb12b8cd4ea533ceb5c6e3",  # 0.45.0 to 0.49.1
}


def bundled() -> Path:
    return Path(__file__).with_name("assets") / "claude-skill" / "SKILL.md"


def skills_root(project: bool = False, directory: Optional[str] = None) -> Path:
    if directory:
        return Path(directory).expanduser()
    if project:
        return Path.cwd() / ".claude" / "skills"
    config = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return (Path(config).expanduser() if config else Path.home() / ".claude") / "skills"


def _write(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def install(project: bool = False, directory: Optional[str] = None, force: bool = False) -> tuple[int, str]:
    """(exit code, message). 0 installed or already current, 2 refused."""
    text = bundled().read_text(encoding="utf-8")
    target = skills_root(project, directory) / NAME / "SKILL.md"
    if target.exists():
        current = target.read_text(encoding="utf-8", errors="replace")
        if current == text:
            return 0, f"already installed and current: {target}"
        if hashlib.sha256(current.encode("utf-8")).hexdigest() in SHIPPED:
            _write(target, text)
            return 0, f"updated {target} from an earlier version (it had not been edited)"
        if not force:
            return 2, (f"refused: {target} differs from this version's skill (edited, or from another "
                       "version). Run again with --force to replace it; the old file is kept as SKILL.md.bak.")
        _write(target.with_name("SKILL.md.bak"), current)
        _write(target, text)
        return 0, f"replaced {target} (the previous one is SKILL.md.bak beside it)"
    _write(target, text)
    return 0, f"installed {target}"


def cli(argv: list[str]) -> int:
    """`mcp-stealth-chrome install-skill [--project | --dir PATH] [--force] [--print]`."""
    args = list(argv)
    if "-h" in args or "--help" in args:
        print("usage: mcp-stealth-chrome install-skill [--project | --dir PATH] [--force] [--print]\n"
              "Installs the stealth-chrome skill for Claude Code. Then type /stealth-chrome in a new session.")
        return 0
    if "--print" in args:
        print(bundled().read_text(encoding="utf-8"), end="")
        return 0
    directory = None
    if "--dir" in args:
        i = args.index("--dir")
        if i + 1 >= len(args):
            print("refused: --dir needs a path")
            return 2
        directory = args[i + 1]
    code, message = install(project="--project" in args, directory=directory, force="--force" in args)
    print(message)
    if code == 0:
        print("Type /stealth-chrome in Claude Code (a new session picks it up). Agents also load it on their own "
              "when a task needs the stealth browser.")
    return code
