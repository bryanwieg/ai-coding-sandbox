"""sandbox-init-config: the reference root default and validation, the files
it writes and their modes, never overwriting templates, and --force."""

import os

import pytest

from conftest import SANDBOX, run

INIT = SANDBOX / "image" / "sandbox-init-config"
POLICY = SANDBOX / "image" / "sandbox-policy"


def init(folder, answers="", *args):
    """Run the script for a project at FOLDER, answering its prompts with ANSWERS."""
    folder.mkdir(parents=True, exist_ok=True)
    env = os.environ | {"SANDBOX_INIT_DIR": str(folder), "HOST_PWD": str(folder)}
    return run([str(INIT), *args], input=answers, env=env)


def value(folder, key, name="env"):
    for line in (folder / ".sandbox" / name).read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.removeprefix(f"{key}=")
    return ""


def mode(path):
    return oct(path.stat().st_mode & 0o777)


@pytest.fixture
def project(tmp_path):
    """A project below src/, set up with no answers."""
    folder = tmp_path / "workspace" / "src" / "team" / "My_App"
    result = init(folder)
    assert result.returncode == 0, result.stderr
    return folder


def test_env_holds_the_settings(project):
    assert mode(project / ".sandbox" / "env") == "0o600"
    assert value(project, "SANDBOX_REFERENCE") == ""
    assert value(project, "COMPOSE_PROJECT_NAME") == "my_app"
    assert value(project, "COMPOSE_PATH_SEPARATOR") == ","
    assert (
        value(project, "COMPOSE_FILE")
        == "oci://ghcr.io/bryanwieg/ai-coding-sandbox-compose:latest"
    )
    assert value(project, "COMPOSE_PROFILES") == "docker,publish"
    assert value(project, "SANDBOX_UID") == str(os.getuid())
    assert value(project, "SANDBOX_GID") == str(os.getgid())


def test_secrets_file_and_templates(project):
    sandbox = project / ".sandbox"
    agent_env = (sandbox / "agent.env").read_text().splitlines()
    assert all(line.startswith("#") for line in agent_env)
    assert mode(sandbox / "agent.env") == "0o600"
    ignored = (sandbox / ".gitignore").read_text().splitlines()
    assert "env" in ignored
    assert "agent.env" in ignored
    policy = str(sandbox / "egress-policy.yaml")
    assert run([str(POLICY), "check", "project", policy]).returncode == 0
    additions = run([str(POLICY), "additions", policy])
    assert additions.returncode == 0
    assert additions.stdout == ""
    assert (sandbox / "ssh" / "config").is_file()
    assert (sandbox / "ssh" / "known_hosts").is_file()
    assert not (sandbox / ".env.tmp").exists()


def test_existing_env_is_kept(project):
    result = init(project, "\n\n")
    assert result.returncode != 0
    assert "already exists" in result.stderr


def test_force_keeps_templates_and_agent_env(project):
    sandbox = project / ".sandbox"
    (sandbox / "egress-policy.yaml").write_text("https:\n  - kept.example\n")
    (sandbox / "agent.env").write_text("MY_SERVICE_TOKEN=kept-token\n")
    (sandbox / ".gitignore").write_text("env\ncustom-secret\n")
    assert init(project, "", "--force").returncode == 0
    assert value(project, "COMPOSE_PROJECT_NAME") == "my_app"
    assert "kept.example" in (sandbox / "egress-policy.yaml").read_text()
    assert (
        "MY_SERVICE_TOKEN=kept-token"
        in (sandbox / "agent.env").read_text().splitlines()
    )
    ignored = (sandbox / ".gitignore").read_text().splitlines()
    assert "custom-secret" in ignored
    assert "agent.env" in ignored


def test_no_reference_by_default(tmp_path):
    assert init(tmp_path / "standalone", "\n\n").returncode == 0
    assert value(tmp_path / "standalone", "SANDBOX_REFERENCE") == ""


def test_dot_reference_exposes_only_the_project(tmp_path):
    project = tmp_path / "workspace" / "src" / "other"
    assert init(project, "\n", "--reference", ".").returncode == 0
    assert value(project, "SANDBOX_REFERENCE") == ""


def test_absolute_reference_is_kept_without_trailing_slash(tmp_path):
    project = tmp_path / "workspace" / "src" / "third"
    assert (
        init(project, "", "--reference", f"{tmp_path}/workspace/src/").returncode == 0
    )
    assert value(project, "SANDBOX_REFERENCE") == f"{tmp_path}/workspace/src"


def test_relative_reference_is_refused(tmp_path):
    result = init(
        tmp_path / "workspace" / "src" / "fifth", "", "--reference", "relative/path"
    )
    assert result.returncode != 0
    assert "must be an absolute path" in result.stderr


def test_relative_host_pwd_is_refused(tmp_path):
    env = os.environ | {"SANDBOX_INIT_DIR": str(tmp_path), "HOST_PWD": "relative"}
    result = run([str(INIT)], input="\n\n", env=env)
    assert result.returncode != 0
    assert "HOST_PWD" in result.stderr
