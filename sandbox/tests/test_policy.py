"""Endpoint port validation and entry canonicalization for the https, http
and ssh sections, without Docker."""

import pytest

from conftest import SANDBOX, run

HELPER = SANDBOX / "image" / "sandbox-policy"


@pytest.fixture
def policy(tmp_path):
    """Write TEXT as the policy file and return a runner for helper commands."""
    path = tmp_path / "policy.yaml"

    def helper(command, text, kind=None):
        path.write_text(text)
        args = [str(HELPER), command, *([kind] if kind else []), str(path)]
        return run(args)

    def accepted(text, kind="project"):
        return helper("check", text, kind).returncode == 0

    def additions(text):
        result = helper("additions", text)
        assert result.returncode == 0, result.stderr
        return result.stdout.splitlines()

    helper.accepted, helper.additions = accepted, additions
    return helper


BARE_SSH = "ssh:\n  - Server.Example\n"


def test_ssh_host_hashes_canonically(policy):
    expected = ["ssh server.example"]
    assert policy.additions(BARE_SSH) == expected
    assert policy.additions("ssh:\n  - server.example:22\n  - SERVER.EXAMPLE\n") == expected


@pytest.mark.parametrize("port", ["2222", "65535"])
def test_ssh_custom_port_is_accepted_and_approved(policy, port):
    text = f"https:\n  - base.example\nssh:\n  - Server.Example:{port}\n  - 192.0.2.1:{port}\n"
    assert policy.accepted(text, "project")
    assert policy.accepted(text, "base")
    added = policy.additions(text)
    assert f"ssh server.example:{port}" in added
    assert f"ssh 192.0.2.1:{port}" in added
    assert added != policy.additions(BARE_SSH)


def test_ssh_ports_are_distinct_approvals(policy):
    assert policy.additions("ssh:\n  - server.example:2222\n") != policy.additions(
        "ssh:\n  - server.example:2223\n"
    )


@pytest.mark.parametrize(
    "endpoint",
    [
        "server.example:0",
        "server.example:65536",
        "server.example:999999999999999999999",
        "server.example:abc",
        ":2222",
    ],
)
def test_invalid_ssh_endpoint_is_refused(policy, endpoint):
    text = f"ssh:\n  - {endpoint}\n"
    assert not policy.accepted(text)
    assert policy("additions", text).returncode != 0


@pytest.mark.parametrize(("section", "default"), [("https", "443"), ("http", "80")])
def test_default_port_hashes_as_bare_host(policy, section, default):
    assert policy.additions(f"{section}:\n  - Web.Example\n") == policy.additions(
        f"{section}:\n  - web.example:{default}\n"
    )


def test_https_takes_ports_and_wildcards(policy):
    text = "https:\n  - .Web.Example:8443\n  - 192.0.2.1:1\n"
    assert policy.accepted(text)
    added = policy.additions(text)
    assert "https .web.example:8443" in added
    assert "https 192.0.2.1:1" in added
    assert not policy.accepted("https:\n  - web.example:0\n")


def test_sections_with_same_endpoint_are_distinct(policy):
    assert policy.additions("https:\n  - web.example:8080\n") != policy.additions(
        "http:\n  - web.example:8080\n"
    )


def test_retired_http_8888_is_refused(policy):
    result = policy("check", "http_8888:\n  - web.example\n", "project")
    assert result.returncode != 0
    assert "http_8888 is retired" in result.stderr


def test_unrestricted_out_and_its_old_name_approve_alike(policy):
    assert policy.accepted("unrestricted_out: true\n")
    assert policy.additions("unrestricted_out: true\n") == [
        "unrestricted all-destinations"
    ]
    assert policy.additions("unrestricted: true\n") == policy.additions(
        "unrestricted_out: true\n"
    )


def test_base_policy_refuses_unrestricted(policy):
    assert not policy.accepted("https:\n  - base.example\nunrestricted: true\n", "base")


def test_unrestricted_changes_the_approval_only_when_true(policy):
    listed = policy.additions("https:\n  - web.example\n")
    assert policy.additions("https:\n  - web.example\nunrestricted: false\n") == listed
    assert policy.additions("https:\n  - web.example\nunrestricted: true\n") != listed


def test_unrestricted_ends_the_preceding_section(policy):
    assert not policy.accepted(
        "https:\n  - web.example\nunrestricted: true\n  - other.example\n"
    )


def test_unrestricted_takes_only_true_or_false(policy):
    assert not policy.accepted("unrestricted: yes\n")
