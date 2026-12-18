# shellcheck shell=bash
# Shell functions for the sandbox, for bash and zsh. Add them to your shell
# with the repository's install.sh, which downloads this file, or from a
# checkout with bin/install-shell-functions, then work from a project root:
#
#   sandbox-init [--reference PATH]   create .sandbox/ for this project
#   sandbox [SERVICE [ARGS...]]       start a session (default: claude); without
#                                     .sandbox/, runs sandbox-init first and, at
#                                     a Git repository's root, stages it; agent
#                                     launches first update the installed
#                                     functions
#   sandbox codex                     ... or Codex
#   sandbox claude bash               ... or a shell in a Claude session
#   sandbox-unlock                    unlock SSH keys for SSH sessions
#   sandbox-stop                      stop this project's sessions and services
#   sandbox-status                    show this project's session group status
#   sandbox-prune                     remove sandbox images a release replaced
#
# Variables set in the shell override .sandbox/env for one launch, for
# example: SANDBOX_PUBLISH_PORTS=3000 sandbox

# Where this copy is, so an agent launch can update it. What it held is
# recorded at the end of the file, so only a complete load counts.
if [ -n "${ZSH_VERSION:-}" ]; then
    eval '_sandbox_functions_file=${(%):-%x}'
else
    _sandbox_functions_file=${BASH_SOURCE[0]}
fi
case "$_sandbox_functions_file" in
    /*) ;;
    *) _sandbox_functions_file=$PWD/$_sandbox_functions_file ;;
esac

sandbox() {
    case "${1:-}" in
        -h|--help)
            cat <<'HELP'
Usage: sandbox [SERVICE [ARGS...]]

Run from the project root. The default service is claude. Without
.sandbox/env, sandbox runs sandbox-init first, at a Git repository's root or in
a folder outside any repository, such as one holding several. At a repository's
root it stages the new .sandbox/ folder (env and agent.env stay ignored).

Agent launches (claude, codex) first update the installed shell functions and
load them into this shell.

Commands:
  sandbox                         Unlock SSH if enabled, start Claude
  sandbox codex                   Unlock SSH if enabled, start Codex
  sandbox claude bash             Open a shell in a Claude session
  sandbox-init [--reference PATH] [--force]
                                  Create this project's .sandbox/ configuration
    --reference PATH              Optional host folder, read-only at /reference;
                                  omitted by default (project only)
    --force                       Replace .sandbox/env; keep other config files
  sandbox-unlock                  Unlock SSH keys for this project's running session group, or for one started within two minutes
  sandbox-stop                    Stop this project's sessions and services
  sandbox-status                  Show this project's session group status
  sandbox-prune                   Remove sandbox images a newer release replaced;
                                  runs after a Claude or Codex session that
                                  changed the local sandbox images
  sandbox -h, --help              Show this help without starting Docker

Example (run on your machine):
  cd ~/projects/my-repo
  sandbox-init --reference ~/projects
  sandbox codex

Settings are stored in .sandbox/env. Shell variables override them for one launch:
  SANDBOX_PUBLISH_PORTS=3000 sandbox codex

Arguments after SERVICE are passed to that service, e.g. sandbox codex --help.
For Docker Compose run options: docker compose run --help
HELP
            return 0
            ;;
    esac
    # Agent launches first update the installed shell functions, alongside
    # the image updates below, and rerun with any newer definitions.
    case "${1:-claude}" in
        claude|codex)
            if [ -z "${_sandbox_update_checked:-}" ] && _sandbox_self_update; then
                local _sandbox_update_checked=1
                sandbox "$@"
                return
            fi
            ;;
    esac
    if [ ! -f .sandbox/env ]; then
        # Create the configuration at the root of a Git work tree, and stage
        # it there (.sandbox/.gitignore keeps env and agent.env out of the
        # index), or in a folder outside any work tree, such as one holding
        # several repositories. A subfolder of a repository is ambiguous, and
        # the home and root folders would expose too much, so those stop.
        local sandbox_git
        sandbox_git=$(git rev-parse --is-inside-work-tree 2>/dev/null) || sandbox_git=false
        if { [ "$sandbox_git" = true ] && [ -n "$(git rev-parse --show-prefix 2>/dev/null)" ]; } ||
            [ "$PWD" = / ] || [ "$PWD" = "${HOME%/}" ]; then
            echo 'sandbox: no .sandbox/env here; start from the project root, or run sandbox-init first.' >&2
            return 1
        fi
        echo 'sandbox: no .sandbox/env in this folder; creating it with sandbox-init.' >&2
        # Default settings, no reference folder; sandbox's arguments are for
        # the service.
        # shellcheck disable=SC2119
        sandbox-init || return
        if [ ! -f .sandbox/env ]; then
            echo 'sandbox: sandbox-init did not create .sandbox/env.' >&2
            return 1
        fi
        if [ "$sandbox_git" != true ]; then
            :
        elif git check-ignore -q .sandbox; then
            echo 'sandbox: .sandbox/ is ignored by Git here; not staging it.' >&2
        else
            git add -- .sandbox || return
            echo 'sandbox: staged .sandbox/ in Git; commit it to share the egress policy and SSH settings.' >&2
        fi
    fi
    if [ "$#" -eq 0 ]; then
        set -- claude
    fi
    local sandbox_status=0
    case "$1" in
        claude|codex)
            local sandbox_group_needs_unlock sandbox_images sandbox_images_after sandbox_listed=1
            _sandbox_check_state || return
            _sandbox_copy_policy
            sandbox_images=$(_sandbox_released_images) || sandbox_listed=0
            if _sandbox_ssh_enabled; then
                _sandbox_prepare_images "$1" || return
                _sandbox_wait_for_group || return
                docker compose --env-file .sandbox/env run --rm ssh-unlock --if-needed || return
                _sandbox_wait_for_group || return
                if [ "$sandbox_group_needs_unlock" = 1 ]; then
                    docker compose --env-file .sandbox/env run --rm ssh-unlock --if-needed || return
                fi
            else
                _sandbox_wait_for_group || return
            fi

            local sandbox_shell sandbox_client sandbox_marker
            if [ -n "${ZSH_VERSION:-}" ]; then
                zmodload zsh/system || return
                # shellcheck disable=SC2154 # zsh/system provides sysparams.
                sandbox_shell=${sysparams[pid]}
            else
                sandbox_shell=$BASHPID
            fi
            sandbox_client=$sandbox_shell.$(date +%s).${RANDOM}
            sandbox_marker=${TMPDIR:-/tmp}/ai-coding-sandbox-watch.$sandbox_client
            (set -C; : > "$sandbox_marker") || return 1
            (
                # exec gives Compose this foreground subshell's PID and terminal.
                local sandbox_compose_pid
                if [ -n "${ZSH_VERSION:-}" ]; then
                    sandbox_compose_pid=${sysparams[pid]}
                else
                    sandbox_compose_pid=$BASHPID
                fi
                _sandbox_watch "$sandbox_shell" "$sandbox_compose_pid" "$sandbox_marker" "$sandbox_client" || exit 1
                if [ "$#" -eq 1 ]; then export HERDR_AGENT="${HERDR_AGENT-$1}"; fi
                exec docker compose --env-file .sandbox/env run --rm --pull missing --build \
                    --label "ai-coding-sandbox.client=$sandbox_client" "$@"
            ) || sandbox_status=$?
            _sandbox_stop_client "$sandbox_client"
            rm -f "$sandbox_marker"
            # Prune loads the Compose file, so it runs only when the launch
            # pulled or replaced a released image.
            if [ "$sandbox_listed" = 1 ] && sandbox_images_after=$(_sandbox_released_images) &&
                [ "$sandbox_images_after" != "$sandbox_images" ]; then
                sandbox-prune
            fi
            ;;
        *)
            docker compose --env-file .sandbox/env run --rm "$@" || sandbox_status=$?
            ;;
    esac
    return "$sandbox_status"
}

# Stop before any Compose call when the policy copy's folder is linked or of the
# wrong kind, or Git tracks a path under it: agents write the project's index,
# so a tracked copy could carry a policy the owner never launched with.
_sandbox_check_state() {
    local state=.sandbox/state copy=.sandbox/state/egress-policy.yaml
    if [ -L "$state" ] || { [ -e "$state" ] && [ ! -d "$state" ]; }; then
        echo "sandbox: $state must be a real folder, not a link or a file." >&2
        echo "  Run: rm -r $state" >&2
        return 1
    fi
    if [ -L "$copy" ] || { [ -e "$copy" ] && [ ! -f "$copy" ]; }; then
        echo "sandbox: $copy must be a regular file, not a link or a folder." >&2
        echo "  Run: rm -r $copy" >&2
        return 1
    fi
    if [ -n "$(git ls-files -- "$state" 2>/dev/null)" ]; then
        echo "sandbox: Git tracks a path under $state, which holds only the untracked policy copy." >&2
        echo "  Run: git rm -r --cached $state, then commit." >&2
        return 1
    fi
}
# Report the policy entries added and removed since the last launch, then
# replace the copy the proxy applies. The policy can arrive with a pull, so it
# is read only as a regular file and its control characters are shown as ?.
_sandbox_copy_policy() {
    local policy=.sandbox/egress-policy.yaml state=.sandbox/state
    local sandbox_old=/dev/null sandbox_changes sandbox_tmp=
    [ -e "$policy" ] || [ -L "$policy" ] || return 0
    if [ -L "$policy" ] || [ ! -f "$policy" ]; then
        echo "sandbox: $policy is not a regular file; the proxy keeps the last copied policy." >&2
        return 0
    fi
    [ ! -r "$state/egress-policy.yaml" ] || sandbox_old=$state/egress-policy.yaml
    sandbox_changes=$(_sandbox_policy_changes "$sandbox_old" "$policy" | LC_ALL=C sort)
    if [ -n "$sandbox_changes" ]; then
        echo 'sandbox: egress policy changes since the last launch:' >&2
        printf '%s\n' "$sandbox_changes" >&2
    fi
    if ! { [ -d "$state" ] || mkdir -m 0755 "$state"; } 2>/dev/null ||
        ! { [ -e "$state/.gitignore" ] || [ -L "$state/.gitignore" ] || printf '*\n' > "$state/.gitignore"; } 2>/dev/null ||
        ! sandbox_tmp=$(mktemp "$state/.egress-policy.yaml.XXXXXX" 2>/dev/null) ||
        ! { cp "$policy" "$sandbox_tmp" && chmod 0644 "$sandbox_tmp" && mv -f "$sandbox_tmp" "$state/egress-policy.yaml"; } 2>/dev/null; then
        [ -z "$sandbox_tmp" ] || rm -f "$sandbox_tmp"
        echo "sandbox: could not copy $policy into $state/ for the proxy; make $state writable by you, or remove it." >&2
    fi
}
# Print "  + ENTRY" for each entry of NEW not in OLD and "  - ENTRY" for the
# reverse, an entry being "SECTION ITEM" for an indented line under a
# top-level section, else the top-level line itself.
_sandbox_policy_changes() {
    LC_ALL=C awk -v old="$1" '
        FNR == 1 { section = "" }
        {
            line = $0
            indented = line ~ /^[ \t]/
            sub(/^[ \t]+/, "", line)
            sub(/[ \t]+$/, "", line)
            if (line == "" || line ~ /^#/) next
            sub(/[ \t]+#.*$/, "", line)
            gsub(/[[:cntrl:]]/, "?", line)
            if (!indented && line ~ /:$/) { section = substr(line, 1, length(line) - 1); next }
            if (indented) { sub(/^-[ \t]+/, "", line); line = section " " line }
            if (FILENAME == old) before[line] = 1; else after[line] = 1
        }
        END {
            for (line in after) if (!(line in before)) print "  + " line
            for (line in before) if (!(line in after)) print "  - " line
        }
    ' "$1" "$2"
}
# SSH is on when the effective COMPOSE_PROFILES, the shell's value else the
# line in .sandbox/env, lists ssh or *, and .sandbox/ssh exists. The env line
# is read as text, never sourced.
_sandbox_ssh_enabled() {
    local sandbox_profiles
    [ -e .sandbox/ssh ] || return 1
    if [ "${COMPOSE_PROFILES+x}" = x ]; then
        sandbox_profiles=$COMPOSE_PROFILES
    else
        sandbox_profiles=$(sed -n 's/^COMPOSE_PROFILES=//p' .sandbox/env 2>/dev/null | tail -n 1) || return 1
    fi
    sandbox_profiles=$(printf '%s' "$sandbox_profiles" | tr -d "\"' ")
    case ",$sandbox_profiles," in
        *,ssh,*|*,\*,*) return 0 ;;
    esac
    return 1
}
# The local images of the released repository, as sandbox-prune lists them.
_sandbox_released_images() {
    docker image ls --no-trunc --digests --format '{{.ID}} {{.Tag}} {{.Digest}}' \
        ghcr.io/bryanwieg/ai-coding-sandbox 2>/dev/null
}
# With SSH on, pull and build before ssh-unlock starts the broker's startup
# window; Compose's output shows only on failure.
_sandbox_prepare_images() {
    local sandbox_output sandbox_result
    if sandbox_output=$(docker compose --env-file .sandbox/env pull --quiet --policy missing --include-deps --ignore-buildable "$1" 2>&1) &&
        sandbox_output=$(docker compose --env-file .sandbox/env build --quiet --with-dependencies "$1" 2>&1); then
        return 0
    else
        sandbox_result=$?
        printf '%s\n' "$sandbox_output" >&2
        return "$sandbox_result"
    fi
}

# Refreshes the installed copy of this file from its source, then loads the
# installed copy when it differs from what this shell loaded. Returns 0 only
# when it loaded one. Only an installed copy updates itself: install.sh
# records the URL it downloaded from in source-url next to the copy, and the
# update comes from that URL alone, so a fork or custom install stays on the
# source its user chose. A checkout copy has no record; it follows its
# checkout, so this returns before any command or network request.
_sandbox_self_update() {
    local sandbox_record
    local sandbox_url
    local sandbox_functions
    local sandbox_download
    local sandbox_replaced
    sandbox_functions=$_sandbox_functions_file
    sandbox_record=${sandbox_functions%/*}/source-url
    [ -f "$sandbox_record" ] || return 1
    sandbox_replaced=0
    IFS= read -r sandbox_url < "$sandbox_record"
    sandbox_download=
    if [ -z "$sandbox_url" ] || ! command -v curl >/dev/null 2>&1 ||
        ! sandbox_download=$(mktemp "${sandbox_functions%/*}/.sandbox.sh.XXXXXX" 2>/dev/null) ||
        ! curl -fsSL --connect-timeout 5 --max-time 20 "$sandbox_url" -o "$sandbox_download" 2>/dev/null; then
        [ -z "$sandbox_download" ] || rm -f "$sandbox_download"
        echo 'sandbox: could not check for shell function updates; continuing with the installed copy.' >&2
    elif cmp -s "$sandbox_download" "$sandbox_functions"; then
        rm -f "$sandbox_download"
    elif ! grep -q '^sandbox() {$' "$sandbox_download" ||
        ! if [ -n "${ZSH_VERSION:-}" ]; then
            zsh -n "$sandbox_download" >/dev/null 2>&1
        else
            "$BASH" -n "$sandbox_download" >/dev/null 2>&1
        fi; then
        # The download is the one outside input: it must be these functions
        # and parse in this shell before it replaces the installed copy.
        rm -f "$sandbox_download"
        echo "sandbox: $sandbox_url is not valid sandbox shell functions; keeping the installed copy." >&2
    elif chmod 0644 "$sandbox_download" && mv -f "$sandbox_download" "$sandbox_functions"; then
        sandbox_replaced=1
    else
        rm -f "$sandbox_download"
        echo 'sandbox: could not check for shell function updates; continuing with the installed copy.' >&2
    fi
    # Compare with what this shell loaded, not with the download, so an
    # update made by another terminal or an install.sh rerun loads too.
    if [ "$(cksum < "$sandbox_functions" 2>/dev/null)" = "$_sandbox_functions_loaded" ]; then
        return 1
    fi
    # shellcheck source=/dev/null
    if ! . "$sandbox_functions"; then
        echo 'sandbox: could not load the updated shell functions; open a new terminal to load them.' >&2
        return 1
    fi
    if [ "$sandbox_replaced" = 1 ]; then
        echo "sandbox: updated the shell functions from $sandbox_url and loaded them into this shell." >&2
    else
        echo 'sandbox: loaded the shell functions updated since this shell started.' >&2
    fi
    return 0
}

# On launch, wait only for a group that is winding down. An explicit stop
# has already asked the broker to drain, so it waits for the whole group.
_sandbox_wait_for_group() {
    local sandbox_reason=${1:-launch} sandbox_reply sandbox_ids sandbox_names sandbox_poll=1
    if [ "$sandbox_reason" = launch ]; then
        # Only a group that is still joinable can reuse the first unlock.
        sandbox_group_needs_unlock=1
        sandbox_reply=$(docker compose --env-file .sandbox/env exec -T lifecycle sandbox-lifecycle status 2>/dev/null) || return 0
        if grep -Fxq 'joinable=yes' <<< "$sandbox_reply"; then
            sandbox_group_needs_unlock=0
            return 0
        fi
        echo "sandbox: waiting for this project's previous session group to stop, so this launch starts with the current settings." >&2
    fi
    set -- lifecycle egress-proxy docker publish ssh-agent
    while :; do
        sandbox_ids=$(docker compose --env-file .sandbox/env ps -q --status running "$@") || return 1
        [ -n "$sandbox_ids" ] || return 0
        if [ "$sandbox_reason" = launch ] &&
            sandbox_reply=$(docker compose --env-file .sandbox/env exec -T lifecycle sandbox-lifecycle status 2>/dev/null) &&
            grep -Fxq 'joinable=yes' <<< "$sandbox_reply"; then
            return 0
        fi
        [ "$sandbox_poll" -lt 40 ] || break
        sleep 1 || return 1
        sandbox_poll=$((sandbox_poll + 1))
    done
    sandbox_names=$(docker compose --env-file .sandbox/env ps --format '{{.Service}}' --status running "$@") || return 1
    printf "sandbox: forcing the previous session group's stuck containers to stop: %s\n" "${sandbox_names//$'\n'/ }" >&2
    xargs -n 1 docker rm -f <<< "$sandbox_ids" >/dev/null || return 1
}

# Stops and removes the session containers a launch labeled with CLIENT, such
# as one whose docker compose client was killed. --rm leaves none otherwise.
_sandbox_stop_client() {
    local sandbox_containers sandbox_id
    sandbox_containers=$(docker ps -aq --filter "label=ai-coding-sandbox.client=$1" 2>/dev/null) || return 0
    [ -n "$sandbox_containers" ] || return 0
    echo 'sandbox: stopping the session container its client left behind.' >&2
    while IFS= read -r sandbox_id; do
        docker stop -t 15 "$sandbox_id" >/dev/null 2>&1 || :
        docker rm -f "$sandbox_id" >/dev/null 2>&1 || :
    done <<< "$sandbox_containers"
}

# Watches this shell from a detached process while a launch runs. If the
# shell exits without ending the launch, as when its terminal or SSH
# connection closes, the watcher stops and removes the launch's containers.
# The launch ends the watcher by removing its marker file.
_sandbox_watch() {
    # A subshell keeps the watcher out of the shell's job table, and nohup
    # keeps it running when the terminal hangs up.
    # shellcheck disable=SC2016 # the watcher expands its own arguments
    (nohup sh -c '
        shell=$1 client=$2 marker=$3 label=$4
        while [ -e "$marker" ]; do
            if ! kill -0 "$shell" 2>/dev/null; then
                # Check before listing so a client exiting during the lookup
                # gets a final lookup after it can no longer create a container.
                starting=false
                if kill -0 "$client" 2>/dev/null; then starting=true; fi
                containers=$(docker ps -aq --filter "label=$label") || containers=
                if [ -n "$containers" ]; then
                    docker stop -t 15 $containers >/dev/null 2>&1
                    docker rm -f $containers >/dev/null 2>&1
                elif "$starting"; then
                    sleep 2
                    continue
                fi
                rm -f "$marker"
                exit 0
            fi
            sleep 2
        done
    ' sandbox-watch "$1" "$2" "$3" "ai-coding-sandbox.client=$4" \
        </dev/null >/dev/null 2>&1 &)
}

# Drain the group, then remove the project's remaining containers, including
# one-off runs. Compose down keeps the volumes.
sandbox-stop() {
    if [ ! -f .sandbox/env ]; then
        echo 'sandbox-stop: no .sandbox/env here; start from the project root, or run sandbox-init first.' >&2
        return 1
    fi
    local sandbox_ids
    if docker compose --env-file .sandbox/env exec -T lifecycle sandbox-lifecycle stop >/dev/null 2>&1; then
        _sandbox_wait_for_group stop || :
    fi
    if sandbox_ids=$(docker compose --env-file .sandbox/env --profile '*' ps -a -q) && [ -n "$sandbox_ids" ]; then
        xargs -n 1 docker rm -f <<< "$sandbox_ids" >/dev/null || :
    fi
    docker compose --env-file .sandbox/env --profile '*' down --remove-orphans
}

sandbox-status() {
    if [ ! -f .sandbox/env ]; then
        echo 'sandbox-status: no .sandbox/env here; start from the project root, or run sandbox-init first.' >&2
        return 1
    fi
    docker compose --env-file .sandbox/env exec -T lifecycle sandbox-lifecycle status 2>/dev/null ||
        echo 'sandbox-status: no session group is running for this project.'
}

# Runs sandbox-init-config from the tools image, released as init-latest,
# offline, writing into the current folder. SANDBOX_INIT_IMAGE selects another
# image.
# shellcheck disable=SC2120 # users pass the arguments
sandbox-init() {
    docker run --rm --pull=always -it --network none --read-only --tmpfs /tmp \
        --cap-drop ALL --security-opt no-new-privileges \
        --user "$(id -u):$(id -g)" -v "$PWD:/project" -e HOST_PWD="$PWD" \
        "${SANDBOX_INIT_IMAGE:-ghcr.io/bryanwieg/ai-coding-sandbox:init-latest}" \
        sandbox-init-config "$@"
}

sandbox-unlock() {
    sandbox ssh-unlock
}

# Each release pins its images by digest, so an update leaves the previous
# ones behind untagged. Removes the released repository's untagged images
# that neither this project's Compose file nor any container, running or
# stopped, uses; a stopped container's image goes once Compose replaces it.
# Projects on other images, such as a development checkout, are skipped, so
# released images in use elsewhere stay. Never fails the caller.
sandbox-prune() {
    local sandbox_repository=ghcr.io/bryanwieg/ai-coding-sandbox
    local sandbox_wanted sandbox_keep sandbox_containers sandbox_candidates
    local sandbox_id sandbox_tag sandbox_digest sandbox_removed=0
    [ -f .sandbox/env ] || return 0
    sandbox_wanted=$(docker compose --env-file .sandbox/env config --images 2>/dev/null) || return 0
    [ -n "$sandbox_wanted" ] || return 0
    if printf '%s\n' "$sandbox_wanted" | grep -Fvq "$sandbox_repository@sha256:"; then
        return 0
    fi
    sandbox_keep=$(printf '%s\n' "$sandbox_wanted" |
        xargs docker image inspect --format '{{.Id}}' 2>/dev/null) || :
    sandbox_containers=$(docker ps -aq 2>/dev/null) || return 0
    if [ -n "$sandbox_containers" ]; then
        sandbox_keep=$sandbox_keep$(printf '\n'; printf '%s\n' "$sandbox_containers" |
            xargs docker inspect --format '{{.Image}}' 2>/dev/null) || return 0
    fi
    sandbox_candidates=$(_sandbox_released_images) || return 0
    while read -r sandbox_id sandbox_tag sandbox_digest; do
        { [ -n "$sandbox_id" ] && [ "$sandbox_tag" = '<none>' ]; } || continue
        case "$sandbox_digest" in sha256:*) ;; *) continue ;; esac
        ! printf '%s\n' "$sandbox_keep" | grep -Fxq "$sandbox_id" || continue
        docker image rm "$sandbox_repository@$sandbox_digest" >/dev/null 2>&1 &&
            sandbox_removed=$((sandbox_removed + 1))
    done <<EOF
$sandbox_candidates
EOF
    if [ "$sandbox_removed" -gt 0 ]; then
        echo "sandbox: removed $sandbox_removed superseded sandbox images." >&2
    fi
    return 0
}

# Keep last: a load that fails part-way leaves the previous record, so the
# next agent launch tries to load the installed copy again.
_sandbox_functions_loaded=$(cksum < "$_sandbox_functions_file" 2>/dev/null) || _sandbox_functions_loaded=
