"""Claude's settings startup hook: it accepts bypass mode, sets the
usage-capturing status line when there is none, keeps any other status line
and setting, and changes nothing on a rerun. The status line it writes saves
usage JSON atomically and prints nothing."""

import json
import os
import subprocess

import pytest

from conftest import SANDBOX, run

HOOK = SANDBOX / "claude" / "init.d" / "20-settings"


def start(folder):
    """Run the hook with config folder FOLDER and return its combined output."""
    folder.mkdir(exist_ok=True)
    env = os.environ | {"CLAUDE_CONFIG_DIR": str(folder)}
    result = run(
        ["sh", str(HOOK)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    return result.stdout


def settings(folder):
    return json.loads((folder / "settings.json").read_text())


@pytest.fixture
def capture(tmp_path):
    """The status line command the hook writes into a new config folder."""
    start(tmp_path / "fresh")
    return settings(tmp_path / "fresh")["statusLine"]["command"]


def test_new_folder_gets_bypass_and_capture_quietly(tmp_path):
    output = start(tmp_path / "fresh")
    written = settings(tmp_path / "fresh")
    assert output == ""
    assert written["skipDangerousModePermissionPrompt"] is True
    assert written["statusLine"]["type"] == "command"


def test_second_start_changes_nothing(tmp_path):
    start(tmp_path / "fresh")
    before = (tmp_path / "fresh" / "settings.json").read_text()
    start(tmp_path / "fresh")
    assert (tmp_path / "fresh" / "settings.json").read_text() == before


def test_other_settings_are_kept(tmp_path, capture):
    folder = tmp_path / "kept"
    folder.mkdir()
    (folder / "settings.json").write_text('{"model": "opus", "env": {"A": "1"}}\n')
    start(folder)
    written = settings(folder)
    assert [written["model"], written["env"]] == ["opus", {"A": "1"}]
    assert written["statusLine"]["command"] == capture


def test_another_status_line_is_kept(tmp_path):
    folder = tmp_path / "own"
    folder.mkdir()
    own = {"type": "command", "command": "echo mine", "padding": 1}
    (folder / "settings.json").write_text(json.dumps({"statusLine": own}))
    start(folder)
    assert settings(folder)["statusLine"] == own


def status(folder, command, data):
    """Run the status line COMMAND in config folder FOLDER with DATA on stdin."""
    folder.mkdir(exist_ok=True)
    env = os.environ | {"CLAUDE_CONFIG_DIR": str(folder)}
    return run(["sh", "-c", command], input=data + "\n", env=env)


WITH_LIMITS = '{"rate_limits": {"five_hour": {"used_percentage": 5}}}'


def test_status_line_saves_usage_quietly(tmp_path, capture):
    folder = tmp_path / "none"
    result = status(folder, capture, WITH_LIMITS)
    assert (result.returncode, result.stdout) == (0, "")
    assert (folder / "claude-usage.json").read_text() == WITH_LIMITS + "\n"
    assert list(folder.glob("claude-usage.json.*")) == []


def test_input_without_rate_limits_keeps_saved_usage(tmp_path, capture):
    folder = tmp_path / "none"
    status(folder, capture, WITH_LIMITS)
    status(folder, capture, '{"model": {}}')
    assert (folder / "claude-usage.json").read_text() == WITH_LIMITS + "\n"
    assert list(folder.glob("claude-usage.json.*")) == []
