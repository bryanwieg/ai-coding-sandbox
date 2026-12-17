"""The session startup hooks in the agent base image, with stubbed agent,
GitHub and ssh-add commands: .sandbox/env and SSH key refusals; egress policy
and SSH warnings; logins only when signed out, and only prompting with a
terminal; the scratchpad and its cleanup; the /cache cleanup."""

import os
import subprocess

import pytest

from conftest import SANDBOX, docker, docker_args, run, write_stub
from lifecycle import Lifecycle, build

pytestmark = [
    pytest.mark.docker,
    pytest.mark.timeout(300),
    pytest.mark.usefixtures("owner_keeping_daemon"),
]

IMAGE = "ai-coding-sandbox-base:test"
POLICY = SANDBOX / "image" / "sandbox-policy"
STUBS = {
    "ssh-add": 'exit "${STUB_SSH:-0}"\n',
    "gh": 'case "$1 $2" in "auth status") exit "${STUB_GH:-0}" ;;'
    ' "auth login") echo LOGIN-GITHUB ;; esac\n',
    "agent-auth": 'case "$1" in status) exit "${STUB_AGENT:-0}" ;;'
    " login) echo LOGIN-AGENT ;; esac\n",
}


@pytest.fixture(scope="module")
def broker(label, run_id):
    """A broker whose session an agent of the base image holds open."""
    built = docker(
        "build --quiet --target base --tag {tag} {context}", tag=IMAGE, context=SANDBOX
    )
    assert built.returncode == 0, built.stderr
    build()
    held = Lifecycle(f"{run_id}-init", label)
    held.start()
    held.hold(IMAGE)
    return held


class Session:
    """A project below a reference root, its trust folder and the stubs, for
    running one startup hook at a time."""

    def __init__(self, folder, broker, label):
        self.folder = folder
        self.broker = broker
        self.label = label
        self.reference = folder / "reference"
        self.project = self.reference / "src" / "demo"
        self.sandbox = self.project / ".sandbox"
        self.trust = folder / "trust"
        self.stubs = folder / "stubs"
        self.scratch = self.project / ".ai-scratchpad"
        self.cache = folder / "cache"
        for path in (self.sandbox, self.trust, self.stubs, self.cache, folder / "keys"):
            path.mkdir(parents=True)
        (self.sandbox / "env").touch(mode=0o600)
        for name, body in STUBS.items():
            write_stub(self.stubs, name, body)

    def hook(self, name, *options):
        """Run init hook NAME in a session container; OPTIONS are extra docker
        run options. Returns its status and combined output."""
        args = docker_args(
            "run --rm --label {label} --user {user} {mount} -v {reference} -v {project}"
            " -v {sandbox} -w /workspace/demo -v {trust} -v {stubs} -v {auth}"
            " -e SANDBOX_AGENT=codex -e PATH=/stubs:/usr/local/bin:/usr/bin:/bin"
            " -e SANDBOX_SESSION=1 -e SANDBOX_REFERENCE={reference_root}"
            " -e HOST_PWD={project_root} -e SANDBOX_SSH_KEY_DIR={keys}"
            " {options} {image} {hook}",
            label=self.label,
            user=f"{os.getuid()}:{os.getgid()}",
            mount=self.broker.mount("agents"),
            reference=f"{self.reference}:/reference:ro",
            project=f"{self.project}:/workspace/demo",
            sandbox=f"{self.sandbox}:/workspace/demo/.sandbox:ro",
            trust=f"{self.trust}:/run/sandbox-trust:ro",
            stubs=f"{self.stubs}:/stubs:ro",
            auth=f"{self.stubs / 'agent-auth'}:/usr/local/libexec/sandbox/codex/auth:ro",
            reference_root=self.reference,
            project_root=self.project,
            keys=self.folder / "keys",
            options=list(options),
            image=IMAGE,
            hook=f"/usr/local/libexec/sandbox/init.d/{name}",
        )
        result = run(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        return result.returncode, result.stdout.replace("\r", "")

    def policy(self, text):
        (self.sandbox / "egress-policy.yaml").write_text(text)

    def approve(self):
        """Record the current egress policy's hash as approved."""
        trust_id = run([str(POLICY), "trust-id", str(self.project)]).stdout.strip()
        hashed = run([str(POLICY), "hash", str(self.sandbox / "egress-policy.yaml")])
        assert trust_id and hashed.returncode == 0, hashed.stderr
        (self.trust / f"{trust_id}.sha256").write_text(hashed.stdout)

    def days(self):
        return (self.scratch / ".session-days").read_text().splitlines()


@pytest.fixture
def session(exec_tmp, broker, label):
    return Session(exec_tmp, broker, label)


def touch(path, day):
    """Set PATH's times to the start of DAY (YYYY-MM-DD)."""
    assert run(["touch", "-d", day, str(path)]).returncode == 0


def check(session, hook, status, expected, *options):
    """HOOK exits with STATUS and its output contains EXPECTED ('' = none)."""
    result = session.hook(hook, *options)
    assert result[0] == status, result
    if expected:
        assert expected in result[1], result
    else:
        assert result[1] == "", result


def test_a_correct_session_passes_silently(session):
    check(session, "00-session", 0, "")


def test_the_image_outside_a_session_skips_the_checks(session):
    check(session, "00-session", 0, "", "-e", "SANDBOX_SESSION=")


def test_an_env_readable_by_others_is_refused(session):
    (session.sandbox / "env").chmod(0o644)
    check(session, "00-session", 1, "chmod 600 .sandbox/env")


def test_a_missing_env_is_refused(session):
    (session.sandbox / "env").unlink()
    check(session, "00-session", 1, "missing or not a regular file")


def test_an_agent_env_readable_by_others_is_refused(session):
    (session.sandbox / "agent.env").touch(mode=0o644)
    (session.sandbox / "agent.env").chmod(0o644)
    check(session, "00-session", 1, "chmod 600 .sandbox/agent.env")


def test_an_agent_env_symlink_is_refused(session):
    (session.sandbox / "agent.env").symlink_to("env")
    check(session, "00-session", 1, "not a regular file")


@pytest.mark.parametrize("where", ["reference", "project"])
def test_an_ssh_key_folder_inside_the_workspace_is_refused(session, where):
    options = {
        "reference": ["-e", f"SANDBOX_SSH_KEY_DIR={session.reference}/keys"],
        "project": [
            "-e",
            "SANDBOX_REFERENCE=",
            "-e",
            f"SANDBOX_SSH_KEY_DIR={session.project}/keys",
        ],
    }[where]
    check(session, "00-session", 1, "inside the project or reference root", *options)


def test_private_keys_in_the_workspace_ssh_keys_folder_are_refused(session):
    keys = session.reference / "ssh-keys"
    keys.mkdir()
    for name in (".gitkeep", "id_ed25519.pub", "id_ed25519"):
        (keys / name).touch()
    status, output = session.hook("00-session")
    assert status == 1, output
    assert any(
        line.endswith("could read: id_ed25519 ") for line in output.splitlines()
    ), output


@pytest.mark.parametrize(
    ("policy", "approved", "expected"),
    [
        ("https:\n  - extra.example\n", False, "not approved"),
        ("https:\n  - extra.example\n", True, ""),
        ("unrestricted_out: true\n", True, "is unrestricted"),
    ],
    ids=["unapproved", "approved", "unrestricted"],
)
def test_the_egress_policy_warnings(session, policy, approved, expected):
    session.policy(policy)
    if approved:
        session.approve()
    check(session, "00-session", 0, expected)


def test_an_invalid_egress_policy_warns(session):
    session.policy("unrestricted_out: true\n")
    session.approve()
    session.policy("unrestricted_out: true\nbogus\n")
    check(session, "00-session", 0, "is invalid")


def test_ssh_without_unlocked_keys_warns(session):
    check(
        session,
        "00-session",
        0,
        "run --rm ssh-unlock",
        "-e",
        "SANDBOX_PROFILES=claude,ssh",
        "-e",
        "STUB_SSH=1",
    )


def test_without_a_terminal_logins_are_only_named(session):
    check(
        session,
        "01-login",
        0,
        "sandbox-auth login",
        "-e",
        "STUB_AGENT=1",
        "-e",
        "STUB_GH=1",
    )


@pytest.mark.parametrize(
    ("signed_out", "logins"),
    [
        (["STUB_AGENT=1", "STUB_GH=1"], {"LOGIN-AGENT", "LOGIN-GITHUB"}),
        (["STUB_GH=1"], {"LOGIN-GITHUB"}),
    ],
    ids=["both", "github"],
)
def test_with_a_terminal_only_signed_out_logins_start(session, signed_out, logins):
    options = [option for name in signed_out for option in ("-e", name)]
    _, output = session.hook("01-login", "-t", *options)
    assert {
        name for name in ("LOGIN-AGENT", "LOGIN-GITHUB") if name in output
    } == logins, output


def test_the_scratchpad_is_created_and_records_session_days(session):
    check(session, "07-scratchpad", 0, "")
    assert (session.scratch / ".gitignore").read_text().strip() == "*"
    assert len(session.days()) == 1
    check(session, "07-scratchpad", 0, "")
    assert len(session.days()) == 1


def test_time_away_does_not_age_the_notes(session):
    session.scratch.mkdir()
    (session.scratch / ".session-days").write_text("2020-01-01\n2020-06-01\n")
    ancient = session.scratch / "ancient"
    ancient.touch()
    touch(ancient, "2019-01-01")
    check(session, "07-scratchpad", 0, "")
    assert ancient.exists()


@pytest.fixture
def aged_scratchpad(session):
    """A scratchpad with six earlier session days, entries older than the
    first, and one entry newer."""
    scratch = session.scratch
    for folder in ("old-dir", "plans/old-plan", "todo"):
        (scratch / folder).mkdir(parents=True)
    (scratch / ".gitignore").write_text("*\n")
    (scratch / ".session-days").write_text(
        "".join(f"2020-01-0{day}\n" for day in range(1, 7))
    )
    old = [
        "ancient",
        "old-dir/note",
        ".gitignore",
        "plans/old-plan/phase.md",
        "todo.md",
        "todo/old-list",
    ]
    for name in old:
        (scratch / name).touch()
        touch(scratch / name, "2019-12-01")
    (scratch / "recent").touch()
    touch(scratch / "recent", "2020-01-05")
    return scratch


@pytest.mark.parametrize(
    "options",
    [["-e", "SANDBOX_SESSION="], ["-e", "SANDBOX_SCRATCHPAD_DAYS=off"]],
    ids=["outside-a-session", "cleanup-off"],
)
def test_old_entries_stay_without_cleanup(session, aged_scratchpad, options):
    check(session, "07-scratchpad", 0, "", *options)
    assert (aged_scratchpad / "ancient").exists()


def test_entries_untouched_for_seven_session_days_go(session, aged_scratchpad):
    # Today makes the seventh session day: the oldest, 2020-01-01, is the cutoff.
    check(session, "07-scratchpad", 0, "")
    for gone in ("ancient", "old-dir"):
        assert not (aged_scratchpad / gone).exists(), gone
    # Newer entries, plans, to-do lists and bookkeeping stay.
    for kept in (
        "recent",
        ".gitignore",
        "plans/old-plan/phase.md",
        "todo.md",
        "todo/old-list",
    ):
        assert (aged_scratchpad / kept).exists(), kept
    assert len(session.days()) == 7


def test_a_linked_scratchpad_is_left_alone(session):
    outside = session.folder / "outside"
    outside.mkdir()
    (outside / "keep").touch()
    touch(outside / "keep", "2019-01-01")
    session.scratch.symlink_to(outside)
    check(session, "07-scratchpad", 0, "not a plain folder")
    assert (outside / "keep").exists()
    assert not (outside / ".session-days").exists()


def cache_hook(session, status, expected, *options):
    """Run 08-cache with the session's cache folder as /cache."""
    check(
        session, "08-cache", status, expected, "-v", f"{session.cache}:/cache", *options
    )


def entry(base, name, day, kib=1):
    """Create file NAME of KIB KiB below BASE, it and its folders below BASE
    dated DAY."""
    path = base / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * kib * 1024)
    for item in (path, *path.parents):
        if item == base:
            break
        touch(item, day)


@pytest.fixture
def aged_cache(session):
    """Six earlier session days; cache entries older than the first, a
    folder with one newer file, a link to a folder outside, and one newer
    entry."""
    session.scratch.mkdir()
    (session.scratch / ".session-days").write_text(
        "".join(f"2020-01-0{day}\n" for day in range(1, 7))
    )
    cache = session.cache
    for name in ("old-venv/bin/python", "old-file", "go/pkg/mod/x", "vscode/server/y"):
        entry(cache, name, "2019-12-01")
    entry(cache, "used/old", "2019-12-01")
    entry(cache, "used/deep/new", "2020-01-05")
    entry(cache, "recent", "2020-01-05")
    outside = session.folder / "outside"
    entry(outside, "keep", "2019-12-01")
    (cache / "link").symlink_to(outside)
    os.utime(cache / "link", (0, 0), follow_symlinks=False)
    return cache


@pytest.mark.parametrize(
    "options",
    [["-e", "SANDBOX_SESSION="], ["-e", "SANDBOX_SCRATCHPAD_DAYS=off"]],
    ids=["outside-a-session", "cleanup-off"],
)
def test_old_cache_entries_stay_without_cleanup(session, aged_cache, options):
    cache_hook(session, 0, "", *options)
    assert (aged_cache / "old-venv").exists()


def test_cache_entries_age_out_with_the_scratchpad(session, aged_cache):
    # Today, recorded by 07-scratchpad, makes the seventh session day.
    check(session, "07-scratchpad", 0, "")
    cache_hook(session, 0, "")
    for gone in ("old-venv", "old-file", "link"):
        assert not os.path.lexists(aged_cache / gone), gone
    # The image's caches, entries with a newer file anywhere, and a link's
    # target stay.
    for kept in ("go/pkg/mod/x", "vscode/server/y", "used/old", "recent"):
        assert (aged_cache / kept).exists(), kept
    assert (session.folder / "outside" / "keep").exists()


def test_the_cap_removes_the_oldest_entries_first(session):
    entry(session.cache, "oldest/a", "2020-01-01", 400)
    entry(session.cache, "older", "2020-01-02", 400)
    entry(session.cache, "newer/b", "2020-01-03", 400)
    entry(session.cache, "go/c", "2019-01-01", 400)
    cache_hook(
        session, 0, "oldest first: oldest, older", "-e", "SANDBOX_CACHE_MAX_MB=1"
    )
    assert not (session.cache / "oldest").exists()
    assert not (session.cache / "older").exists()
    assert (session.cache / "newer/b").exists()
    assert (session.cache / "go/c").exists()


def test_the_image_caches_over_the_cap_warn(session):
    entry(session.cache, "go/c", "2020-01-01", 1200)
    cache_hook(
        session, 0, "over SANDBOX_CACHE_MAX_MB=1", "-e", "SANDBOX_CACHE_MAX_MB=1"
    )
    assert (session.cache / "go/c").exists()


def test_an_invalid_cap_warns_and_removes_nothing(session):
    entry(session.cache, "big", "2020-01-01", 1200)
    cache_hook(session, 0, "no cap applied", "-e", "SANDBOX_CACHE_MAX_MB=lots")
    assert (session.cache / "big").exists()
