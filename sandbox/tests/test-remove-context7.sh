#!/bin/sh
# Host test for the startup hooks that remove the Context7 MCP server earlier
# images registered: the image's entry goes, everything else stays, a server
# the user configured under the same name is kept, and a state folder without
# the entry is left untouched.
set -eu

sandbox_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
test_dir=$(mktemp -d)
failures=0
trap 'rm -rf "$test_dir"' EXIT HUP INT TERM

pass() { printf 'ok   %s\n' "$1"; }
fail() { printf 'FAIL %s\n' "$1" >&2; failures=$((failures + 1)); }

claude() { CLAUDE_CONFIG_DIR=$1 sh "$sandbox_dir/claude/init.d/10-remove-context7"; }
codex() { CODEX_HOME=$1 sh "$sandbox_dir/codex/init.d/10-remove-context7"; }

mkdir -p "$test_dir/claude" "$test_dir/codex" "$test_dir/empty"

config=$test_dir/claude/.claude.json
printf '%s\n' '{"theme": "dark", "mcpServers": {"context7": {"type": "stdio", "command": "context7-mcp", "args": [], "env": {}}, "other": {"command": "x"}}}' > "$config"
claude "$test_dir/claude"
if [ "$(jq -c . "$config")" = '{"theme":"dark","mcpServers":{"other":{"command":"x"}}}' ]; then
    pass "claude loses the image's Context7 server and keeps the rest"
else
    fail "claude config after removal: $(cat "$config")"
fi

own='{"mcpServers":{"context7":{"type":"http","url":"https://example.invalid/mcp"}}}'
printf '%s\n' "$own" > "$config"
claude "$test_dir/claude"
if [ "$(cat "$config")" = "$own" ]; then
    pass "claude keeps a Context7 server the user configured"
else
    fail "claude changed the user's own Context7 server"
fi

config=$test_dir/codex/config.toml
cat > "$config" <<'TOML'
model = "gpt"

[mcp_servers.context7]
command = "context7-mcp"
env_vars = ["CONTEXT7_API_KEY"]

[projects."/workspace"]
trust_level = "trusted"
TOML
codex "$test_dir/codex"
if [ "$(cat "$config")" = 'model = "gpt"

[projects."/workspace"]
trust_level = "trusted"' ]; then
    pass "codex loses the image's Context7 table and keeps the rest"
else
    fail "codex config after removal: $(cat "$config")"
fi

own='[mcp_servers.context7]
command = "npx"
args = ["-y", "context7"]'
printf '%s\n' "$own" > "$config"
codex "$test_dir/codex"
if [ "$(cat "$config")" = "$own" ]; then
    pass "codex keeps a Context7 table the user configured"
else
    fail "codex changed the user's own Context7 table"
fi

claude "$test_dir/empty"
codex "$test_dir/empty"
if [ -z "$(ls -A "$test_dir/empty")" ]; then
    pass 'a state folder without the entry is left untouched'
else
    fail "the hooks wrote into an empty state folder: $(ls -A "$test_dir/empty")"
fi

[ "$failures" -eq 0 ] || exit 1
echo 'Context7 removal checks passed.'
