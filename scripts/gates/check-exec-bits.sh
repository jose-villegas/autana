#!/bin/sh
#
# Fails when a tracked file that starts with a shebang is not stored as
# executable. Windows checkouts have no exec bit, so a script added there is
# mode 100644 unless someone runs `git update-index --chmod=+x`, and on Linux
# `./script.sh` then answers "Permission denied".
#
#   scripts/gates/check-exec-bits.sh
#
# A shebang says the file is a program, so a sourced library that carries one
# is held to it too. One awk reads the first line of every candidate, because
# a process per file is what makes a shell loop slow on Windows.

set -eu

cd "$(git rev-parse --show-toplevel)"
bad=$(git ls-files -s | awk -F'\t' '$1 ~ /^100644/ {print $2}' | tr '\n' '\0' |
    xargs -0 awk 'BEGIN {if (ARGC == 1) {print "no tracked regular files: nothing to check" > "/dev/stderr"; exit 1}}
                  FNR==1 && /^#!/ {print FILENAME} {nextfile}')
if [ -n "$bad" ]; then
    echo "tracked scripts that are not executable:" >&2
    echo "$bad" | sed 's/^/  /' >&2
    echo "fix: git update-index --chmod=+x <path>" >&2
    exit 1
fi
