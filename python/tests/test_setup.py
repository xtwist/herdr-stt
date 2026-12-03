from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
UPDATE_HERDR_CONFIG = ROOT / "scripts/update_herdr_config.py"
SPEC = importlib.util.spec_from_file_location("plugin_setup", ROOT / "scripts/setup.py")
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


def test_setup_preserves_configuration_and_quotes_relocated_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    root = tmp_path / 'plugin with spaces % and $'
    root.mkdir()
    shutil.copytree(ROOT / "systemd", root / "systemd")
    shutil.copy(ROOT / "config.example.toml", root)
    config = tmp_path / "settings/config.toml"
    state = tmp_path / "state"
    units = tmp_path / "units"
    setup.setup(root, config, state, units, activate=False)
    assert tomllib.loads(config.read_text())["model"]["name"] == "large-v3-turbo"
    assert config.stat().st_mode & 0o777 == 0o600
    service = (units / "herdr-stt.service").read_text()
    assert 'ExecStart=:"' in service
    assert '%% and $' in service
    assert 'Environment="HERDR_STT_CONFIG=' in service
    assert "@PROJECT_ROOT@" not in service
    tray = (units / "herdr-stt-tray.service").read_text()
    assert 'bin/herdr-stt" tray' in tray
    assert "WantedBy=graphical-session.target" in tray
    existing_config = "[model]\nname = 'small'\n\n[context]\ntext = 'Keep my settings'\n"
    config.write_text(existing_config)
    old_mtime = (units / "herdr-stt.service").stat().st_mtime_ns
    setup.setup(root, config, state, units, activate=False)
    assert config.read_text() == existing_config
    assert (units / "herdr-stt.service").stat().st_mtime_ns == old_mtime


def test_manifest_versions_and_commands_are_publishable():
    manifest = tomllib.loads((ROOT / "herdr-plugin.toml").read_text())
    cargo = tomllib.loads((ROOT / "Cargo.toml").read_text())
    python = tomllib.loads((ROOT / "python/pyproject.toml").read_text())
    assert manifest["version"] == cargo["package"]["version"] == python["project"]["version"]
    assert manifest["platforms"] == ["linux"]
    assert manifest["id"] == "herdr.stt"
    assert manifest["startup"][0]["command"] == ["bin/herdr-stt", "setup"]
    actions = manifest["actions"]
    assert len({action["id"] for action in actions}) == len(actions)
    assert {"toggle", "cancel", "status", "setup", "reload"} <= {a["id"] for a in actions}
    assert next(a["command"] for a in actions if a["id"] == "setup") == [
        "bin/herdr-stt", "setup", "--keybinding",
    ]


@pytest.mark.parametrize("enabled", [False, True])
def test_setup_only_refreshes_the_corrector_when_enabled(tmp_path, monkeypatch, enabled):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(setup.subprocess, "run", run)
    config = tmp_path / "config.toml"
    config.write_text(f"[correction]\nenabled = {str(enabled).lower()}\n")
    setup.setup(ROOT, config, tmp_path / "state", tmp_path / "units", activate=True)
    restarts = [command for command in calls if "try-restart" in command]
    assert restarts == [[
        "systemctl", "--user", "try-restart", setup.STT_UNIT,
        *([setup.CORRECTOR_UNIT] if enabled else []),
    ]]


def test_keybinding_honors_config_override_and_preserves_a_symlink(tmp_path, monkeypatch):
    config = tmp_path / "settings.toml"
    original = '[keys]\nnext_tab = "prefix+n"\n'
    config.write_text(original)
    link = tmp_path / "config.toml"
    link.symlink_to(config)
    monkeypatch.setenv("HERDR_CONFIG_PATH", str(link))
    for _ in range(2):
        subprocess.run([sys.executable, UPDATE_HERDR_CONFIG], check=True)
    commands = tomllib.loads(config.read_text())["keys"]["command"]
    assert [(command["key"], command["command"]) for command in commands] == [
        ("ctrl+alt+v", "herdr.stt.toggle"),
    ]
    assert link.is_symlink()
    assert [path.read_text() for path in tmp_path.glob("settings.toml.herdr-stt-backup-*")] == [
        original,
    ]


@pytest.mark.parametrize("original", [
    '[keys]\nnext_tab = ["prefix+n", "Option+Control+v"]\n',
    '[[keys.command]]\nkey = "alt+ctrl+v"\ntype = "shell"\ncommand = "some-command"\n',
])
def test_keybinding_leaves_existing_shortcuts_untouched(tmp_path, original):
    config = tmp_path / "config.toml"
    config.write_text(original)
    result = subprocess.run(
        [sys.executable, UPDATE_HERDR_CONFIG, config], capture_output=True, text=True, check=False,
    )
    assert result.returncode != 0
    assert "Ctrl+Alt+V is already bound" in result.stderr
    assert config.read_text() == original
