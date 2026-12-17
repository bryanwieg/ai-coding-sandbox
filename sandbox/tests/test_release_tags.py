"""release-tags: next and last version tags, and fingerprints that ignore the
build time and commit label but nothing else."""

import copy
import json

import pytest

from conftest import SANDBOX, run

TAGS = SANDBOX / "bin" / "release-tags"
LIST = """claude-latest
claude-sha-0123abc
claude-2.1.99
claude-2.1.327
claude-2.1.327_1
claude-2.1.327_9
claude-2.1.327_10
claude-2.1.327_x
codex-latest
codex-0.170.0
proxy-latest
proxy-2026.11.19
proxy-2026.11.19_1
proxy-2026.12.01
"""


def tags(stdin, *args):
    result = run([str(TAGS), *args], input=stdin)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.mark.parametrize(
    ("stdin", "args", "expected"),
    [
        pytest.param(
            LIST,
            ("next", "claude-2.1.328"),
            "claude-2.1.328",
            id="new version gets no suffix",
        ),
        pytest.param(
            LIST,
            ("next", "claude-2.1.327"),
            "claude-2.1.327_11",
            id="rebuild gets next suffix",
        ),
        pytest.param(
            LIST, ("next", "codex-0.170.0"), "codex-0.170.0_1", id="first rebuild is _1"
        ),
        pytest.param(
            "codex-0.170.00\n",
            ("next", "codex-0.170.0"),
            "codex-0.170.0",
            id="longer version is not a rebuild",
        ),
        pytest.param(
            LIST, ("last", "claude"), "claude-2.1.327_10", id="newest agent version tag"
        ),
        pytest.param(
            "forwarder-latest\nforwarder-sha-1\n",
            ("last", "forwarder"),
            "",
            id="moving and commit tags are not versions",
        ),
        pytest.param(
            "docker-daemon-2026.11.19\n",
            ("last", "docker"),
            "",
            id="one image does not match another",
        ),
    ],
)
def test_tags(stdin, args, expected):
    assert tags(stdin, *args) == expected


CONFIG = {
    "created": "2026-11-19T00:00:00Z",
    "architecture": "amd64",
    "os": "linux",
    "config": {
        "Env": ["A=1"],
        "Labels": {
            "org.opencontainers.image.revision": "aaa",
            "sandbox.agent": "claude",
        },
    },
    "rootfs": {"type": "layers", "diff_ids": ["sha256:1", "sha256:2"]},
    "history": [{"created": "2026-11-19T00:00:00Z"}],
}


def fingerprint(config):
    return tags(json.dumps(config), "fingerprint")


def test_rebuild_with_same_content_keeps_fingerprint():
    rebuilt = copy.deepcopy(CONFIG)
    rebuilt["created"] = rebuilt["history"][0]["created"] = "2026-11-20T00:00:00Z"
    rebuilt["config"]["Labels"]["org.opencontainers.image.revision"] = "bbb"
    assert fingerprint(rebuilt) == fingerprint(CONFIG)


def test_per_platform_listing_has_same_fingerprint():
    assert fingerprint({"linux/amd64": CONFIG}) == fingerprint(CONFIG)


def changed_layer(config):
    config["rootfs"]["diff_ids"][1] = "sha256:3"


def changed_agent(config):
    config["config"]["Labels"]["sandbox.agent"] = "codex"


@pytest.mark.parametrize("change", [changed_layer, changed_agent])
def test_content_change_changes_fingerprint(change):
    changed = copy.deepcopy(CONFIG)
    change(changed)
    assert fingerprint(changed) != fingerprint(CONFIG)
