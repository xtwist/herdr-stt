#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import shutil
import tempfile
import time
import tomllib
from pathlib import Path

MARKER_START = "# herdr-stt:start"
MARKER_END = "# herdr-stt:end"
BLOCK = f"""

{MARKER_START}
[[keys.command]]
key = "ctrl+alt+v"
type = "plugin_action"
command = "herdr.stt.toggle"
description = "Voice input"
{MARKER_END}
"""


def uses_default_key(binding: object) -> bool:
    if not isinstance(binding, str):
        return False
    aliases = {"control": "ctrl", "option": "alt", "meta": "alt"}
    parts = [part.strip() for part in binding.split("+")]
    if parts.count("v") != 1:
        return False
    return {aliases.get(part.lower(), part.lower()) for part in parts} == {"ctrl", "alt", "v"}


def main() -> int:
    parser = argparse.ArgumentParser()
    config_home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    config_path = os.environ.get("HERDR_CONFIG_PATH")
    parser.add_argument(
        "path",
        nargs="?",
        type=Path,
        default=Path(config_path) if config_path else config_home / "herdr/config.toml",
    )
    args = parser.parse_args()
    path: Path = args.path.expanduser().resolve()
    text = path.read_text() if path.exists() else ""
    parsed = tomllib.loads(text) if text.strip() else {}
    keys = parsed.get("keys", {})
    commands = keys.get("command", [])
    for command in commands:
        if command.get("type") == "plugin_action" and command.get("command") == "herdr.stt.toggle":
            print(f"Herdr STT keybinding already present in {path}")
            return 0
    for name, binding in keys.items():
        if name == "command":
            continue
        bindings = binding if isinstance(binding, list) else [binding]
        if any(uses_default_key(key) for key in bindings):
            raise SystemExit(f"Ctrl+Alt+V is already bound to keys.{name} in {path}")
    for command in commands:
        if uses_default_key(command.get("key")):
            name = command.get("command") or command.get("type")
            raise SystemExit(f"Ctrl+Alt+V is already bound to {name!r} in {path}")
    if MARKER_START in text or MARKER_END in text:
        raise SystemExit("found an incomplete herdr-stt marker block; fix it before installing")

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name(f"{path.name}.herdr-stt-backup-{time.time_ns()}")
        shutil.copy2(path, backup)
        print(f"Backed up Herdr config to {backup}")
    updated = text + BLOCK
    tomllib.loads(updated)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as handle:
        handle.write(updated)
        temporary = Path(handle.name)
    temporary.replace(path)
    print(f"Added Ctrl+Alt+V binding to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
