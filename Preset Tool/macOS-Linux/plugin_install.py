# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Local plugin discovery/installation in Orca 2.5.4; never grants permissions.
Metadata is read as text; the plugin is never imported or executed by this tool.
"""
from __future__ import annotations
import ast, json, os, re, stat
from pathlib import Path
from dataclasses import dataclass
import platform_paths as platform

FILENAME='OrcaSlicer_M1D_Compatibility.py'
NAME='OrcaSlicer-M1D Compatibility Plugin'
SIDECAR='.install_state.json'
VERSION_PATTERN=re.compile(r'^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z.-]+)?$')

# ============================================================
# PLUGIN INSTALLATION PLAN
# ============================================================

@dataclass(frozen=True)
class PluginPlan:
    version:str
    action:str
    detail:str
    changes:tuple
    root:Path|None=None


# ============================================================
# VERSION AND METADATA
# ============================================================

# Convert a plugin version into a comparable release key.
def version_key(s):
    m=VERSION_PATTERN.fullmatch(s)
    if not m:raise ValueError(f'Unsupported plugin version: {s!r}')
    parts=tuple((0,int(x)) if x.isdigit() else (1,x) for x in (m[4] or '').split('.') if x)
    return (int(m[1]),int(m[2]),int(m[3]),m[4] is None,parts)


# Read and validate the plugin's declared metadata without executing it.
def metadata(data):
    text=data.decode('utf-8-sig')
    m=re.search(r'(?ms)^# /// script\s*\n(.*?)^# ///\s*$', text)
    if not m:raise ValueError('Plugin is missing its PEP 723 script metadata.')
    section=False;values={}
    for line in m.group(1).splitlines():
        line=line.removeprefix('#').strip()
        if line.startswith('['):section=line=='[tool.orcaslicer.plugin]';continue
        if not section:continue
        hit=re.fullmatch(r'(name|version)\s*=\s*("[^"\n]*"|\'[^\'\n]*\')',line)
        if hit:
            if hit[1] in values:raise ValueError(f'Duplicate plugin field: {hit[1]}')
            values[hit[1]]=ast.literal_eval(hit[2])
    if values.get('name')!=NAME:raise ValueError(f'Plugin name must be {NAME}.')
    version=values.get('version','');version_key(version)
    return version


# ============================================================
# FILESYSTEM AND INSTALLATION STATE
# ============================================================

# Validate an expected filesystem path before using it.
def checked_path(p):
    # Refuse symlinks/junctions anywhere within the checked path, including dangling ones.
    p=Path(p).absolute()
    for item in (p,*p.parents):
        if item.is_symlink() or (hasattr(item,'is_junction') and item.is_junction()):raise ValueError(f'Linked path refused: {item}')
        if os.name=='nt':
            try:attrs=getattr(item.lstat(),'st_file_attributes',0)
            except FileNotFoundError:continue
            if attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT:raise ValueError(f'Reparse point refused: {item}')
    return p


# Read the requested file or return no data when absent.
def read(p):
    checked_path(p)
    if p.exists() and not p.is_file():raise ValueError(f'Not a regular file: {p}')
    return p.read_bytes() if p.is_file() else None


# Read and validate the installed plugin state.
def state(data):
    if data is None:return None
    obj=json.loads(data)
    if not isinstance(obj,dict):raise ValueError('Plugin state is not a JSON object.')
    if obj.get('cloud_uuid') or obj.get('installed_from','local')!='local':raise ValueError('This is not a local plugin. Manage it in OrcaSlicer.')
    if obj.get('plugin_name',NAME)!=NAME:raise ValueError('Plugin state belongs to a different plugin.')
    return obj


# Build installation metadata without automatically granting permissions.
def new_state(version,enabled):
    # Mirrors the fresh-install sidecar schema. No grants, not even full access.
    return (json.dumps({'installed_from':'local','installed_version':version,'plugin_name':NAME,'enabled':bool(enabled),
        'permissions':{'fs_read':[],'fs_readwrite':[],'network_http':[],'network_socket':[],'process':[],'threading':False,'events':[],'full_access':False},'capabilities':[]},indent=2)+'\n').encode('utf-8')


# ============================================================
# INSTALLATION PREVIEW
# ============================================================

# Preview the plugin installation or update without writing files.
def plan(bundle,config,activate=True,*,force=False):
    bundle=checked_path(bundle);root=checked_path(config/'orca_plugins')
    src=bundle/FILENAME;payload=read(src)
    if payload is None:return PluginPlan('', 'missing', f'{FILENAME} is missing from the Plugin folder.', ())
    files=[p for p in bundle.iterdir() if p.is_file() and p.suffix.lower() in ('.py','.whl')]
    if len(files)!=1:raise ValueError('Keep exactly one plugin entry file in Plugin/.')
    ver=metadata(payload)
    # The user data directory need not exist before Orca's first launch.
    # Preview must stay read-only; the confirmed transaction creates only the
    # plugin's parent directories. Orca creates its own settings on first run.
    for directory in (root.parent,root):
        if directory.exists() and not directory.is_dir():
            raise ValueError(f'Expected an OrcaSlicer directory, found a file: {directory}')
    found=[]
    if root.exists():
        for d in root.iterdir():
            if not d.is_dir() or d.name.startswith(('.', '__')) or d.name in ('_subscribed','_data'):continue
            # Never descend into linked folders or cloud subscriptions.
            if d.is_symlink() or (hasattr(d,'is_junction') and d.is_junction()):continue
            for entry in d.iterdir():
                if not entry.is_file() or entry.suffix.lower()!='.py':continue
                if entry.name.casefold()==FILENAME.casefold():found.append((d,entry));continue
                # Detect renamed copies with the same plugin metadata. Do not overwrite them.
                try: metadata(read(entry))
                except (ValueError,UnicodeError,OSError):continue
                raise ValueError(f'A renamed M1D plugin already exists: {entry}. Remove/deactivate the duplicate in Orca before installing.')
    if len(found)>1:raise ValueError('Multiple local M1D plugin copies found. Resolve duplicates in OrcaSlicer first.')
    if found:
        d,entry=found[0]
        if entry.name!=FILENAME:raise ValueError(f'Unexpected plugin filename: {entry.name}. Reinstall with the exact filename.')
        if any(x!=entry and x.is_file() and x.suffix.lower() in ('.py','.whl') for x in d.iterdir()):raise ValueError(f'Multiple plugin entry files in {d}. No changes made.')
    else:
        d=root/FILENAME;entry=d/FILENAME
        if d.exists() and any(d.iterdir()):raise ValueError(f'Plugin folder in use or unrecognized: {d}')
    checked_path(d)
    existing=read(entry);side=d/SIDECAR;old_state=read(side);parsed=state(old_state)
    if existing is not None:
        oldver=metadata(existing)
        if version_key(oldver)>version_key(ver):
            if not force:
                return PluginPlan(ver,'newer',f'Installed v{oldver} compares newer than bundled v{ver}. Preserved. Enable Force plugin install to replace it.',(),d)
            action='force'
            detail=(f'Force install: replace installed v{oldver} with bundled v{ver} '
                    '(compares older). The installed plugin will be backed up; permissions must be reapproved.')
            return PluginPlan(ver,action,detail,((side,old_state,new_state(ver,activate)),(entry,existing,payload)),d)
        if version_key(oldver)==version_key(ver):
            if existing!=payload:raise ValueError(f'Same version v{ver} has different bytes. Keep the existing build; increment the bundled version before updating.')
            # No reinstall or permission reset for identical existing files.
            if parsed is None:
                return PluginPlan(ver,'register',f'v{ver} present without activation state; register local plugin.',((side,None,new_state(ver,activate)),),d)
            return PluginPlan(ver,'same',f'v{ver} already installed; permissions and activation preserved.',(),d)
        action='update';detail=f'Update installed v{oldver} to v{ver}; permissions must be reapproved.'
    else:
        if old_state is not None:raise ValueError('Orphaned plugin state exists. Resolve it in OrcaSlicer before installing.')
        action='install';detail=f'Install local v{ver}; user must approve permissions in OrcaSlicer.'
    return PluginPlan(ver,action,detail,((side,old_state,new_state(ver,activate)),(entry,existing,payload)),d)


# ============================================================
# DEBUG SESSION LOCK HANDLING
# ============================================================

# Locate the plugin's known debug session lock.
def session_lock_path(local_appdata=None):
    """Only the M1D plugin's known debug-session lock, never its log files."""
    base = Path(local_appdata if local_appdata is not None else platform.plugin_data_home())
    lock = checked_path(base / 'OrcaSlicer-M1D' / 'logs' / 'session.lock')
    if lock.exists() and not lock.is_file():
        raise ValueError(f'Unexpected M1D session lock path (not a regular file): {lock}')
    return lock


# Inspect whether a session lock is present.
def lock_preview(local_appdata=None):
    lock = session_lock_path(local_appdata)
    if lock.is_file():
        return 'M1D session.lock found; check that no live process holds it.'
    return 'No M1D session.lock found.'


# Clear an unused plugin session lock during installation.
def clear_session_lock(require_closed, local_appdata=None):
    """POSIX flock locks are released on process exit. Never unlink a lock inode."""
    import fcntl
    require_closed()
    lock=session_lock_path(local_appdata)
    if not lock.exists():return 'No M1D session.lock found.'
    with lock.open('rb') as fh:
        try:fcntl.flock(fh,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as e:raise OSError('M1D session lock is active or unavailable. Close OrcaSlicer and retry.') from e
    return 'M1D session lock available; lock file and debug logs retained.'
