"""sandbox-ssh-hostkey against a throwaway unprivileged sshd: it prints the
known_hosts line ssh itself would look up without logging in, reports a
listed key as known, refuses to offer a replacement for a changed key, and
fails cleanly without a host key or with an option-like host. It needs sshd
and ssh-keygen on the host."""

import random
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from conftest import SANDBOX, run

HELPER = SANDBOX / "image" / "sandbox-ssh-hostkey"
SSHD = shutil.which("sshd") or "/usr/sbin/sshd"

pytestmark = pytest.mark.skipif(not Path(SSHD).exists(), reason="sshd is not installed")


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """A listening sshd; yields (folder, port, its known_hosts line)."""
    folder = tmp_path_factory.mktemp("ssh")
    for key in ("host_key", "other_key"):
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(folder / key)],
            check=True,
        )
    port = random.randint(20000, 39999)
    (folder / "sshd_config").write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nHostKey {folder}/host_key\nPidFile none\nUsePAM no\nStrictModes no\n"
    )
    log = folder / "sshd.log"
    with log.open("w") as stderr:
        sshd = subprocess.Popen(
            [SSHD, "-D", "-e", "-f", str(folder / "sshd_config")], stderr=stderr
        )
    try:
        for _ in range(50):
            if "Server listening" in log.read_text():
                break
            time.sleep(0.1)
        else:
            pytest.fail(log.read_text())
        (folder / "ssh_config").write_text(
            f"Host target\n    HostName 127.0.0.1\n    Port {port}\n    User nobody\n"
            f"    UserKnownHostsFile {folder}/known_hosts\n"
        )
        key = " ".join((folder / "host_key.pub").read_text().split()[:2])
        yield folder, port, f"[127.0.0.1]:{port} {key}"
    finally:
        sshd.kill()
        sshd.wait()


def hostkey(folder, *args):
    return run([str(HELPER), "-F", str(folder / "ssh_config"), *args])


def test_unknown_host_gets_its_line_without_login(server):
    folder, _, expected = server
    (folder / "known_hosts").write_text("")
    result = hostkey(folder, "target")
    assert result.returncode == 0, result.stderr
    assert expected in result.stdout.splitlines()
    assert "SHA256:" in result.stdout
    assert "Accepted" not in (folder / "sshd.log").read_text()


def test_printed_line_satisfies_strict_checking(server):
    folder, _, expected = server
    (folder / "known_hosts").write_text(expected + "\n")
    result = hostkey(folder, "target")
    assert result.returncode == 0
    assert "already listed" in result.stdout
    ssh = [
        "ssh",
        "-F",
        str(folder / "ssh_config"),
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
    ]
    login = run(
        [*ssh, "target", "true"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    assert "Permission denied" in login.stdout


def test_changed_key_is_reported_not_offered(server):
    folder, port, expected = server
    other = " ".join((folder / "other_key.pub").read_text().split()[:2])
    (folder / "known_hosts").write_text(f"[127.0.0.1]:{port} {other}\n")
    result = hostkey(folder, "target")
    output = result.stdout + result.stderr
    assert result.returncode == 2
    assert any(
        line.startswith("WARNING: ") and "differs" in line
        for line in output.splitlines()
    )
    assert expected not in output.splitlines()


def test_no_host_key_fails_cleanly(server):
    folder, _, _ = server
    assert hostkey(folder, "-p", "1", "127.0.0.1").returncode == 1


def test_option_like_host_is_refused():
    assert run([str(HELPER), "-oProxyCommand=true"]).returncode == 64
