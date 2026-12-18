"""--image [TARGET=]REF: how pytest_configure maps the option to Dockerfile targets."""

from types import SimpleNamespace

import conftest


def test_image_option_maps_refs_to_dockerfile_targets(monkeypatch):
    images = {}
    monkeypatch.setattr(conftest, "IMAGES", images)
    config = SimpleNamespace(
        getoption=lambda name: ["registry/agent@sha256:aa", "session-proxy=registry/p:1"],
        addinivalue_line=lambda *args: None,
    )
    conftest.pytest_configure(config)
    assert images == {
        "agent": "registry/agent@sha256:aa",
        "session-proxy": "registry/p:1",
    }
