#!/bin/sh
set -e
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
exec sh "$here/stolz" --build-desktop "$@"
