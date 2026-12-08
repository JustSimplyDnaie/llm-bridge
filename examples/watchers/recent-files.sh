#!/bin/sh
# Watcher: count files changed under a folder in the last N minutes (default 10), by top folder.
# Usage in config:  command = /path/to/recent-files.sh /srv/project/src 10
set -u
dir=${1:?folder} mins=${2:-10}
list=$(find "$dir" -type f -mmin -"$mins" -not -path '*/.git/*' -not -path '*/node_modules/*' 2>/dev/null)
[ -z "$list" ] && exit 0
n=$(printf '%s\n' "$list" | grep -c .)
echo "$n file(s) changed in the last $mins min:"
printf '%s\n' "$list" | sed "s#^$dir/##" | cut -d/ -f1 | sort | uniq -c | sort -rn | head -5
