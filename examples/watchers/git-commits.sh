#!/bin/sh
# Watcher: new commits in a shared git repository since the last run, leaving out your own.
# Usage in config:  command = /path/to/git-commits.sh /srv/git/project.git main "Your Name"
set -u
repo=${1:?repository} branch=${2:-main} me=${3:-}
state=${XDG_STATE_HOME:-$HOME/.local/state}/claude-bridge/watch-git-$(printf '%s' "$repo" | cksum | cut -d' ' -f1)
mkdir -p "$(dirname "$state")"
head=$(git --git-dir="$repo" rev-parse "$branch" 2>/dev/null) || exit 0
last=$(cat "$state" 2>/dev/null || echo "$head")
echo "$head" > "$state"
[ "$last" = "$head" ] && exit 0
git --git-dir="$repo" log --format='%h %an: %s' "$last..$head" 2>/dev/null |
	{ if [ -n "$me" ]; then grep -v " $me:"; else cat; fi; } | head -20
