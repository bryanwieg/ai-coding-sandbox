"""ci-plan: the path map, the image input hash and the cleanup selection."""

import json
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
        ("sandbox/shell/sandbox.sh", "static=true host=true lifecycle=false image=false audit=true"),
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


def version(version_id, tags, updated="2020-01-01T00:00:00Z"):
    return {"id": version_id, "updated_at": updated, "metadata": {"container": {"tags": tags}}}


def test_stale_candidates_selects_only_old_candidate_only_versions():
    keep = "b" * 40
    versions = [
        version(1, ["candidate-" + "a" * 40 + "-init"]),
        version(2, ["candidate-" + "a" * 40 + "-init", "claude-latest"]),
        version(3, ["candidate-" + keep + "-agent"]),
        version(4, ["candidate-" + "a" * 40 + "-init"], updated="2999-01-01T00:00:00Z"),
        version(5, []),
        version(6, ["candidate-x"], updated="2020-01-01T00:00:00"),
        version(True, ["candidate-x"]),
        version("7", ["candidate-x"]),
        version(8, ["candidate-x"]),
    ]
    out = plan("stale-candidates", "--keep", keep, stdin=json.dumps(versions))
    assert out == ["1", "8"]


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
    assert both.stderr.startswith("rebase needed:")
    assert unreadable.returncode == 1
    assert unreadable.stderr.startswith("ci-plan: cannot read revision nope")
