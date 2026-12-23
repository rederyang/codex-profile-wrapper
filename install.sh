#!/bin/sh
set -eu

here=$(CDPATH='' cd -P "$(dirname "$0")" && pwd)
for python in "${PYTHON:-python3}" python3.14 python3.13 python3.12 python3.11; do
    if command -v "$python" >/dev/null 2>&1 &&
       "$python" -I -c 'import sys, sqlite3, tomllib; assert sys.version_info >= (3, 11)' 2>/dev/null; then
        exec "$python" -I -B "$here/install.py" "$@"
    fi
done
echo 'Python 3.11+ with sqlite3 is required. Set PYTHON to its executable path.' >&2
exit 1
