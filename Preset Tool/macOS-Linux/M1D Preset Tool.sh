#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe
set -eu
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
    echo "Install Python 3.10+ with Tcl/Tk and retry." >&2
    exit 1
fi
if ! python3 -c 'import sys, tkinter; assert sys.version_info >= (3,10)' ; then
    echo "Python 3.10+ with working Tcl/Tk is required." >&2
    exit 1
fi
exec python3 preset_tool.py "$@"
