#!/usr/bin/env bash
# Prints the release notes for a tag: its CHANGELOG.md section, then a link that compares it with the
# previous release (the nearest earlier tag in the history). Fails when the section is missing or its
# heading has no release date, so a tag without notes does not make a release.
#
# Usage: release-notes.sh <tag> <owner/repo> [changelog]
set -euo pipefail

tag=${1:?usage: release-notes.sh <tag> <owner/repo> [changelog]}
repo=${2:?usage: release-notes.sh <tag> <owner/repo> [changelog]}
changelog=${3:-CHANGELOG.md}
version=${tag#v}

awk -v version="$version" '
  function fail(message) { print "release-notes: " message > "/dev/stderr"; exit 1 }
  function real_date(text,    y, m, d, days) {
    y = substr(text, 1, 4) + 0; m = substr(text, 6, 2) + 0; d = substr(text, 9, 2) + 0
    if (y < 1 || m < 1 || m > 12 || d < 1) return 0
    days = (m == 2) ? ((y % 4 == 0 && (y % 100 != 0 || y % 400 == 0)) ? 29 : 28) : ((m == 4 || m == 6 || m == 9 || m == 11) ? 30 : 31)
    return d <= days
  }
  index($0, "## [" version "] ") == 1 || $0 == "## [" version "]" {
    if ($0 !~ /^## \[[^]]+\] - [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]$/ || !real_date(substr($0, length($0) - 9)))
      fail("the " version " heading has no release date: " $0)
    found = 1; inside = 1; next
  }
  inside && /^## / { inside = 0 }
  inside { lines[++n] = $0 }
  END {
    if (!found) fail("no section for " version " in the changelog")
    first = 1; while (first <= n && lines[first] == "") first++
    last = n; while (last >= first && lines[last] == "") last--
    if (first > last) fail("the " version " section is empty")
    for (i = first; i <= last; i++) print lines[i]
  }
' "$changelog"

# The previous release is the nearest earlier tag in the product version format; any other tag is skipped.
product_tag='^v[0-9]{4}\.([1-9]|1[0-2])\.(0|[1-9][0-9]*)((a|b|rc)[1-9][0-9]*)?$'
excluded=()
previous=
while candidate=$(git describe --tags --abbrev=0 --match 'v[0-9][0-9][0-9][0-9].*' ${excluded[@]+"${excluded[@]}"} "${tag}^" 2>/dev/null); do
  if [[ "$candidate" =~ $product_tag ]]; then
    previous=$candidate
    break
  fi
  excluded+=(--exclude "$candidate")
done
if [[ -n "$previous" ]]; then
  printf '\n**Full Changelog**: https://github.com/%s/compare/%s...%s\n' "$repo" "$previous" "$tag"
fi
