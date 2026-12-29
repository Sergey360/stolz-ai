#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
if [ "$#" -eq 0 ]; then set -- --open-window; fi
exec sh "$root/stolz" "$@"
