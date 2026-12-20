#!/usr/bin/env bash
# Install the per-project swarm launcher in the user's Bash startup file.
set -eu

bashrc="$HOME/.bashrc"
exec 9>>"$bashrc"
flock -x 9

if grep -Eq '^[[:space:]]*(function[[:space:]]+etal-swarm([[:space:]]|\(|\{|$)|etal-swarm[[:space:]]*\([[:space:]]*\))' "$bashrc"; then
    printf 'etal-swarm is already defined in %s\n' "$bashrc"
    exit 0
else
    [[ $? == 1 ]] || exit 1
fi

printf '\netal-swarm() {\n    make -C %q SANDBOX=docker DATA_DIR="$PWD/.etal" "$@"\n}\n' "$PWD" >&9
printf 'Installed etal-swarm in %s. Open a new Bash shell or run source ~/.bashrc.\n' "$bashrc"
