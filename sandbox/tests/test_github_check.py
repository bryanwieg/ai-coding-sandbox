"""The launch-time GitHub token check reports every outcome without failing,
and never puts the token on a command line."""

import os
import re
import shutil

import pytest

from conftest import SANDBOX, run

CHECK = SANDBOX / "image" / "sandbox-check-github"
STUB = SANDBOX / "tests" / "stubs" / "curl"
TOKEN = "ghp_test-secret"


@pytest.fixture
def check(exec_tmp):
    """Run the check with the curl stub answering STATUS; return its stderr."""
    shutil.copy(STUB, exec_tmp / "curl")
    log = exec_tmp / "log"

    def call(status, token=TOKEN):
        env = {
            k: v for k, v in os.environ.items() if k != "GITHUB_PERSONAL_ACCESS_TOKEN"
        }
        env |= {
            "PATH": f"{exec_tmp}:{env['PATH']}",
            "GITHUB_TEST_LOG": str(log),
            "GITHUB_TEST_STATUS": status,
        }
        if token:
            env["GITHUB_PERSONAL_ACCESS_TOKEN"] = token
        result = run([str(CHECK)], env=env)
        assert result.returncode == 0, result.stderr
        return result.stderr

    call.log = log
    return call


def test_without_token_names_variable_and_requests_nothing(check):
    assert "GITHUB_PERSONAL_ACCESS_TOKEN is not set" in check("200", token=None)
    assert not check.log.with_suffix(".args").exists()


def test_accepted_token_is_sent_on_stdin_only(check):
    assert "token accepted" in check("200")
    stdin = check.log.with_suffix(".stdin").read_text().splitlines()
    args = check.log.with_suffix(".args").read_text()
    assert f"Authorization: Bearer {TOKEN}" in stdin
    assert TOKEN not in args
    assert re.search(r"(^| )https://api\.github\.com/user$", args, re.MULTILINE)
    assert "--max-time 5" in args


def test_rejected_token(check):
    assert "GitHub rejected GITHUB_PERSONAL_ACCESS_TOKEN" in check("401")


def test_unreachable_github(check):
    assert "the token was not checked" in check("000")
