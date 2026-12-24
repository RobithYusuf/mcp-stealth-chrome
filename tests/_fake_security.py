#!/usr/bin/env python3
"""A stand-in for macOS `security`, as far as keys.py uses it: items in a JSON file, exit 44 for a
missing one. It writes its own command line beside them, so a test can look for a value in it."""
import json
import os
import shlex
import sys
from pathlib import Path

STORE = Path(os.environ["FAKE_SECURITY_STORE"])


def main(argv):
    items = json.loads(STORE.read_text()) if STORE.exists() else {}
    with open(f"{STORE}.log", "a") as log:
        log.write(json.dumps(argv) + "\n")
    if argv == ["-i"]:
        argv = shlex.split(sys.stdin.readline())
    command, rest = argv[0], argv[1:]
    given = {}
    while rest:
        flag = rest.pop(0)
        given[flag] = rest.pop(0) if flag in ("-s", "-a", "-l", "-X") else True
    key = f"{given['-s']}|{given['-a']}"
    if command == "add-generic-password":
        items[key] = bytes.fromhex(given["-X"]).decode()
    elif key not in items:
        return 44
    elif command == "delete-generic-password":
        del items[key]
    elif "-w" in given:
        print(items[key])
    STORE.write_text(json.dumps(items))
    return 0


sys.exit(main(sys.argv[1:]))
