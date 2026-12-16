"""The startup hooks that remove the Context7 MCP server earlier images
registered: the image's entry goes, everything else stays, and a server the
user configured under the same name is kept."""

import json
import os

from conftest import SANDBOX, run


def claude(folder):
    env = os.environ | {"CLAUDE_CONFIG_DIR": str(folder)}
    assert (
        run(
            ["sh", str(SANDBOX / "claude" / "init.d" / "10-remove-context7")], env=env
        ).returncode
        == 0
    )


def codex(folder):
    env = os.environ | {"CODEX_HOME": str(folder)}
    assert (
        run(
            ["sh", str(SANDBOX / "codex" / "init.d" / "10-remove-context7")], env=env
        ).returncode
        == 0
    )


def test_claude_loses_image_server_and_keeps_the_rest(tmp_path):
    config = tmp_path / ".claude.json"
    image = {"type": "stdio", "command": "context7-mcp", "args": [], "env": {}}
    config.write_text(
        json.dumps(
            {
                "theme": "dark",
                "mcpServers": {"context7": image, "other": {"command": "x"}},
            }
        )
    )
    claude(tmp_path)
    assert json.loads(config.read_text()) == {
        "theme": "dark",
        "mcpServers": {"other": {"command": "x"}},
    }


def test_claude_keeps_users_own_server(tmp_path):
    config = tmp_path / ".claude.json"
    own = '{"mcpServers":{"context7":{"type":"http","url":"https://example.invalid/mcp"}}}\n'
    config.write_text(own)
    claude(tmp_path)
    assert config.read_text() == own


def test_codex_loses_image_table_and_keeps_the_rest(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text(
        'model = "gpt"\n\n[mcp_servers.context7]\ncommand = "context7-mcp"\nenv_vars = ["CONTEXT7_API_KEY"]\n\n'
        '[projects."/workspace"]\ntrust_level = "trusted"\n'
    )
    codex(tmp_path)
    assert (
        config.read_text().rstrip("\n")
        == 'model = "gpt"\n\n[projects."/workspace"]\ntrust_level = "trusted"'
    )


def test_codex_keeps_users_own_table(tmp_path):
    config = tmp_path / "config.toml"
    own = '[mcp_servers.context7]\ncommand = "npx"\nargs = ["-y", "context7"]\n'
    config.write_text(own)
    codex(tmp_path)
    assert config.read_text() == own
