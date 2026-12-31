# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""User-scoped paths and process checks for the macOS/Linux test installer."""
from __future__ import annotations
import os
import subprocess
import sys
from pathlib import Path

CONFIG_OVERRIDE: Path | None = None

# ============================================================
# PLATFORM AND CONFIGURATION DISCOVERY
# ============================================================

# Return the friendly operating system name.
def platform_name():
    return "macOS" if sys.platform == "darwin" else "Linux" if sys.platform.startswith("linux") else "Unsupported"

# List likely OrcaSlicer configuration directories for the current platform.
def config_candidates(home=None, platform=None, environ=None):
    home = Path(home or Path.home())
    platform = platform or sys.platform
    environ = os.environ if environ is None else environ
    if platform == "darwin":
        return (home / "Library/Application Support/OrcaSlicer",)
    if platform.startswith("linux"):
        xdg = Path(environ.get("XDG_CONFIG_HOME") or home/".config")
        if not xdg.is_absolute():
            xdg=home/".config"
        return tuple(dict.fromkeys((xdg/"OrcaSlicer",home/".config/OrcaSlicer",
            home/".var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer")))
    raise ValueError("This package is for macOS and Linux only.")

# Check for recognizable OrcaSlicer configuration files.
def recognized_config(path):
    return path.is_dir() and ((path/"OrcaSlicer.conf").is_file() or (path/"system").is_dir() or (path/"user").is_dir())

# Resolve an explicit or uniquely detected configuration directory.
def select_config(explicit=None, *, home=None, platform=None, environ=None):
    home=Path(home or Path.home()).resolve()
    if explicit:
        p=Path(explicit).expanduser().absolute()
        candidates=[p]
    else:
        candidates=[p for p in config_candidates(home,platform,environ) if recognized_config(p)]
    if not candidates:
        raise ValueError("No initialized OrcaSlicer configuration found. Open OrcaSlicer, complete setup, close it, then retry. Use Help > Show Configuration Folder to find a custom directory.")
    if len(candidates)!=1:
        raise ValueError("Multiple OrcaSlicer configuration folders found. Use --config with the exact folder from Help > Show Configuration Folder:\n"+"\n".join(map(str,candidates)))
    p=candidates[0]
    if any(q.is_symlink() for q in (p,*p.parents)):
        raise ValueError(f"Linked configuration path refused: {p}")
    if not p.resolve().is_relative_to(home):
        raise ValueError("Only configurations inside your home folder are supported. Do not run as root.")
    if not recognized_config(p):
        raise ValueError(f"Not an initialized OrcaSlicer configuration folder: {p}")
    return p

# Return the active configuration directory for this session.
def active_config():
    return CONFIG_OVERRIDE if CONFIG_OVERRIDE is not None else select_config()

# ============================================================
# BACKUP AND PLUGIN DATA PATHS
# ============================================================

# Resolve the platform-specific backup and log directory.
def backup_home(home=None, platform=None):
    home=Path(home or Path.home());platform=platform or sys.platform
    if platform=="darwin":return home/"Library/Application Support/Project Howe"
    return home/".local/share/Project Howe"

# Resolve the directory used for plugin data.
def plugin_data_home():
    # Match the unchanged beta.4 plugin precisely, including its POSIX fallback.
    return Path(os.environ.get("LOCALAPPDATA",str(Path.home())))

# ============================================================
# ORCASLICER PROCESS DETECTION
# ============================================================

# Check whether an OrcaSlicer process is running.
def orca_running():
    """True: running, False: not detected, None: process check unavailable."""
    try:
        result=subprocess.run(["ps","-A","-o","comm="],capture_output=True,text=True,timeout=10,check=True)
        return any("orca" in line.casefold() and "slicer" in line.casefold()
                   for line in result.stdout.splitlines())
    except (OSError,subprocess.SubprocessError):return None
