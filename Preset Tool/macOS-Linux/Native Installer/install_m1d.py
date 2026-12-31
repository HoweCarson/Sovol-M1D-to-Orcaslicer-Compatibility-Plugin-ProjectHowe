# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Experimental M1D native vendor installer; no user preset changes."""
from __future__ import annotations
import csv, datetime as dt, hashlib, io, json, os, queue, subprocess, tempfile, threading, time, uuid
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import platform_paths as platform

HERE=Path(__file__).resolve().parent
MANIFEST=json.loads((HERE/"manifest.json").read_text())
FILES=MANIFEST["files"]
ORIGINAL=MANIFEST["original_sha256"]
PATCHED=MANIFEST["patched_sha256"]
APP_VERSION="0.1.4"
FIRST_TIME_VENDOR_WARNING=(
    "It looks like you just installed OrcaSlicer or have never used a Sovol printer in OrcaSlicer. "
    "No backup of existing active Sovol presets is available.\n\n"
    "Continue with the installation? Select Yes only if you just installed OrcaSlicer or have never "
    "used a Sovol printer in OrcaSlicer. Otherwise, select No."
)

# ============================================================
# FILE INTEGRITY AND PACKAGE VALIDATION
# ============================================================

# Calculate the SHA-256 hash of supplied file contents.
def digest(data):return hashlib.sha256(data).hexdigest()

# Read the requested file or return no data when absent.
def read(path):
    if path.is_symlink():raise ValueError(f"Symbolic link not supported: {path}")
    if path.exists() and not path.is_file():raise ValueError(f"Not a regular file: {path}")
    return path.read_bytes() if path.is_file() else None

# Check whether OrcaSlicer is running before a transaction.
def running():
    return platform.orca_running()

# Write or remove a file using a bounded atomic transaction.
def atomic(path,data):
    if data is None:
        path.unlink(missing_ok=True);return
    path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".m1d-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

# Verify all bundled vendor files against the expected hashes.
def verify_package():
    ret={}
    for rel,h in FILES.items():
        p=HERE/rel
        data=read(p)
        if data is None or digest(data)!=h:raise ValueError(f"Package file missing or corrupt: {rel}")
        ret[rel]=data
    return ret

# ============================================================
# VENDOR INSTALLATION PREVIEW
# ============================================================

# Preview installation of the supported native vendor revision.
def plan(resource,system,progress=lambda message:None,*,allow_missing_active=False):
    """Only patch exact base supplied by user; never replace another version or its JSON index."""
    # Never modify macOS application bundles, AppImages or installed resources.
    from plugin_install import checked_path
    sysdir=checked_path(system)
    if sysdir != checked_path(platform.active_config()/ "system"):
        raise ValueError("Only the selected active user cache may be modified.")
    if allow_missing_active:raise ValueError("First-time vendor creation is not supported on macOS/Linux. Enable a stock Sovol printer in OrcaSlicer first.")
    if not (sysdir/"Sovol.opc").is_file():raise ValueError("Active Sovol.opc is missing. Enable a stock Sovol printer, close OrcaSlicer and retry. Or uncheck the printer and install only the plugin.")
    roots=[sysdir]
    progress("Verifying bundled OPC and assets…")
    changes=[];payload=verify_package()
    for root in roots:
        progress(f"Checking vendor files: {root}")
        if (root/"Sovol.json").exists() or (root/"Sovol.json").is_symlink():raise ValueError(f"JSON vendor index exists: {root/'Sovol.json'}. Do not replace a mixed-format vendor automatically.")
        existing=read(root/"Sovol.opc")
        if existing is None or digest(existing) not in (ORIGINAL,PATCHED):
            raise ValueError(f"Unsupported Sovol.opc: {root}. No changes made. This release needs the exact vendor cache 2.4.0.11 supplied for testing.")
        # Assets first, cache last. Do not overwrite unrelated vendor resources.
        for rel in [x for x in payload if x!="Sovol.opc"]+["Sovol.opc"]:
            path=checked_path(root/rel)
            if path.parent.is_symlink():raise ValueError(f"Symlink folder: {path.parent}")
            before=read(path);after=payload[rel]
            if before!=after:changes.append((path,before,after))
    return roots,changes

# Check whether the preview creates a new active vendor cache.
def first_time_install(changes,system):
    """A preview will create a previously absent active vendor cache."""
    active=system.resolve()/"Sovol.opc"
    return any(p==active and old is None and new is not None for p,old,new in changes)


# ============================================================
# PROCESS CHECK AND PRINTER LIST CACHE
# ============================================================

# Require OrcaSlicer to be closed before changing its files.
def require_closed():
    state=running()
    if state is None:raise ValueError("Could not verify whether OrcaSlicer is closed (process check failed or timed out). Close OrcaSlicer and retry.")
    if state:raise ValueError("Completely close OrcaSlicer before making changes.")

# Locate the generated printer-selection cache.
def wizard_cache_path(system):
    return system.parent/"cache"/"wizard_profile_data.json"

# Inspect the current printer-selection cache.
def wizard_cache_status(system):
    path=wizard_cache_path(system)
    try:
        if path.parent.is_symlink() or path.is_symlink():
            return "Printer-list cache uses a link; inspect it manually."
        data=read(path)
        if data is None:return "Printer-list cache absent; Orca will rebuild it."
        cache=json.loads(data)
        profile=cache["profile"]
        if cache["format"]!=1:raise ValueError("Unknown cache format")
        model=any(m.get("model")=="Sovol M1D" and m.get("vendor")=="Sovol" and "0.4" in m.get("nozzle_diameter","").split(";") for m in profile["model"])
        machine=any(m.get("model")=="Sovol M1D" and m.get("nozzle")=="0.4" for m in profile["machine"].values())
        if model and machine:return "Printer-list cache contains the M1D."
        return "Printer-list cache is missing the M1D. Click Install to refresh it."
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        return "Printer-list cache could not be checked. Click Install to refresh it."

# Refresh the generated printer list after installing or restoring vendor files.
def refresh_wizard_cache(system,progress=lambda message:None):
    # v2.5.4 keys this derived list by vendor versions, not file content.
    # Do not restore a previous cache: always let Orca rebuild it.
    progress("Checking that OrcaSlicer is closed before refreshing the printer list…")
    require_closed()
    path=wizard_cache_path(system)
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError(f"Printer-list cache uses a symbolic link: {path}")
    if not path.exists():
        progress("Printer-list cache absent; Orca will rebuild it.")
        return None
    if not path.is_file():raise ValueError(f"Not a regular cache file: {path}")
    saved=path.with_name(f"wizard_profile_data.{dt.datetime.now():%Y%m%d_%H%M%S}.{uuid.uuid4().hex[:8]}.backup.json")
    path.rename(saved)
    progress(f"Printer-list cache backed up to {saved}; Orca will rebuild it.")
    return saved

# Commit the verified changes and refresh the printer list.
def transaction_and_refresh(changes,backup_home,system,progress=lambda message:None):
    # Refresh even if vendor files were previously installed. An inability to
    # rename a generated cache must not undo a successfully verified transaction.
    require_closed()
    backup=transaction(changes,backup_home,progress)
    try:
        refresh_wizard_cache(system,progress)
    except (OSError,ValueError) as exc:
        warning=f"Could not refresh the printer list: {exc}. Close OrcaSlicer and retry, or rename {wizard_cache_path(system)} manually."
        progress(warning)
        return backup,warning
    return backup,None

# ============================================================
# BACKUP AND ATOMIC FILE TRANSACTIONS
# ============================================================

# Apply file changes with backups and rollback on failure.
def transaction(changes,backup_home,progress=lambda message:None):
    if not changes:return None
    progress("Checking that OrcaSlicer is closed…")
    require_closed()
    progress("Checking write permissions and existing files…")
    # Preflight permission in all roots before any write to installed data.
    for p,before,after in changes:
        parent=p.parent
        while not parent.exists():parent=parent.parent
        fd,tmp=tempfile.mkstemp(prefix=".m1d-check-",dir=parent);os.close(fd);os.unlink(tmp)
        if read(p)!=before:raise ValueError(f"File changed since preview: {p}")
    progress("Creating backup before any vendor changes…")
    backup_home.mkdir(parents=True,exist_ok=True)
    backup=Path(tempfile.mkdtemp(prefix="M1D_vendor_"+dt.datetime.now().strftime("%Y%m%d_%H%M%S")+"_",
                                dir=backup_home))
    rows=[]
    for i,(p,before,after) in enumerate(changes):
        name=f"{i:02d}.original" if before is not None else None
        if name:(backup/name).write_bytes(before)
        rows.append({"path":str(p),"backup":name,"old_hash":digest(before) if before is not None else None,"new_hash":digest(after) if after is not None else None})
    (backup/"restore.json").write_text(json.dumps(rows,indent=2),encoding="utf-8")
    progress(f"Backup saved: {backup}")
    done=[]
    try:
        # Recheck before the first mutation, then at most once per second.
        # Repeatedly launching process checks for each small file was unnecessarily slow.
        last_check=None
        for i,(p,before,after) in enumerate(changes,1):
            if last_check is None or time.monotonic()-last_check>=1:
                progress(f"Checking OrcaSlicer before file {i} of {len(changes)}…")
                require_closed()
                last_check=time.monotonic()
            progress(f"Updating file {i} of {len(changes)}: {p.name}")
            if read(p)!=before:raise ValueError(f"File changed since preview: {p}")
            atomic(p,after);done.append((p,before,after))
        progress("Verifying written files…")
        for p,_,after in changes:
            if read(p)!=after:raise ValueError(f"Verification failed: {p}")
    except Exception as ex:
        progress("An error occurred; restoring files changed in this transaction…")
        problems=[]
        for p,before,after in reversed(done):
            try:
                if read(p)!=after:raise ValueError("changed after write")
                atomic(p,before)
            except Exception as e:problems.append(f"{p}: {e}")
        if problems:raise RuntimeError(f"Install failed: {ex}\nRollback incomplete: {problems}\nBackup: {backup}") from ex
        raise RuntimeError(f"Install failed and changes rolled back: {ex}\nBackup: {backup}") from ex
    progress("File verification complete.")
    return backup

# Build a restoration plan from a validated backup manifest.
def restore_plan(backup,progress=lambda message:None):
    progress("Checking backup and installed files…")
    rows=json.loads((backup/"restore.json").read_text(encoding="utf-8"))
    changes=[]
    for row in reversed(rows):
        p=Path(row["path"])
        original=read(backup/row["backup"]) if row["backup"] else None
        if (digest(original) if original is not None else None)!=row["old_hash"]:raise ValueError(f"Backup corrupt: {p}")
        current=read(p);hash_=digest(current) if current is not None else None
        if hash_==row["old_hash"]:continue
        if hash_!=row["new_hash"]:raise ValueError(f"File changed after installation: {p}. Restore stopped; contact support.")
        changes.append((p,current,original))
    return changes

# ============================================================
# BACKGROUND WORKER
# ============================================================

class Worker:
    """Run blocking work off the Tk thread. Only messages cross the queue."""

    # Initialize the background work queue and thread state.
    def __init__(self):
        self.events=queue.Queue()
        self.thread=None

    # Start the requested worker and queue status or result messages.
    def start(self,job):
        if self.thread is not None:raise RuntimeError("Another operation is running.")
        self.events=queue.Queue()

        # Execute a requested operation and report its result through the interface.
        def run():

            # Queue a progress message for the interface.
            def report(message):self.events.put(("status",str(message)))
            try:
                self.events.put(("done",job(report)))
            except Exception as exc:self.events.put(("error",exc))
        # Do not terminate the transaction if the GUI unexpectedly closes.
        self.thread=threading.Thread(target=run,daemon=False,name="M1D-installer")
        self.thread.start()

    # Wait for a completed worker and clear the thread reference.
    def finish(self):
        # Called after a terminal message was received. No I/O here.
        if self.thread:self.thread.join()
        self.thread=None


if __name__=="__main__":
    raise SystemExit("Run preset_tool.py instead.")
