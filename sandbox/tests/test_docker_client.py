"""The Docker client startup hook: without DOCKER_CONFIG it writes nothing;
with it, the client configuration passes the egress proxy to the daemon's
builds and containers for HTTPS only, and passes no proxy when the daemon has
direct egress."""

import json
import os

from conftest import SANDBOX, run

HOOK = SANDBOX / "image" / "init.d" / "05-docker-client"
PROXY = "http://egress-proxy:3128"


def start(cwd, **env):
    base = {k: v for k, v in os.environ.items() if k != "DOCKER_CONFIG"}
    result = run(["sh", str(HOOK)], cwd=cwd, env=base | {"HTTPS_PROXY": PROXY} | env)
    assert result.returncode == 0, result.stderr


def test_without_docker_config_writes_nothing(tmp_path):
    start(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_proxied_config_passes_https_proxy(tmp_path):
    start(tmp_path, DOCKER_CONFIG=str(tmp_path / "proxied"))
    config = json.loads((tmp_path / "proxied" / "config.json").read_text())
    assert config == {
        "proxies": {"default": {"httpsProxy": PROXY, "noProxy": "localhost,127.0.0.1"}}
    }


def test_direct_egress_passes_no_proxy(tmp_path):
    start(
        tmp_path, DOCKER_CONFIG=str(tmp_path / "direct"), SANDBOX_DAEMON_EGRESS="direct"
    )
    assert json.loads((tmp_path / "direct" / "config.json").read_text()) == {}
