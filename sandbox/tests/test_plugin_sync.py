"""The plugin synchronization startup hooks of both agents, with a stubbed
agent CLI: removals run without failing the sync when the plugin is absent,
marketplaces are added and plugins installed in manifest order, the checksum
is recorded only after every entry succeeds, an unchanged manifest updates
each agent's plugins, and each agent waits until it is signed in."""

import os
import shutil
import subprocess

import pytest

from conftest import SANDBOX, run

MANIFEST = """# comment

remove old@gone
remove marketplace gone
marketplace owner/market
one@market
two@market
"""
HOOKS = {
    "claude": (SANDBOX / "claude" / "init.d" / "30-plugins", "CLAUDE_CONFIG_DIR"),
    "codex": (SANDBOX / "codex" / "init.d" / "20-plugins", "CODEX_HOME"),
}
EXPECTED = {
    "claude": [
        "plugin uninstall old@gone",
        "plugin marketplace remove gone",
        "plugin marketplace add owner/market",
        "plugin install one@market",
        "plugin install two@market",
    ],
    "codex": [
        "plugin remove old@gone",
        "plugin marketplace remove gone",
        "plugin marketplace add owner/market",
        "plugin add one@market",
        "plugin add two@market",
    ],
}


@pytest.fixture
def sync(exec_tmp):
    """Run AGENT's hook against the test manifest; return its calls and output."""
    (exec_tmp / "plugins.txt").write_text(MANIFEST)
    stubs = exec_tmp / "stubs"
    stubs.mkdir()
    for agent in HOOKS:
        shutil.copy(SANDBOX / "tests" / "stubs" / "agent-cli", stubs / agent)
    calls = exec_tmp / "calls"

    def call(agent, state, **env):
        hook, var = HOOKS[agent]
        text = hook.read_text().replace(
            f"/usr/local/share/{agent}/plugins.txt", str(exec_tmp / "plugins.txt")
        )
        (exec_tmp / "hook").write_text(text)
        calls.write_text("")
        env = (
            os.environ
            | {
                var: str(state),
                "PATH": f"{stubs}:{os.environ['PATH']}",
                "PLUGIN_TEST_CALLS": str(calls),
            }
            | env
        )
        result = run(
            ["sh", str(exec_tmp / "hook")],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        return result, calls.read_text().splitlines()

    return call


def signed_in(state, agent):
    state.mkdir()
    if agent == "codex":
        (state / "auth.json").write_text("")
    return state


def test_codex_waits_for_sign_in(sync, tmp_path):
    state = tmp_path / "codex"
    state.mkdir()
    _, calls = sync("codex", state)
    assert calls == []
    assert not (state / "plugins.manifest.sha256").exists()


@pytest.mark.parametrize("agent", HOOKS)
def test_failed_entry_continues_and_records_no_checksum(sync, tmp_path, agent):
    state = signed_in(tmp_path / agent, agent)
    _, calls = sync(agent, state, FAIL_TWO="1")
    assert calls == EXPECTED[agent]
    assert not (state / "plugins.manifest.sha256").exists()


@pytest.mark.parametrize("agent", HOOKS)
def test_marketplaces_and_plugins_in_order(sync, tmp_path, agent):
    state = signed_in(tmp_path / agent, agent)
    sync(agent, state, FAIL_TWO="1")
    _, calls = sync(agent, state)
    assert calls == EXPECTED[agent]
    assert (state / "plugins.manifest.sha256").stat().st_size > 0


def test_claude_updates_unchanged_manifest_and_survives_failed_update(sync, tmp_path):
    state = signed_in(tmp_path / "claude", "claude")
    sync("claude", state)
    result, calls = sync("claude", state, FAIL_TWO="1")
    assert result.returncode == 0
    assert calls == [
        "plugin marketplace update",
        "plugin update one@market",
        "plugin update two@market",
    ]


def test_codex_updates_unchanged_manifest_and_survives_failed_update(
    sync, exec_tmp, tmp_path
):
    """Remote plugins are left to Codex, as on a manifest change."""
    (exec_tmp / "plugins.txt").write_text(MANIFEST + "remote@openai-curated-remote\n")
    state = signed_in(tmp_path / "codex", "codex")
    cache = state / "plugins" / "cache" / "openai-curated-remote" / "remote" / "1.0.0"
    cache.mkdir(parents=True)
    sync("codex", state)
    result, calls = sync("codex", state, FAIL_TWO="1")
    assert result.returncode == 0
    assert calls == [
        "plugin marketplace upgrade",
        "plugin add one@market",
        "plugin add two@market",
    ]


def test_codex_skips_installed_remote_plugins(sync, exec_tmp, tmp_path):
    """Adding one downloads the marketplace's whole catalog, for minutes."""
    (exec_tmp / "plugins.txt").write_text(
        "here@openai-curated-remote\n"
        "emptied@openai-curated-remote\n"
        "absent@openai-curated-remote\n"
        "here@market\n"
    )
    state = signed_in(tmp_path / "codex", "codex")
    cache = state / "plugins" / "cache"
    (cache / "openai-curated-remote" / "here" / "1.0.0").mkdir(parents=True)
    (cache / "openai-curated-remote" / "emptied").mkdir()
    (cache / "market" / "here" / "1.0.0").mkdir(parents=True)
    _, calls = sync("codex", state)
    assert calls == [
        "plugin add emptied@openai-curated-remote",
        "plugin add absent@openai-curated-remote",
        "plugin add here@market",
    ]
    assert (state / "plugins.manifest.sha256").stat().st_size > 0


@pytest.mark.parametrize(("agent", "other"), [("claude", "codex"), ("codex", "claude")])
def test_waits_quietly_in_other_agents_session(sync, tmp_path, agent, other):
    state = tmp_path / agent
    state.mkdir()
    result, calls = sync(agent, state, SANDBOX_AGENT=other)
    assert calls == []
    assert result.stdout == ""
