# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Experimental M1D native vendor installer; no user preset changes."""
from __future__ import annotations
import csv, datetime as dt, hashlib, io, json, os, queue, subprocess, tempfile, threading, time, uuid
from pathlib import Path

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
    if os.name!="nt":return False
    try:
        p=subprocess.run(["tasklist","/FO","CSV","/NH"],capture_output=True,text=True,timeout=10,check=True,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        return any(r and "orca" in r[0].casefold() and "slicer" in r[0].casefold() for r in csv.reader(io.StringIO(p.stdout)))
    except (OSError,subprocess.SubprocessError):return None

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
    res=resource.resolve();sysdir=system.resolve()
    if res.name.casefold()!="profiles":raise ValueError("Select OrcaSlicer's resources/profiles folder.")
    if not (res/"Sovol.opc").is_file():raise ValueError(f"Sovol.opc not found: {res}")
    roots=[res]
    if sysdir!=res:
        roots.append(sysdir)
    progress("Verifying bundled OPC and assets…")
    changes=[];payload=verify_package()
    for root in roots:
        progress(f"Checking vendor files: {root}")
        if (root/"Sovol.json").exists() or (root/"Sovol.json").is_symlink():raise ValueError(f"JSON vendor index exists: {root/'Sovol.json'}. Do not replace a mixed-format vendor automatically.")
        existing=read(root/"Sovol.opc")
        if existing is None and root==sysdir and root!=res:
            if not allow_missing_active:
                raise ValueError("The active Sovol vendor is not installed yet. First-time installation requires explicit confirmation.")
            # New active files are recorded as absent in the transaction backup.
            # The exact factory OPC was already verified above.
            progress("No active Sovol OPC found; first-time installation requires confirmation.")
        elif existing is None or digest(existing) not in (ORIGINAL,PATCHED):
            raise ValueError(f"Unsupported Sovol.opc: {root}. No changes made. This release needs the exact vendor cache 2.4.0.11 supplied for testing.")
        # Assets first, cache last. Do not overwrite unrelated vendor resources.
        for rel in [x for x in payload if x!="Sovol.opc"]+["Sovol.opc"]:
            path=root/rel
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
    if state is None:raise ValueError("Could not verify whether OrcaSlicer is closed (Windows process check failed or timed out). Close OrcaSlicer and retry.")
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
        # Repeatedly launching tasklist for each small file was unnecessarily slow.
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

# ============================================================
# ORCASLICER INSTALLATION DISCOVERY
# ============================================================

# Locate the installed OrcaSlicer resources directory.
def find_resource(progress=lambda message:None):
    progress("Looking for the OrcaSlicer installation…")
    res_candidates=[]
    for env in ("ProgramFiles","ProgramFiles(x86)","LOCALAPPDATA"):
        if os.environ.get(env):
            base=Path(os.environ[env])
            if env=="LOCALAPPDATA":base=base/"Programs"
            try:res_candidates.extend(p/"resources/profiles" for p in base.iterdir() if p.is_dir() and "orca" in p.name.casefold() and "slicer" in p.name.casefold())
            except OSError:pass
    return next((p for p in res_candidates if (p/"Sovol.opc").is_file()),None)

# ============================================================
# STANDALONE INSTALLER INTERFACE
# ============================================================

# Construct the standalone tool interface and connect its callbacks.
def gui():
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    if os.name!="nt":raise RuntimeError("This installer targets Windows OrcaSlicer 2.5.4.")
    root=tk.Tk();root.title(f"Project Howe — M1D Native Presets v{APP_VERSION} (experimental)");root.geometry("760x420");root.minsize(650,385)
    root.columnconfigure(0,weight=1)
    res=tk.StringVar()
    system=Path(os.environ["APPDATA"])/"OrcaSlicer/system"
    backups=Path(os.environ.get("LOCALAPPDATA",str(Path.home())))/"Project Howe/M1D Vendor Backups"
    log_path=backups/"installer.log"
    status=tk.StringVar(value="Close OrcaSlicer before installing. Your existing user presets will not be changed.")
    box=ttk.Frame(root,padding=20);box.grid(sticky="nsew");box.columnconfigure(0,weight=1)
    ttk.Label(box,text="Install native M1D presets",font=("Segoe UI",19,"bold")).grid(row=0,column=0,columnspan=2,sticky="w")
    ttk.Label(box,text="OrcaSlicer 2.5.4 • Sovol OPC 2.4.0.11 • Seven 0.4 mm nozzles",wraplength=690).grid(row=1,column=0,columnspan=2,sticky="w",pady=(4,16))
    ttk.Label(box,text="OrcaSlicer resources/profiles folder").grid(row=2,column=0,columnspan=2,sticky="w")
    path_input=ttk.Entry(box,textvariable=res);path_input.grid(row=3,column=0,sticky="ew",pady=(4,12))

    # Select the required configuration or resources folder.
    def browse():
        v=filedialog.askdirectory(title="Select the resources/profiles folder",initialdir=res.get() or str(Path.home()))
        if v:res.set(v)
    browse_btn=ttk.Button(box,text="Browse…",command=browse);browse_btn.grid(row=3,column=1,padx=(8,0),pady=(4,12))
    ttk.Label(box,text=f"Active vendor folder: {system}",wraplength=690).grid(row=4,column=0,columnspan=2,sticky="w",pady=(0,12))
    ttk.Label(box,textvariable=status,wraplength=690).grid(row=5,column=0,columnspan=2,sticky="w",pady=(0,10))
    progressbar=ttk.Progressbar(box,mode="indeterminate");progressbar.grid(row=6,column=0,columnspan=2,sticky="ew",pady=(0,14))
    actions=ttk.Frame(box);actions.grid(row=7,column=0,columnspan=2,sticky="ew");actions.columnconfigure(0,weight=1)
    worker=Worker()
    busy=False

    # Append a message to the tool's diagnostic log.
    def log(message):
        # Log is diagnostic only; log failures must never interrupt rollback.
        try:
            backups.mkdir(parents=True,exist_ok=True)
            with log_path.open("a",encoding="utf-8") as f:f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} [{APP_VERSION}] {message}\n")
        except OSError:pass

    # Enable or disable controls while work is running.
    def set_busy(value):
        nonlocal busy
        busy=value
        for widget in (path_input,browse_btn,check_btn,restore_btn,install_btn):
            widget.configure(state="disabled" if value else "normal")
        if value:progressbar.start(12)
        else:progressbar.stop();progressbar.configure(value=0)

    # Close the installer only when no operation is active.
    def close():
        if busy:
            # Do not allow closing in the middle of a multi-file transaction.
            root.bell()
            status.set("Please wait for the current operation to finish before closing.")
        else:root.destroy()
    root.protocol("WM_DELETE_WINDOW",close)

    # Report or return an error without continuing the operation.
    def fail(exc):
        if isinstance(exc,PermissionError):
            status.set("Permission denied. Run the launcher as administrator using your same Windows account.")
            messagebox.showerror("Permission needed",status.get()+f"\n\n{exc}",parent=root)
        else:
            status.set("Operation stopped. See the error message and installer log for details.")
            messagebox.showerror("Operation stopped",str(exc),parent=root)

    # Start an operation and schedule callbacks to process its results.
    def start_job(job,on_success):
        if busy:return
        set_busy(True)
        worker.start(job)

        # Read background results and dispatch them on the interface thread.
        def poll():
            while True:
                try:kind,value=worker.events.get_nowait()
                except queue.Empty:break
                if kind=="status":
                    status.set(value)
                else:
                    worker.finish();set_busy(False)
                    if kind=="error":fail(value)
                    else:on_success(value)
                    return
            root.after(60,poll)
        root.after(60,poll)

    # Wrap background work to report progress and errors.
    def traced(job):

        # Execute a requested operation and report its result through the interface.
        def run(report):

            # Forward a progress message to the interface or log.
            def step(message):
                report(message);log(message)
            try:return job(step)
            except Exception as exc:log(f"ERROR: {type(exc).__name__}: {exc}");raise
        return run

    # Read and validate the selected resources directory.
    def get_resource():
        value=res.get().strip()
        if not value:
            messagebox.showwarning("Folder needed","Select the resources/profiles folder first.",parent=root)
            return None
        return Path(value)

    # Check the current installation without applying changes.
    def check():
        resource=get_resource()
        if resource is None:return

        # Inspect vendor changes and the generated printer-list status.
        def inspect(report):
            _,changes=plan(resource,system,report,allow_missing_active=True)
            return changes,wizard_cache_status(system) if not changes else ""

        # Display the result of the completed operation.
        def done(result):
            changes,cache_status=result
            status.set("Native M1D vendor files are fully installed and verified. "+cache_status if not changes else
                       f"{len(changes)} files still need installation or repair. No files were changed."+
                       (" No active Sovol preset bundle found; first-time installation requires confirmation." if first_time_install(changes,system) else ""))
            log(status.get())
        start_job(traced(inspect),done)

    # Preview and confirm installation of the selected components.
    def install():
        resource=get_resource()
        if resource is None:return

        # Prepare the requested changes for review before applying them.
        def preview(report):
            report("Checking that OrcaSlicer is closed…")
            require_closed()
            return plan(resource,system,report,allow_missing_active=True)

        # Ask for user approval before committing the previewed operation.
        def confirm(result):
            roots,changes=result
            if changes:
                status.set(f"{len(changes)} files will be updated. Waiting for confirmation.")
                first_time=first_time_install(changes,system)
                summary=f"Back up and install {len(changes)} files in:\n"+"\n".join(map(str,roots))+"\n\nThe generated printer list will also be refreshed. No user printer, filament or process files will be modified."
                if first_time:summary=FIRST_TIME_VENDOR_WARNING
                if not messagebox.askyesno("First-time Sovol installation" if first_time else "Install native M1D",summary,parent=root,default="no" if first_time else "yes"):
                    status.set("Cancelled. No vendor files were changed.");return

            # Display the result and any warnings from the completed transaction.
            def complete(result):
                backup,warning=result
                details=f"\n\nVendor backup: {backup}" if backup else "\n\nVendor files already verified; no vendor changes needed."
                if warning:
                    status.set("Vendor files verified, but the printer list was not refreshed.")
                    messagebox.showwarning("Printer list needs refresh",status.get()+details+"\n\n"+warning,parent=root)
                else:
                    status.set("Installation verified. Printer list ready to rebuild. Open OrcaSlicer and enable Sovol M1D 0.4 nozzle.")
                    messagebox.showinfo("Ready",status.get()+details,parent=root)
            # Even a previous successful installation needs the generated list refreshed.
            # Recheck the approved changes and apply the transaction.
            def apply(report):
                _,fresh=plan(resource,system,report,allow_missing_active=first_time_install(changes,system))
                if fresh!=changes:raise ValueError("Vendor files changed since preview. No changes made; preview again.")
                return transaction_and_refresh(changes,backups,system,report)
            start_job(traced(apply),complete)
        start_job(traced(preview),confirm)

    # Select and preview restoration of an existing backup.
    def restore():
        v=filedialog.askdirectory(title="Select the M1D backup folder",initialdir=str(backups) if backups.exists() else str(Path.home()),parent=root)
        if not v:return

        # Ask for user approval before committing the previewed operation.
        def confirm(changes):
            if not messagebox.askyesno("Restore original vendor",f"Restore {len(changes)} files from this backup and refresh the printer list?",parent=root):
                status.set("Restore cancelled. No vendor files were changed.");return

            # Display the result and any warnings from the completed transaction.
            def complete(result):
                _,warning=result
                if warning:
                    status.set("Selected vendor backup restored; printer list refresh failed.")
                    messagebox.showwarning("Printer list needs refresh",warning,parent=root)
                else:status.set("Selected vendor backup restored and verified. Printer list ready to rebuild.")
            start_job(traced(lambda report:transaction_and_refresh(changes,backups,system,report)),complete)
        start_job(traced(lambda report:restore_plan(Path(v),report)),confirm)

    check_btn=ttk.Button(actions,text="Check status",command=check);check_btn.grid(row=0,column=0,sticky="w")
    restore_btn=ttk.Button(actions,text="Restore backup…",command=restore);restore_btn.grid(row=0,column=1,padx=(8,8))
    install_btn=ttk.Button(actions,text="Install",command=install);install_btn.grid(row=0,column=2,sticky="e")

    # Display the automatically detected installation path.
    def detected(path):
        if path:res.set(str(path))
        status.set("Click Check status to verify a previous installation, or Install to continue.")
    root.after(40,lambda:start_job(traced(find_resource),detected))
    root.mainloop()

if __name__=="__main__":
    gui()
