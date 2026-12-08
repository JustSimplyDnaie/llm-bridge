#!/bin/sh
# Watcher: print lines added to a shared changelog since the last run (nothing if none).
# Usage in config:  command = /path/to/changelog-tail.sh /srv/project/CHANGES.md
# The other side appends a short entry there after each change; your hook then shows it.
set -u
file=${1:?changelog path}
state=${XDG_STATE_HOME:-$HOME/.local/state}/claude-bridge/watch-$(printf '%s' "$file" | cksum | cut -d' ' -f1)
mkdir -p "$(dirname "$state")"
size=$(wc -c < "$file" 2>/dev/null || echo 0)
last=$(cat "$state" 2>/dev/null || echo "$size")
echo "$size" > "$state"
if [ "$size" -gt "$last" ]; then
	tail -c +"$((last + 1))" "$file" | head -c 3000
elif [ "$size" -lt "$last" ]; then
	echo "(the changelog was shortened or replaced)"
fi
