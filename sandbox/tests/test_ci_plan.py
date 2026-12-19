"""ci-plan: the path map, the image input hash and the cleanup selection."""

import json
import os
import subprocess

import pytest

from conftest import SANDBOX, run

PLAN = str(SANDBOX / "bin" / "ci-plan")
ALL = "static=true host=true lifecycle=true image=true audit=true"


def plan(*args, stdin=None, cwd=None):
    result = run([PLAN, *args], input=stdin, cwd=cwd)
    assert result.returncode == 0, result.stderr
    return result.stdout.split()


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("sandbox/bin/check-sandbox", "static=true host=true lifecycle=false image=false audit=false"),
        ("sandbox/README.md", "static=true host=false lifecycle=false image=false audit=false"),
        ("install.sh", "static=true host=true lifecycle=false image=false audit=false"),
        ("sandbox/Dockerfile", "static=true host=true lifecycle=false image=true audit=true"),
        ("sandbox/lifecycle/run.sh", "static=true host=true lifecycle=true image=true audit=true"),
        ("sandbox/tests/test_go.py", "static=true host=true lifecycle=false image=true audit=false"),
        ("sandbox/shell/sandbox.sh", "static=true host=true lifecycle=false image=true audit=false"),
        ("sandbox/compose.session.yaml", "static=true host=true lifecycle=false image=true audit=true"),
        ("docs/notes.md", "static=false host=false lifecycle=false image=false audit=false"),
        (".github/workflows/release.yml", ALL),
        ("sandbox/bin/ci-plan", ALL),
        ("docs/a.md\nsandbox/bin/audit-sandbox\nsandbox/tests/test-lifecycle.sh", ALL),
    ],
)
def test_groups_follow_the_path_map(path, expected):
    assert plan("groups", stdin=f"{path}\n") == expected.split()


def commit(repo, files):
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "c"]):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def test_image_hash_follows_image_inputs_only(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    commit(repo, {
        "sandbox/Dockerfile": "FROM a\n",
        "sandbox/docker-bake.json": "{}\n",
        "sandbox/tests/conftest.py": "one\n",
        "sandbox/bin/tool": "one\n",
    })
    hashes = [plan("image-hash", "HEAD", cwd=repo)]
    for name in ("sandbox/tests/conftest.py", "sandbox/bin/tool", "sandbox/Dockerfile", "sandbox/docker-bake.json"):
        commit(repo, {name: "two\n"})
        hashes.append(plan("image-hash", "HEAD", cwd=repo))
    first, tests, tool, dockerfile, bake = (h[0] for h in hashes)
    assert tests == first
    assert tool == first
    assert dockerfile != first
    assert bake not in (first, dockerfile)


def digest(number):
    return f"sha256:{number:064x}"


def version(version_id, tags, updated="2020-01-01T00:00:00Z"):
    return {
        "id": version_id, "name": digest(version_id) if type(version_id) is int else "",
        "updated_at": updated, "metadata": {"container": {"tags": tags}},
    }


def stale_versions(folder, versions, children, *args):
    """Runs stale-versions with a docker that serves each kept index's children."""
    manifests = {f"image@{digest(parent)}": {"manifests": [{"digest": digest(c)} for c in kids]}
                 for parent, kids in children.items()}
    (folder / "manifests.json").write_text(json.dumps(manifests))
    docker = folder / "docker"
    docker.write_text(
        "#!/usr/bin/env python3\nimport json, pathlib, sys\n"
        "manifests = json.loads((pathlib.Path(__file__).parent / 'manifests.json').read_text())\n"
        "assert sys.argv[1:5] == ['buildx', 'imagetools', 'inspect', '--raw']\n"
        "print(json.dumps(manifests[sys.argv[5]]))\n"
    )
    docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"}
    return run([PLAN, "stale-versions", "image", *args], input=json.dumps(versions), env=env)


def test_stale_versions_keeps_what_current_images_need(exec_tmp):
    keep, other, new = "b" * 40, "a" * 40, "2999-01-01T00:00:00Z"
    versions = [
        version(1, ["agent-latest", "agent-2020.01.01", f"candidate-{other}-agent"]),
        version(2, []),  # listed by 1
        version(3, [f"sha256-{1:064x}"]),  # the attestation of 1
        version(4, []),  # listed by 3
        version(5, ["buildcache-agent"]),
        version(6, [f"candidate-{keep}-proxy"]),
        version(7, ["init-latest", "tools-latest"]),
        version(8, [f"candidate-{other}-proxy"], updated=new),
        version(9, [], updated=new),
        # Stale: listed oldest first after the tagged ones.
        version(10, [], updated="2020-01-03T00:00:00Z"),
        version(11, [], updated="2020-01-02T00:00:00Z"),
        version(12, ["agent-2020.01.01", f"candidate-{other}-agent"], updated="2020-01-05T00:00:00Z"),
        version(13, ["latest", "claude-latest", "buildcache-claude", "sha-" + other], updated="2020-01-04T00:00:00Z"),
        version(14, [f"sha256-{12:064x}"], updated="2020-01-06T00:00:00Z"),
        # Malformed: never selected.
        version(15, ["agent-1"], updated="2020-01-01T00:00:00"),
        version(True, ["agent-1"]),
        version("16", ["agent-1"]),
        {"id": 17, "name": "agent", "updated_at": "2020-01-01T00:00:00Z", "metadata": {"container": {"tags": []}}},
    ]
    children = {1: [2], 3: [4], 5: [], 6: [], 7: [], 8: []}
    result = stale_versions(exec_tmp, versions, children, "--keep", keep)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["13", "12", "14", "11", "10"]


def test_stale_versions_selects_nothing_when_a_kept_manifest_is_unreadable(exec_tmp):
    versions = [version(1, ["agent-latest"]), version(2, [])]
    result = stale_versions(exec_tmp, versions, {})
    assert (result.returncode, result.stdout) == (1, "")
    assert "cannot read the manifest of image@" in result.stderr


def test_needs_rebase_exit_status_tells_rebase_from_error(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    commit(repo, {"sandbox/Dockerfile": "a\n", "sandbox/docker-bake.json": "{}\n"})
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "switch", "-qc", "side"], cwd=repo, check=True)
    commit(repo, {"docs/note": "x\n"})
    subprocess.run([*git, "switch", "-q", "main"], cwd=repo, check=True)
    commit(repo, {"sandbox/Dockerfile": "b\n"})
    one_side = run([PLAN, "needs-rebase", "side", "main"], cwd=repo)
    subprocess.run([*git, "switch", "-q", "side"], cwd=repo, check=True)
    commit(repo, {"sandbox/docker-bake.json": "{\"a\": 1}\n"})
    both = run([PLAN, "needs-rebase", "side", "main"], cwd=repo)
    unreadable = run([PLAN, "needs-rebase", "nope", "main"], cwd=repo)
    assert one_side.returncode == 0
    assert both.returncode == 3
    assert unreadable.returncode == 1
