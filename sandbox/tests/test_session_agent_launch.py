"""Both agent launchers, in the real agent image with stub CLIs that print
their arguments: sessions (SANDBOX_SESSION=1) receive the sandbox guide and
rules, and the image run on its own launches the agent without them.
sandbox-start sets up both agents and runs the launcher SANDBOX_AGENT names;
both agents share one plugin config folder, also when one runs the other. The
real Codex CLI is also checked to send the rules to a mock model server."""

import json
import os

import pytest

from conftest import docker, write_stub

pytestmark = [pytest.mark.docker, pytest.mark.timeout(300)]

USER = f"{os.getuid()}:{os.getgid()}"
RULES = "/usr/local/share/sandbox/session-instructions.md"
STUB_PATH = "PATH=/stubs:/usr/local/bin:/usr/bin:/bin"
# Seeds a Codex login, so its setup syncs plugins through the recording stub
# and writes the manifest hash, which shows the setup ran; then runs
# sandbox-start and prints the recorded calls.
SANDBOX_START = """mkdir /tmp/codex && touch /tmp/codex/auth.json
sandbox-start --probe >/dev/null 2>&1; cat /tmp/calls; ls /tmp
[ ! -f /tmp/codex/plugins.manifest.sha256 ] || echo codex-setup"""
# A mock model server that records the requests it gets.
MOCK = """import http.server
class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        with open("/tmp/requests.jsonl", "ab") as requests:
            requests.write(body.replace(b"\\n", b" ") + b"\\n")
        self.send_response(400)
        self.end_headers()
    def log_message(self, *arguments):
        pass
http.server.HTTPServer(("127.0.0.1", 8765), Handler).serve_forever()
"""
PROVIDER = (
    'model_providers.mock={name="mock",base_url="http://127.0.0.1:8765/v1",wire_api="responses",'
    'env_key="MOCK_KEY",request_max_retries=0,stream_max_retries=0}'
)
# One exec turn against the mock; prints the first request.
CODEX_REQUEST = f"""mkdir -p /tmp/codex-home
cp /test/hooks.json /test/hook.sh /tmp/codex-home/
python3 /test/mock.py &
sleep 1
timeout 60 /usr/local/libexec/sandbox/codex/agent exec --skip-git-repo-check \\
    -c model_provider=mock -c model=gpt-mock -c '{PROVIDER}' hello >/dev/null 2>&1
head -n 1 /tmp/requests.jsonl"""
# A SessionStart hook in the Codex home that nobody has trusted.
HOOK = """echo '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"SANDBOX-HOOK-RAN"}}'\n"""
HOOKS = {
    "hooks": {
        "SessionStart": [
            {"hooks": [{"type": "command", "command": "sh /tmp/codex-home/hook.sh"}]}
        ]
    }
}


@pytest.fixture(scope="module")
def stubs(exec_tmp_factory):
    """Stub CLIs: print-args prints its arguments, record appends its name and
    arguments to /tmp/calls, and opt-AGENT stands in for AGENT's CLI under
    /opt, printing XDG_CONFIG_HOME."""
    folder = exec_tmp_factory()
    write_stub(
        folder,
        "print-args",
        'for argument in "$@"; do printf \'%s\\n\' "$argument"; done\n',
    )
    write_stub(
        folder, "record", 'printf \'%s %s\\n\' "$(basename "$0")" "$*" >> /tmp/calls\n'
    )
    for agent in ("claude", "codex"):
        bin_dir = folder / f"opt-{agent}" / "node_modules" / ".bin"
        bin_dir.mkdir(parents=True)
        write_stub(bin_dir, agent, 'printf "%s\\n" "$XDG_CONFIG_HOME"\n')
    return folder


def launch(image, stubs, agent, options=()):
    """The arguments AGENT's launcher gives its CLI, one per line."""
    return docker(
        "run --rm --user {user} -v {stub}:/stubs/{agent}:ro -e {path} {options}"
        " --entrypoint /usr/local/libexec/sandbox/{agent}/agent {image}",
        user=USER,
        stub=stubs / "print-args",
        agent=agent,
        path=STUB_PATH,
        options=list(options),
        image=image,
    ).stdout


def test_the_image_combines_the_guide_and_rules(agent_image):
    # The loaded file is the guide followed by the rules, both whole; the
    # image also carries the base policy.
    result = docker(
        "run --rm --entrypoint sh {image} -c {script}",
        image=agent_image,
        script="cd /usr/local/share/sandbox && { cat session-guide.md; echo; cat session-rules.md; } |"
        " cmp -s - session-instructions.md && test -r base-policy.yaml",
    )
    assert result.returncode == 0, result.stdout + result.stderr


def start_calls(image, stubs, agent, options=()):
    """The calls sandbox-start makes with recording stubs for both CLIs,
    the files it leaves in /tmp, and codex-setup when
    Codex's setup ran."""
    record = stubs / "record"
    return docker(
        "run --rm --network none --read-only --tmpfs /tmp:mode=1777 --user {user}"
        " -v {record}:/stubs/claude:ro -v {record}:/stubs/codex:ro"
        " -e {path} -e SANDBOX_AGENT={agent} -e CLAUDE_CONFIG_DIR=/tmp/claude -e CODEX_HOME=/tmp/codex"
        " {options} --entrypoint sh {image} -c {script}",
        user=USER,
        record=record,
        path=STUB_PATH,
        agent=agent,
        options=list(options),
        image=image,
        script=SANDBOX_START,
    ).stdout.splitlines()


@pytest.mark.parametrize(("agent", "other"), [("claude", "codex"), ("codex", "claude")])
def test_sandbox_start_sets_up_both_agents_and_launches_one(
    agent_image, stubs, agent, other
):
    # The other agent is set up but never launched. Claude's setup leaves
    # its state folder.
    calls = start_calls(agent_image, stubs, agent)
    assert any(
        line.split()[0] == agent and line.endswith(" --probe") for line in calls
    ), calls
    assert not any(
        line.startswith(f"{other} ") and line.endswith(" --probe") for line in calls
    ), calls
    assert "claude" in calls, calls
    assert "codex-setup" in calls, calls


def test_ai_codex_off_skips_codex_setup(agent_image, stubs):
    calls = start_calls(agent_image, stubs, "claude", ["-e", "AI_CODEX=off"])
    assert any(
        line.startswith("claude ") and line.endswith(" --probe") for line in calls
    ), calls
    assert "claude" in calls, calls
    assert "codex-setup" not in calls, calls


@pytest.mark.parametrize(
    ("started", "cli"),
    [
        ("claude", "claude"),
        ("claude", "codex"),
        ("codex", "codex"),
        ("codex", "claude"),
    ],
)
def test_both_agents_share_one_plugin_config_folder(agent_image, stubs, started, cli):
    # Through the entrypoint, also when the other agent runs the CLI.
    result = docker(
        "run --rm --network none --user {user} -v {claude}:/opt/claude:ro -v {codex}:/opt/codex:ro"
        " -e SANDBOX_AGENT={started} -e CLAUDE_CONFIG_DIR=/s/claude -e CODEX_HOME=/s/codex {image} {cli}",
        user=USER,
        claude=stubs / "opt-claude",
        codex=stubs / "opt-codex",
        started=started,
        image=agent_image,
        cli=cli,
    )
    assert result.stdout == "/s/claude/xdg\n"


def test_claude_sessions_get_the_guide_and_rules(agent_image, stubs):
    arguments = launch(
        agent_image, stubs, "claude", ["-e", "SANDBOX_SESSION=1"]
    ).splitlines()
    assert "--append-system-prompt-file" in arguments
    assert RULES in arguments


def test_claude_outside_a_session_launches_without_the_rules(agent_image, stubs):
    assert launch(agent_image, stubs, "claude") == "--dangerously-skip-permissions\n"


def test_the_codex_value_carries_the_whole_rules_file(agent_image, stubs):
    rules = docker(
        "run --rm --entrypoint cat {image} {rules}", image=agent_image, rules=RULES
    ).stdout
    arguments = launch(
        agent_image, stubs, "codex", ["-e", "SANDBOX_SESSION=1"]
    ).splitlines()
    values = [
        argument.removeprefix("developer_instructions=") for argument in arguments
    ]
    values = [
        value
        for value, argument in zip(values, arguments, strict=True)
        if value != argument
    ]
    # The value is the whole file as one TOML basic string, which JSON reads
    # as a single-line string.
    assert len(values) == 1
    assert json.loads(values[0]) == rules


def test_codex_outside_a_session_launches_without_the_rules(agent_image, stubs):
    arguments = launch(agent_image, stubs, "codex").split()
    assert arguments == [
        "-a",
        "never",
        "--sandbox",
        "danger-full-access",
        "--dangerously-bypass-hook-trust",
    ]


def test_codex_sends_the_rules_and_runs_untrusted_hooks(agent_image, exec_tmp):
    # Unknown config keys are ignored silently, so a renamed key would drop
    # the rules without an error. A local mock model server, without network
    # or sign-in, records the first request. The launcher skips hook trust
    # review, so the untrusted hook's context must reach the model.
    (exec_tmp / "mock.py").write_text(MOCK)
    (exec_tmp / "hook.sh").write_text(HOOK)
    (exec_tmp / "hooks.json").write_text(json.dumps(HOOKS))
    mounts = [
        argument
        for name in ("mock.py", "hooks.json", "hook.sh")
        for argument in ("-v", f"{exec_tmp / name}:/test/{name}:ro")
    ]
    result = docker(
        "run --rm --network none --read-only --tmpfs /tmp:mode=1777 --user {user} {mounts}"
        " -e CODEX_HOME=/tmp/codex-home -e MOCK_KEY=unused -e SANDBOX_SESSION=1"
        " --entrypoint sh {image} -c {script}",
        user=USER,
        mounts=mounts,
        image=agent_image,
        script=CODEX_REQUEST,
    )
    assert result.stdout.strip(), "no request reached the mock model server"
    request = result.stdout
    assert "SANDBOX-HOOK-RAN" in request, "Codex did not run an untrusted hook"
    rules = docker(
        "run --rm --entrypoint cat {image} {rules}", image=agent_image, rules=RULES
    ).stdout.strip()
    developer = [
        "".join(part.get("text", "") for part in item.get("content", []))
        for item in json.loads(request).get("input", [])
        if item.get("role") == "developer"
    ]
    assert any(rules in text for text in developer), "the rules are not developer input"


def codex_reports(image, folder, user_config, *options, line="sandbox"):
    """The value codex exec reports on LINE of its header (its sandbox, or
    its approval policy), with or without a user config that sets read-only;
    codex exec prints the header before calling the model, offline, then
    retries the model until it is killed, so the script stops it as soon as
    the header's sandbox line is there. Signed out, Codex exits before the
    report, so a placeholder API key stands in for a sign-in; it never
    reaches a server."""
    seed = folder / "codex-user"
    seed.mkdir(exist_ok=True)
    (seed / "config.toml").write_text('sandbox_mode = "read-only"\n')
    script = """mkdir -p /tmp/codex
    [ "$USER_CONFIG" = no ] || cp /seed/config.toml /tmp/codex/
    CODEX_HOME=/tmp/codex CODEX_API_KEY=placeholder codex exec --skip-git-repo-check "$@" hello </dev/null >/tmp/codex.out 2>&1 &
    for _ in $(seq 300); do
        if grep -q "^sandbox: " /tmp/codex.out || ! kill -0 $! 2>/dev/null; then break; fi
        sleep 0.1
    done
    kill $! 2>/dev/null || :
    sed -n "s/^$LINE: \\([a-z-]*\\).*/\\1/p" /tmp/codex.out | head -n 1"""
    return docker(
        "run --rm --network none --read-only --tmpfs /tmp:mode=1777 --user {user} -w /tmp -v {seed}:/seed:ro"
        " -e USER_CONFIG={user_config} -e LINE={line} --entrypoint sh {image} -c {script} sh {options}",
        user=USER,
        seed=seed,
        user_config=user_config,
        line=line,
        image=image,
        script=script,
        options=list(options),
    ).stdout.strip()


def test_codex_defaults_to_danger_full_access(agent_image, exec_tmp):
    # Codex's bubblewrap sandbox cannot start in the container, so the image
    # makes danger-full-access the default for every Codex run, through the
    # builder variable and the system config. The system config is an
    # undocumented layer: this fails if a Codex update stops reading it.
    assert codex_reports(agent_image, exec_tmp, "no") == "danger-full-access"


def test_plain_codex_exec_never_asks_for_approval(agent_image, exec_tmp):
    # The launcher passes -a never; a codex exec that another agent runs gets
    # the same from the system config, since it has no one to ask.
    assert codex_reports(agent_image, exec_tmp, "no", line="approval") == "never"


def test_the_user_config_and_flag_still_override_the_default(agent_image, exec_tmp):
    assert codex_reports(agent_image, exec_tmp, "yes") == "read-only"
    assert (
        codex_reports(agent_image, exec_tmp, "no", "--sandbox", "workspace-write")
        == "workspace-write"
    )
