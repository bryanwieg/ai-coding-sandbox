#!/bin/sh
# Interactive bash history lands in /tmp with the session's read-only home,
# including for the runtime UID supplied by the entrypoint; Python's sqlite3
# module loads.
set -eu

if [ "$#" -eq 0 ]; then
    set -- ai-coding-sandbox-dev:agent
fi

for image do
    for user in 1000:1000 7777:7777; do
        docker run --rm -i --network none --read-only --user "$user" \
            --cap-drop ALL --security-opt no-new-privileges:true \
            --tmpfs /tmp:rw,noexec,nosuid,nodev,mode=1777 \
            "$image" sh -s <<'EOF'
set -eu
test "$HISTFILE" = /tmp/.bash_history
bash -c 'set -o history; history -s probe; history -w' </dev/null
grep -qx probe /tmp/.bash_history
echo 'ok   interactive bash keeps its history in /tmp'
python3 -c 'import sqlite3'
echo "ok   Python's sqlite3 module loads"
EOF
    done
done
