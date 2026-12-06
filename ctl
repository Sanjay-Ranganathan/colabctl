#!/bin/sh
# Portable entry point: uses this directory's venv, works from any cwd.
HERE="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
exec "$HERE/.venv/bin/python" "$HERE/ctl.py" "$@"
