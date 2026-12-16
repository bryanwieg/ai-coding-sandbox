#!/bin/sh
# Host test for Claude's settings startup hook: it accepts bypass mode, sets the
# usage-capturing status line when there is none, keeps any other status line
# and setting, and changes nothing on a rerun. The status line it writes saves
# usage JSON atomically and prints nothing.
set -eu

sandbox_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
hook=$sandbox_dir/claude/init.d/20-settings
test_dir=$(mktemp -d)
failures=0
trap 'rm -rf "$test_dir"' EXIT HUP INT TERM

pass() { printf 'ok   %s\n' "$1"; }
fail() { printf 'FAIL %s\n' "$1" >&2; failures=$((failures + 1)); }

# run NAME: runs the hook with the config folder test_dir/NAME and prints its output.
run() {
    mkdir -p "$test_dir/$1"
    CLAUDE_CONFIG_DIR=$test_dir/$1 sh "$hook" 2>&1
}

output=$(run fresh)
settings=$test_dir/fresh/settings.json
capture=$(jq -r '.statusLine.command' "$settings")
if [ -z "$output" ] && [ "$(jq -c '.skipDangerousModePermissionPrompt, .statusLine.type' "$settings")" = 'true
"command"' ]; then
    pass 'a new config folder gets bypass mode and the capture status line, quietly'
else
    fail "a new config folder was not set up: $output"
fi

before=$(cat "$settings")
run fresh >/dev/null
if [ "$(cat "$settings")" = "$before" ]; then
    pass 'a second start changes nothing'
else
    fail 'a second start changed the settings'
fi

mkdir -p "$test_dir/kept"
printf '{"model": "opus", "env": {"A": "1"}}\n' > "$test_dir/kept/settings.json"
run kept >/dev/null
if [ "$(jq -c '[.model, .env, .statusLine.command == $c]' --arg c "$capture" "$test_dir/kept/settings.json")" = '["opus",{"A":"1"},true]' ]; then
    pass 'other settings are kept'
else
    fail 'other settings were lost'
fi

mkdir -p "$test_dir/own"
printf '{"statusLine": {"type": "command", "command": "echo mine", "padding": 1}}\n' > "$test_dir/own/settings.json"
run own >/dev/null
if [ "$(jq -c '.statusLine' "$test_dir/own/settings.json")" = '{"type":"command","command":"echo mine","padding":1}' ]; then
    pass 'another status line is kept'
else
    fail 'another status line was changed'
fi

# status NAME INPUT: runs the written status line in test_dir/NAME with INPUT on stdin.
status() {
    mkdir -p "$test_dir/$1"
    printf '%s\n' "$2" | CLAUDE_CONFIG_DIR=$test_dir/$1 sh -c "$capture"
}

with_limits='{"rate_limits": {"five_hour": {"used_percentage": 5}}}'
code=0
output=$(status none "$with_limits") || code=$?
leftover=$(find "$test_dir/none" -name 'claude-usage.json.*')
if [ "$code" -eq 0 ] && [ -z "$output" ] && [ "$(cat "$test_dir/none/claude-usage.json")" = "$with_limits" ] && [ -z "$leftover" ]; then
    pass 'the status line saves usage with rate limits, prints nothing, leaves no temporary file'
else
    fail "the status line did not save usage cleanly: $code $output $leftover"
fi

output=$(status none '{"model": {}}')
leftover=$(find "$test_dir/none" -name 'claude-usage.json.*')
if [ "$(cat "$test_dir/none/claude-usage.json")" = "$with_limits" ] && [ -z "$leftover" ]; then
    pass 'input without rate limits leaves the saved usage unchanged'
else
    fail 'input without rate limits changed the saved usage or left a temporary file'
fi

[ "$failures" -eq 0 ] || exit 1
echo 'Claude settings checks passed.'
