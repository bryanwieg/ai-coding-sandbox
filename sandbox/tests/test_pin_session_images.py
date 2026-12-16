"""pin-session-images: every image pinned, partial or invalid input refused,
and the pinned file still loads with all profiles."""

import os
import re

import pytest

from conftest import SANDBOX, run

PIN = SANDBOX / "bin" / "pin-session-images"
IMAGES = ["agent", "docker-daemon", "proxy", "forwarder", "ssh-agent", "lifecycle"]


def digest(n):
    return f"sha256:{n:064d}"


def test_every_image_is_pinned(tmp_path):
    numbers = [1, 3, 4, 5, 6, 7]
    result = run([str(PIN), *(f"{i}={digest(n)}" for i, n in zip(IMAGES, numbers))])
    assert result.returncode == 0, result.stderr
    pinned = result.stdout
    images = re.findall(
        r"^\s*image:", (SANDBOX / "compose.session.yaml").read_text(), re.MULTILINE
    )
    assert pinned.count("image: ghcr.io/bryanwieg/ai-coding-sandbox@sha256:") == len(
        images
    )
    for n in (1, 6, 7):
        assert f"ai-coding-sandbox@{digest(n)}" in pinned
    (tmp_path / "compose.yaml").write_text(pinned)
    profiles = [
        a
        for p in ("claude", "codex", "docker", "publish", "ssh", "tools")
        for a in ("--profile", p)
    ]
    env = os.environ | {
        "SANDBOX_UID": "1000",
        "SANDBOX_GID": "1000",
        "SANDBOX_REFERENCE": "/tmp",
    }
    loaded = run(
        ["docker", "compose", "-f", "compose.yaml", *profiles, "config", "--quiet"],
        cwd=tmp_path,
        env=env,
    )
    assert loaded.returncode == 0, loaded.stderr


@pytest.mark.parametrize(
    ("argument", "message"),
    [
        (f"agent={digest(1)}", "are not pinned"),
        ("agent=sha256:short", "invalid digest"),
        (f"claude={digest(1)}", "unknown image"),
    ],
)
def test_bad_input_is_refused(argument, message):
    result = run([str(PIN), argument])
    assert result.returncode != 0
    assert message in result.stderr
