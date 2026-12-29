#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
export PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
exec sh "$root/stolz" "$@"
