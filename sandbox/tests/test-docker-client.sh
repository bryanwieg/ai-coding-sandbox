#!/bin/sh
# Host test for the Docker client startup hook: without DOCKER_CONFIG it
# writes nothing; with it, the client configuration passes the egress proxy
# to the daemon's builds and containers for HTTPS only, and passes no proxy
# when the daemon has direct egress.
set -eu

sandbox_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
hook=$sandbox_dir/image/init.d/05-docker-client
test_dir=$(mktemp -d)
trap 'rm -rf "$test_dir"' EXIT HUP INT TERM

(cd "$test_dir" && env -u DOCKER_CONFIG HTTPS_PROXY=http://egress-proxy:3128 sh "$hook")
[ -z "$(ls -A "$test_dir")" ]

DOCKER_CONFIG=$test_dir/proxied HTTPS_PROXY=http://egress-proxy:3128 sh "$hook"
[ "$(jq -c . "$test_dir/proxied/config.json")" = \
    '{"proxies":{"default":{"httpsProxy":"http://egress-proxy:3128","noProxy":"localhost,127.0.0.1"}}}' ]

DOCKER_CONFIG=$test_dir/direct HTTPS_PROXY=http://egress-proxy:3128 SANDBOX_DAEMON_EGRESS=direct sh "$hook"
[ "$(jq -c . "$test_dir/direct/config.json")" = '{}' ]

echo 'Docker client hook tests passed.'
