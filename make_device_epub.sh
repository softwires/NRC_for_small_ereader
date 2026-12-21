#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec uv run --python 3.12 python3 "$SCRIPT_DIR/make_device_epub.py" "$@"
