"""The curl installer: piped into sh from zsh or bash, it downloads the shell
functions, creates the state volumes, and sources the functions once from the
startup file of the shell that ran it, not the login shell; a rerun replaces
the copy and repoints a startup file that sourced a checkout; it records the
download URL in source-url, which follows a rerun's URL; a failed or wrong
download keeps the working copy; it works without Docker, takes a named
startup file, and refuses an unknown shell."""

import os
import shutil

import pytest

from conftest import REPO, SANDBOX, run

INSTALL = REPO / "install.sh"
MARKER = "# ai-coding-sandbox shell functions"
STATE_VOLUMES = [
    "ai-coding-sandbox-claude-state",
    "ai-coding-sandbox-codex-state",
    # Kept only for the previous release's Compose file.
    "ai-coding-sandbox-" + "trust",
]


class Installer:
    def __init__(self, folder):
        self.folder = folder
        self.functions = folder / "sandbox.sh"
        shutil.copy(SANDBOX / "shell" / "sandbox.sh", self.functions)
        self.url = f"file://{self.functions}"
        bin_dir = folder / "bin"
        bin_dir.mkdir()
        shutil.copy(SANDBOX / "tests" / "stubs" / "install-docker", bin_dir / "docker")
        drop = {"ZDOTDIR", "XDG_DATA_HOME", "SANDBOX_FUNCTIONS_DIR"}
        self.env = {k: v for k, v in os.environ.items() if k not in drop}
        self.env |= {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "SANDBOX_FUNCTIONS_URL": self.url,
        }

    def home(self, name):
        home = self.folder / f"home-{name}"
        home.mkdir()
        return home

    def pipe(self, home, shell="bash", args="", **env):
        """Run `cat install.sh | sh ARGS` from SHELL with HOME set to HOME."""
        return run(
            [shell, "-c", f"cat '{INSTALL}' | sh {args}"],
            env=self.env | {"HOME": str(home)} | env,
        )


def installed(home):
    return home / ".local" / "share" / "ai-coding-sandbox"


@pytest.fixture
def installer(exec_tmp):
    return Installer(exec_tmp)


@pytest.mark.parametrize(
    ("shell", "rc", "login"),
    [("zsh", ".zshrc", "/bin/bash"), ("bash", ".bashrc", "/usr/bin/zsh")],
)
def test_install_from_shell(installer, shell, rc, login):
    if not shutil.which(shell):
        pytest.skip(f"{shell} is not installed")
    home = installer.home(shell)
    result = installer.pipe(home, shell, SHELL=login)
    assert result.returncode == 0, result.stderr
    functions = installed(home) / "sandbox.sh"
    assert functions.read_bytes() == installer.functions.read_bytes()
    assert (installed(home) / "source-url").read_text().strip() == installer.url
    lines = (home / rc).read_text().splitlines()
    assert lines.count(MARKER) == 1
    assert f'. "{functions}"' in lines
    other = ".bashrc" if rc == ".zshrc" else ".zshrc"
    assert not (home / other).exists()
    assert f'  . "{functions}"' in result.stdout.splitlines()
    assert sorted((home / "volumes").read_text().split()) == STATE_VOLUMES
    env = installer.env | {"HOME": str(home), "SHELL": login}
    assert (
        run([shell, "-c", f". '{home / rc}'; type sandbox-prune"], env=env).returncode
        == 0
    )


@pytest.fixture
def updated(installer):
    """A home whose startup file sourced a checkout, after one install."""
    home = installer.home("update")
    (home / ".bashrc").write_text(
        f'# mine\n{MARKER}\n. "/old/checkout/sandbox/shell/sandbox.sh"\n# after\n'
    )
    result = installer.pipe(home)
    return home, result


def test_rerun_repoints_checkout_keeping_other_lines(installer, updated):
    home, result = updated
    functions = installed(home) / "sandbox.sh"
    assert f"Pointed {home}/.bashrc" in result.stdout
    assert (
        home / ".bashrc"
    ).read_text() == f'# mine\n{MARKER}\n. "{functions}"\n# after\n'
    assert (installed(home) / "source-url").read_text().strip() == installer.url


def test_rerun_replaces_copy_and_adds_nothing(installer, updated):
    home, _ = updated
    with installer.functions.open("a") as f:
        f.write("# updated\n")
    result = installer.pipe(home)
    assert (
        installed(home) / "sandbox.sh"
    ).read_bytes() == installer.functions.read_bytes()
    assert "Pointed" not in result.stdout
    assert (home / ".bashrc").read_text().splitlines().count(MARKER) == 1
    assert (installed(home) / "source-url").read_text().strip() == installer.url


@pytest.fixture
def forked(installer, updated):
    """The updated home, rerun from another source, such as a fork."""
    home, _ = updated
    fork = installer.folder / "fork.sh"
    fork.write_text(installer.functions.read_text() + "# fork\n")
    installer.pipe(home, SANDBOX_FUNCTIONS_URL=f"file://{fork}")
    return home, fork


def test_rerun_from_another_source_records_it(forked):
    home, fork = forked
    assert (installed(home) / "sandbox.sh").read_bytes() == fork.read_bytes()
    assert (installed(home) / "source-url").read_text().strip() == f"file://{fork}"


@pytest.mark.parametrize("bad", ["missing", "wrong"])
def test_bad_download_keeps_working_copy(installer, forked, bad):
    home, fork = forked
    working = (installed(home) / "sandbox.sh").read_bytes()
    (installer.folder / "wrong").write_text("echo not the functions\n")
    result = installer.pipe(
        home, SANDBOX_FUNCTIONS_URL=f"file://{installer.folder / bad}"
    )
    assert result.returncode != 0
    assert (installed(home) / "sandbox.sh").read_bytes() == working
    assert (installed(home) / "source-url").read_text().strip() == f"file://{fork}"
    assert sorted(p.name for p in installed(home).iterdir()) == [
        "sandbox.sh",
        "source-url",
    ]
    if bad == "wrong":
        assert "is not the sandbox shell functions" in result.stderr


def test_installs_without_docker_into_named_file(installer):
    home = installer.home("named")
    result = installer.pipe(
        home, args=f"-s -- '{home}/custom-rc'", SANDBOX_TEST_NO_DOCKER="1"
    )
    assert "Docker is not reachable" in result.stderr
    assert MARKER in (home / "custom-rc").read_text().splitlines()
    assert (installed(home) / "source-url").read_text().strip() == installer.url
    assert not (home / ".bashrc").exists()
    assert not (home / "volumes").exists()


def test_unknown_shell_is_refused_before_writing(installer):
    home = installer.home("fish")
    result = run(
        ["sh", str(INSTALL)],
        env=installer.env | {"HOME": str(home), "SHELL": "/usr/bin/fish"},
    )
    assert result.returncode == 2
    assert "unsupported shell" in result.stderr
    assert list(home.iterdir()) == []
