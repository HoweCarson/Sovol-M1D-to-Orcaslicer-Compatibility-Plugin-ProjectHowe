# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Project Howe M1D Preset Tool — unified GUI, native installer and migrator.
Windows / OrcaSlicer 2.5.4 / 2.5.5. No plugin permissions are granted by this program.
"""
from __future__ import annotations
import json, os, sys, tempfile, subprocess, ctypes, datetime as dt
from pathlib import Path
BASE=Path(__file__).resolve().parent
sys.path.insert(0,str(BASE/'Native Installer'))
sys.path.insert(0,str(BASE/'Filament Migrator'))
import install_m1d as native
import m1d_filament_migrator as migrator
import plugin_install as pi
VERSION='1.2.8'
PALETTES={
 'light':{'accent':'#009688','bg':'#FFFFFF','fg':'#363636','muted':'#363636','line':'#F1F1F1','selected':'#E6F4F3','warning':'#DC2626','warning_border':'#D45B5B','on_accent':'#FFFFFF'},
 'dark':{'accent':'#00675B','bg':'#2B2B2B','fg':'#FAFAFA','muted':'#B2B3B5','line':'#36363B','selected':'#273130','warning':'#FF7777','warning_border':'#D45B5B','on_accent':'#FFFFFF'},
}
from guide_content import GUIDE_TOPICS, PERMISSIONS


# ============================================================
# CONFIGURATION AND BACKUP PATHS
# ============================================================

# Resolve OrcaSlicer configuration and Project Howe backup directories.
def account_paths():
    config=Path(os.environ['APPDATA'])/'OrcaSlicer'
    home=Path(os.environ['LOCALAPPDATA'])/'Project Howe'
    return config,home/'M1D Vendor Backups',home/'M1D Plugin Backups'


# Calculate a checksum for file contents when present.
def checksum(data):return native.digest(data) if data is not None else None

# Identify the exact previewed file changes by path and checksum.
def fingerprint(changes):return [[str(p),checksum(old),checksum(new)] for p,old,new in changes]

# Check file permissions before committing a transaction.
def preflight(changes):
    """Only request UAC before mutation; permission-denied afterward is not an elevation retry."""
    for p,old,_ in changes:
        pi.checked_path(p)
        if native.read(p)!=old:raise ValueError(f'File changed since preview: {p}')
        directory=p.parent
        while not directory.exists():directory=directory.parent
        fd,tmp=tempfile.mkstemp(prefix='.m1d-check-',dir=directory)
        os.close(fd);os.unlink(tmp)


# ============================================================
# BACKUP AND RESTORE
# ============================================================

# Validate backup manifest paths against the allowed restore destinations.
def safe_backup_rows(backup,allowed):
    """Validate manifest paths before native restore, including elevated worker use."""
    pi.checked_path(backup)
    manifest=backup/'restore.json';pi.checked_path(manifest)
    rows=json.loads(manifest.read_text(encoding='utf-8'))
    if not isinstance(rows,list) or not rows:raise ValueError('Backup is empty or invalid.')
    seen=set()
    for row in rows:
        p=pi.checked_path(Path(row['path']))
        if str(p).casefold() in seen or not allowed(p):raise ValueError(f'Unexpected backup path: {p}')
        seen.add(str(p).casefold())
        name=row['backup']
        if name is not None:
            if not isinstance(name,str) or Path(name).name!=name or not name.endswith('.original'):raise ValueError('Invalid backup file name.')
            pi.checked_path(backup/name)
    return rows


# Prepare a verified vendor backup restoration.
def vendor_restore(backup,resource,config):
    allowed={str(pi.checked_path(root/name)).casefold() for root in (resource,config/'system') for name in native.FILES}
    safe_backup_rows(backup,lambda p:str(p).casefold() in allowed)
    return native.restore_plan(backup)


# Prepare a verified plugin backup restoration.
def plugin_restore(backup,config):
    root=pi.checked_path(config/'orca_plugins')

    # Restrict the restore operation to known plugin files.
    def allowed(p):return p.parent.parent==root and p.name in (pi.FILENAME,pi.SIDECAR)
    rows=safe_backup_rows(backup,allowed)
    parents={Path(x['path']).parent for x in rows}
    if len(parents)!=1:raise ValueError('Plugin backup contains different plugin directories.')
    # If Orca has since changed the permission/activation sidecar, do not re-grant
    # old permissions. Restore only after confirming the installed byte hash.
    code=next((r for r in rows if Path(r['path']).name==pi.FILENAME),None)
    side=next((r for r in rows if Path(r['path']).name==pi.SIDECAR),None)
    if not code or not side:return native.restore_plan(backup)
    cp=Path(code['path']);sp=Path(side['path']);now=pi.read(cp);s_now=pi.read(sp)
    original=pi.read(backup/code['backup']) if code['backup'] else None
    s_old=pi.read(backup/side['backup']) if side['backup'] else None
    if checksum(original)!=code['old_hash'] or checksum(s_old)!=side['old_hash']:raise ValueError('Plugin backup is corrupt.')
    if checksum(now)==code['old_hash']:return []
    if checksum(now)!=code['new_hash']:raise ValueError('Plugin was changed or upgraded after this backup. Restore stopped.')
    pi.state(s_now)
    if original is None:after=None
    else:
        prior=pi.state(s_old) or {}
        after=pi.new_state(pi.metadata(original), prior.get('enabled',False) is True)
    return [(sp,s_now,after),(cp,now,original)]


# ============================================================
# VENDOR INSTALLATION AND PERMISSIONS
# ============================================================

# Apply the confirmed vendor transaction and refresh the printer list.
def run_vendor(resource,config,backup_home,changes,restore_from,progress,*,allow_missing_active=False):
    native.require_closed()
    if allow_missing_active and not restore_from:
        _,fresh=native.plan(resource,config/'system',progress,allow_missing_active=True)
        if fingerprint(fresh)!=fingerprint(changes):raise ValueError('Vendor files changed after preview. No changes made; preview again.')
    try:preflight(changes)
    except PermissionError:
        if os.name!='nt':raise
        progress('Administrator permission needed for native vendor files. Approve the Windows prompt using the same account…')
        return elevate_vendor(resource,config,backup_home,changes,restore_from,progress,allow_missing_active=allow_missing_active)
    return native.transaction_and_refresh(changes,backup_home,config/'system',progress)


# Launch only the confirmed vendor operation with Windows elevation.
def elevate_vendor(resource,config,backup_home,changes,restore_from,progress,*,allow_missing_active=False):
    """Only the vendor transaction is elevated. No GUI/plugin/migrator is run elevated."""
    from ctypes import wintypes as w
    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_=[('cbSize',w.DWORD),('fMask',ctypes.c_ulong),('hwnd',w.HWND),('lpVerb',w.LPCWSTR),('lpFile',w.LPCWSTR),('lpParameters',w.LPCWSTR),('lpDirectory',w.LPCWSTR),('nShow',ctypes.c_int),('hInstApp',w.HINSTANCE),('lpIDList',ctypes.c_void_p),('lpClass',w.LPCWSTR),('hkeyClass',w.HKEY),('dwHotKey',w.DWORD),('hIcon',w.HANDLE),('hProcess',w.HANDLE)]
    with tempfile.TemporaryDirectory(prefix='m1d-vendor-uac-') as d:
        request=Path(d)/'request.json';response=Path(d)/'result.json'
        request.write_text(json.dumps({'resource':str(resource),'config':str(config),'backup_home':str(backup_home),'expected':fingerprint(changes),'allow_missing_active':allow_missing_active,'restore':str(restore_from) if restore_from else None}),encoding='utf-8')
        info=SHELLEXECUTEINFOW();info.cbSize=ctypes.sizeof(info);info.fMask=0x00000040|0x00000400;info.lpVerb='runas';info.lpFile=sys.executable;info.lpParameters=subprocess.list2cmdline([str(Path(__file__).resolve()),'--vendor-helper',str(request)]);info.lpDirectory=str(BASE);info.nShow=0
        shell=ctypes.WinDLL('shell32',use_last_error=True);kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        shell.ShellExecuteExW.argtypes=[ctypes.POINTER(SHELLEXECUTEINFOW)];shell.ShellExecuteExW.restype=w.BOOL
        kernel.WaitForSingleObject.argtypes=[w.HANDLE,w.DWORD];kernel.WaitForSingleObject.restype=w.DWORD
        kernel.CloseHandle.argtypes=[w.HANDLE];kernel.CloseHandle.restype=w.BOOL
        if not shell.ShellExecuteExW(ctypes.byref(info)):raise OSError(ctypes.get_last_error(),'Administrator request canceled or failed. No elevated changes were made.')
        try:
            if kernel.WaitForSingleObject(info.hProcess,0xFFFFFFFF)!=0:raise RuntimeError('Could not wait for vendor installation. Check installer log and backup folder.')
        finally:kernel.CloseHandle(info.hProcess)
        if not response.exists():raise RuntimeError('Elevated helper did not return a result. Check the backup folder and installer log before retrying.')
        result=json.loads(response.read_text(encoding='utf-8'))
        if result.get('error'):raise RuntimeError(result['error'])
        progress('Elevated vendor operation finished.')
        return Path(result['backup']) if result.get('backup') else None,result.get('warning')


# Validate and carry out the approved elevated vendor request.
def elevated_helper(request):
    response=request.parent/'result.json'
    result={}
    try:
        data=json.loads(request.read_text(encoding='utf-8'));config,backups,_=account_paths()
        if Path(data['config']).resolve()!=config.resolve() or Path(data['backup_home']).resolve()!=backups.resolve():raise ValueError('Administrator account differs from the original user. Run using the same Windows account.')
        resource=pi.checked_path(Path(data['resource']))
        # Match precisely the selected supported resources folder. No other destinations.
        if resource.name.casefold()!='profiles' or resource.parent.name.casefold()!='resources':raise ValueError('Invalid OrcaSlicer profiles folder.')
        if data.get('restore'):
            backup=pi.checked_path(Path(data['restore']))
            if not backup.is_relative_to(backups.resolve()):raise ValueError('Elevated restoration requires a backup in the standard backup folder.')
            changes=vendor_restore(backup,resource,config)
        else:
            allow_missing=data.get('allow_missing_active',False)
            if not isinstance(allow_missing,bool):raise ValueError('Invalid first-time installation confirmation.')
            _,changes=native.plan(resource,config/'system',allow_missing_active=allow_missing)
        if fingerprint(changes)!=data['expected']:raise ValueError('Vendor files changed after preview. No changes made; preview again.')
        native.require_closed();back,warning=native.transaction_and_refresh(changes,backups,config/'system')
        result={'backup':str(back) if back else None,'warning':warning}
    except Exception as e:result={'error':str(e)}
    response.write_text(json.dumps(result),encoding='utf-8')
    return int('error' in result)


# ============================================================
# INTERFACE THEME
# ============================================================

# Determine the initial interface theme.
def preferred_theme():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize') as key:
            return 'light' if winreg.QueryValueEx(key,'AppsUseLightTheme')[0] else 'dark'
    except (ImportError,OSError):return 'light'


# Apply the selected palette to the interface and native widgets.
def apply_theme(root,style,p):
    if type(root).__module__.startswith('customtkinter.'):
        root.configure(fg_color=p['bg'])
    else:root.configure(background=p['bg'])
    style.theme_use('clam')
    style.configure('.',font=('Segoe UI',10),background=p['bg'],foreground=p['fg'],fieldbackground=p['bg'],bordercolor=p['line'],darkcolor=p['line'],lightcolor=p['line'],troughcolor=p['line'],selectbackground=p['selected'],selectforeground=p['fg'],insertcolor=p['fg'])
    style.configure('TFrame',background=p['bg']);style.configure('TLabel',background=p['bg'],foreground=p['fg'])
    style.configure('Heading.TLabel',font=('Segoe UI',20,'bold'),foreground=p['fg']);style.configure('Section.TLabel',font=('Segoe UI',12,'bold'),foreground=p['fg']);style.configure('Subtle.TLabel',foreground=p['muted']);style.configure('Warning.TLabel',foreground=p['warning'])
    style.configure('TButton',padding=(10,7),background=p['line'],foreground=p['fg']);style.map('TButton',background=[('active',p['selected'])],foreground=[('disabled',p['muted'])])
    style.configure('Primary.TButton',padding=(14,8),background=p['accent'],foreground=p['on_accent'],bordercolor=p['accent'],font=('Segoe UI',10,'bold'));style.map('Primary.TButton',background=[('disabled',p['line']),('active',p['accent'])],foreground=[('disabled',p['muted']),('!disabled',p['on_accent'])])
    style.configure('Home.TButton',padding=(24,26),font=('Segoe UI',15,'bold'),background=p['selected'],foreground=p['fg'],bordercolor=p['accent']);style.map('Home.TButton',background=[('active',p['line'])])
    for kind in ('TEntry','TCombobox','Spinbox'):
        style.configure(kind,fieldbackground=p['bg'],foreground=p['fg'],arrowcolor=p['fg'],background=p['line'],padding=4)
        style.map(kind,fieldbackground=[('readonly',p['bg'])],foreground=[('readonly',p['fg'])],bordercolor=[('focus',p['accent'])])
    style.configure('TCheckbutton',background=p['bg'],foreground=p['fg'],indicatorbackground=p['line'],indicatorcolor=p['accent'],padding=3);style.map('TCheckbutton',background=[('active',p['selected'])],indicatorcolor=[('selected',p['accent'])])
    style.configure('TNotebook',background=p['bg'],bordercolor=p['line']);style.configure('TNotebook.Tab',background=p['line'],foreground=p['fg'],padding=(16,8));style.map('TNotebook.Tab',background=[('selected',p['accent'])],foreground=[('selected',p['on_accent'])])
    style.configure('Treeview',background=p['bg'],fieldbackground=p['bg'],foreground=p['fg'],rowheight=26);style.configure('Treeview.Heading',background=p['line'],foreground=p['fg']);style.map('Treeview',background=[('selected',p['selected'])],foreground=[('selected',p['fg'])]);style.configure('Horizontal.TProgressbar',background=p['accent'],troughcolor=p['line'])
    root.option_add('*TCombobox*Listbox.background',p['bg']);root.option_add('*TCombobox*Listbox.foreground',p['fg']);root.option_add('*TCombobox*Listbox.selectBackground',p['selected']);root.option_add('*TCombobox*Listbox.selectForeground',p['fg'])


# ============================================================
# PRESET TOOL INTERFACE
# ============================================================

class App:

    # Build the main Preset Tool interface and connect its controls.
    def __init__(self,root,ui_factory=None):
        import tkinter as tk
        from tkinter import ttk,messagebox,filedialog
        self.root=root;self.tk=tk;self.ttk=ttk;self.msg=messagebox;self.dialog=filedialog
        self.config,self.vendor_backups,self.plugin_backups=account_paths();self.mode=preferred_theme();self.palette=dict(PALETTES[self.mode]);self.style=ttk.Style(root);apply_theme(root,self.style,self.palette)
        if ui_factory is None:
            from modern_ui import ModernUI
            ui_factory=ModernUI
        self.ui=ui_factory(root,PALETTES,self.mode)
        self.worker=native.Worker();self.busy=False;self.mig=None;self.page='home';self.report=[];self.logpath=self.vendor_backups.parent/'M1D Preset Tool.log'
        root.title(f'Project Howe — M1D Preset Tool v{VERSION}');root.geometry('900x720');root.minsize(760,610);root.columnconfigure(0,weight=1);root.rowconfigure(1,weight=1);root.protocol('WM_DELETE_WINDOW',self.close)
        top=ttk.Frame(root,padding=(18,10));top.grid(row=0,column=0,sticky='ew');top.columnconfigure(2,weight=1)
        self.home_btn=self.ui.button(top,text='‹ Home',command=lambda:self.show('home'));self.home_btn.grid(row=0,column=0,padx=(0,13))
        self.ui.logo(top,small=True).grid(row=0,column=1,padx=(0,7))
        ttk.Label(top,text='Project Howe  /  M1D Preset Tool',style='Section.TLabel').grid(row=0,column=2,sticky='w')
        self.help_btn=self.ui.button(top,text='Help & Setup',command=self.show_guide);self.help_btn.grid(row=0,column=3,padx=(0,8),sticky='e')
        self.theme_btn=self.ui.button(top,text='☾ Dark' if self.mode=='light' else '☀ Light',command=self.toggle_theme);self.theme_btn.grid(row=0,column=4,sticky='e')
        self.body=ttk.Frame(root,padding=(18,8,18,16));self.body.grid(row=1,column=0,sticky='nsew');self.body.columnconfigure(0,weight=1);self.body.rowconfigure(0,weight=1)
        self.home=ttk.Frame(self.body,padding=(48,16));self.home.columnconfigure(0,weight=1);self.home.rowconfigure(0,weight=1);self.home.rowconfigure(6,weight=1)
        hero=ttk.Frame(self.home);hero.grid(row=1,column=0,pady=(0,22))
        self.ui.logo(hero).grid(row=0,column=0,pady=(0,5))
        ttk.Label(hero,text='M1D Preset Tool',style='Heading.TLabel').grid(row=1,column=0,pady=(0,5))
        ttk.Label(hero,text='Sovol M1D  ·  OrcaSlicer 2.5.4 / 2.5.5',style='Subtle.TLabel').grid(row=2,column=0)
        self.install_card=self.ui.card(self.home,'Install M1D & Plugin','Install printer presets, bed assets and plugin updates.','install',lambda:self.show('install'),primary=True)
        self.install_card.grid(row=2,column=0,sticky='ew',pady=(0,13))
        self.filament_card=self.ui.card(self.home,'Filament Migrator & Repair','Transfer custom filaments and repair preset compatibility.','repair',lambda:self.show('filaments'))
        self.filament_card.grid(row=3,column=0,sticky='ew',pady=(0,10))
        ttk.Label(self.home,text=f'v{VERSION}  ·  Windows',style='Subtle.TLabel').grid(row=5,column=0,pady=(20,0))
        self.inst=ttk.Frame(self.body,padding=(12,5));self.inst.columnconfigure(0,weight=1)
        self.resources=tk.StringVar(value='');self.printer=tk.BooleanVar(value=True);self.plugin=tk.BooleanVar(value=True);self.activate=tk.BooleanVar(value=True);self.force=tk.BooleanVar(value=False);self.status=tk.StringVar(value='Select the components to install. Close OrcaSlicer before changes.');self.plugin_info=tk.StringVar(value='Looking for plugin…')
        ttk.Label(self.inst,text='Install M1D',style='Heading.TLabel').grid(row=0,column=0,sticky='w');ttk.Label(self.inst,text='OrcaSlicer 2.5.4 / 2.5.5  ·  7 × 0.4 mm  ·  Exact supported Sovol vendor revision',style='Subtle.TLabel').grid(row=1,column=0,sticky='w',pady=(2,15))
        ttk.Label(self.inst,text='OrcaSlicer resources/profiles folder',style='Section.TLabel').grid(row=2,column=0,sticky='w')
        row=ttk.Frame(self.inst);row.grid(row=3,column=0,sticky='ew',pady=(4,10));row.columnconfigure(0,weight=1)
        self.path_input=self.ui.entry(row,textvariable=self.resources);self.path_input.grid(row=0,column=0,sticky='ew');self.browse_btn=self.ui.button(row,text='Browse…',command=self.browse);self.browse_btn.grid(row=0,column=1,padx=(8,0))
        ttk.Label(self.inst,text=f'Active configuration: {self.config}',style='Subtle.TLabel',wraplength=740).grid(row=4,column=0,sticky='w',pady=(0,14))
        ttk.Label(self.inst,text='Installation options',style='Section.TLabel').grid(row=5,column=0,sticky='w')
        self.printer_check=self.ui.checkbox(self.inst,text='M1D printer presets (printer, 11 processes, 16 filaments, bed assets)',variable=self.printer,command=self.update_controls);self.printer_check.grid(row=6,column=0,sticky='w',pady=(4,4))
        self.plugin_check=self.ui.checkbox(self.inst,text='M1D Compatibility Plugin',variable=self.plugin,command=self.update_controls);self.plugin_check.grid(row=7,column=0,sticky='w')
        plugin_row=ttk.Frame(self.inst);plugin_row.grid(row=8,column=0,sticky='ew',padx=(28,0),pady=(2,4));plugin_row.columnconfigure(0,weight=1)
        ttk.Label(plugin_row,textvariable=self.plugin_info,style='Subtle.TLabel',wraplength=440).grid(row=0,column=0,sticky='w',padx=(0,8))
        self.plugin_folder_btn=self.ui.button(plugin_row,text='Open Plugin folder',command=self.open_plugin_folder);self.plugin_folder_btn.grid(row=0,column=1,padx=(0,6))
        self.plugin_refresh_btn=self.ui.button(plugin_row,text='Refresh',command=self.refresh_install);self.plugin_refresh_btn.grid(row=0,column=2)
        self.activate_check=self.ui.checkbox(self.inst,text='Activate plugin on startup (new install/update)',variable=self.activate);self.activate_check.grid(row=9,column=0,sticky='w',padx=(28,0))
        self.force_check=self.ui.checkbox(self.inst,text='Force plugin install (allow an older version)',variable=self.force,command=self.refresh_install);self.force_check.grid(row=10,column=0,sticky='w',padx=(28,0),pady=(4,0))
        ttk.Label(self.inst,text='Close OrcaSlicer before installation. Full access must be approved in OrcaSlicer.',style='Warning.TLabel',wraplength=740).grid(row=11,column=0,sticky='w',pady=(11,7))
        ttk.Label(self.inst,textvariable=self.status,wraplength=740).grid(row=12,column=0,sticky='w',pady=(0,8));self.progress=self.ui.progress(self.inst);self.progress.grid(row=13,column=0,sticky='ew',pady=(0,12))
        actions=ttk.Frame(self.inst);actions.grid(row=14,column=0,sticky='ew');actions.columnconfigure(3,weight=1)
        self.check_btn=self.ui.button(actions,text='Check status',command=self.check);self.check_btn.grid(row=0,column=0,padx=(0,7))
        self.restore_btn=self.ui.button(actions,text='Restore backup…',command=self.restore);self.restore_btn.grid(row=0,column=1,padx=(0,7))
        self.perm_btn=self.ui.button(actions,text='Plugin permissions…',command=self.permissions);self.perm_btn.grid(row=0,column=2)
        self.install_btn=self.ui.button(actions,text='Install selected',style='Primary.TButton',command=self.install);self.install_btn.grid(row=0,column=4,sticky='e')
        self.show('home')

    # Close the interface only when no operation is active.
    def close(self):
        if self.busy or (self.mig and self.mig[2]()):self.root.bell();return
        self.root.destroy()

    # Switch the interface between light and dark mode.
    def toggle_theme(self):
        if self.busy or (self.mig and self.mig[2]()):return
        self.mode='light' if self.mode=='dark' else 'dark';self.palette.update(PALETTES[self.mode]);apply_theme(self.root,self.style,self.palette)
        self.ui.theme(self.mode);self.theme_btn.configure(text='☾ Dark' if self.mode=='light' else '☀ Light')
        if self.mig:self.mig[3](self.palette)

    # Navigate to the selected Preset Tool page.
    def show(self,page):
        if self.busy or (self.mig and self.mig[2]()):return
        self.home.grid_remove();self.inst.grid_remove()
        if self.mig:self.mig[0].grid_remove()
        self.page=page;self.home_btn.configure(state='disabled' if page=='home' else 'normal')
        if page=='home':self.home.grid(row=0,column=0,sticky='nsew')
        elif page=='install':
            self.force.set(False);self.inst.grid(row=0,column=0,sticky='nsew');self.refresh_install()
        else:
            if self.mig is None:self.mig=migrator.gui(parent=self.body,palette=self.palette,button_factory=self.ui.button)
            self.mig[0].grid(row=0,column=0,sticky='nsew');self.mig[1]()

    # Append a message to the tool's diagnostic log.
    def log(self,message):
        try:
            self.logpath.parent.mkdir(parents=True,exist_ok=True)
            with self.logpath.open('a',encoding='utf-8') as f:f.write(f'{dt.datetime.now():%Y-%m-%d %H:%M:%S} [{VERSION}] {message}\n')
        except OSError:pass

    # Refresh control availability for the current installation status.
    def update_controls(self):
        if self.busy:return
        available=(BASE/'Plugin'/pi.FILENAME).is_file()
        if not available:self.plugin.set(False)
        self.plugin_check.configure(state='normal' if available else 'disabled')
        plugin_enabled=available and self.plugin.get()
        self.activate_check.configure(state='normal' if plugin_enabled else 'disabled')
        self.force_check.configure(state='normal' if plugin_enabled else 'disabled')
        if not plugin_enabled:self.force.set(False)
        self.install_btn.configure(state='normal' if self.printer.get() or self.plugin.get() else 'disabled')

    # Enable or disable controls while work is running.
    def set_busy(self,val):
        self.busy=val
        for widget in (self.home_btn,self.theme_btn,self.help_btn,self.path_input,self.browse_btn,self.plugin_folder_btn,self.plugin_refresh_btn,self.printer_check,self.plugin_check,self.activate_check,self.force_check,self.check_btn,self.restore_btn,self.perm_btn,self.install_btn):widget.configure(state='disabled' if val else 'normal')
        if val:self.progress.configure(mode="indeterminate");self.progress.start()
        else:self.progress.stop();self.progress.configure(mode="determinate");self.progress.set(0);self.update_controls()

    # Execute a requested operation and report its result through the interface.
    def run(self,job,done):
        if self.busy:return
        self.set_busy(True)

        # Perform the selected operation outside the interface thread.
        def work(report):

            # Forward a progress message to the interface or log.
            def step(msg):self.log(msg);report(msg)
            try:return job(step)
            except Exception as e:self.log(f'ERROR: {e}');raise
        self.worker.start(work)

        # Read background results and dispatch them on the interface thread.
        def poll():
            import queue
            while True:
                try:kind,data=self.worker.events.get_nowait()
                except queue.Empty:break
                if kind=='status':self.status.set(data)
                else:
                    self.worker.finish();self.set_busy(False)
                    if kind=='error':
                        self.force.set(False);self.update_controls()
                        self.status.set('Operation stopped. See details and installer log.')
                        self.msg.showerror('Operation stopped',str(data),parent=self.root)
                    else:done(data)
                    return
            self.root.after(60,poll)
        self.root.after(60,poll)

    # ============================================================
    # INSTALLATION STATUS AND OPTIONS
    # ============================================================

    # Refresh the installer status and available actions.
    def refresh_install(self):
        allow_older=bool(self.plugin.get() and self.force.get())
        activate=bool(self.activate.get())

        # Inspect the selected installation and prepare its status.
        def scan(step):
            path=native.find_resource(step) if not self.resources_value else None
            try:p=pi.plan(BASE/'Plugin',self.config,activate,force=allow_older);desc=p.detail
            except Exception as e:desc=f'Plugin check: {e}'
            return path,desc
        self.resources_value=self.resources.get().strip()

        # Display the result of the completed operation.
        def done(result):
            path,desc=result
            if path:self.resources.set(str(path))
            self.plugin_info.set(desc);self.update_controls();self.status.set('Select the components to install, or check status.')
        self.run(scan,done)

    # Select the required configuration or resources folder.
    def browse(self):
        v=self.dialog.askdirectory(title='Select resources/profiles',initialdir=self.resources.get() or str(Path.home()),parent=self.root)
        if v:self.resources.set(v)

    # Read the selected installation options from the interface.
    def options(self):
        p=self.printer.get();pl=self.plugin.get();active=self.activate.get();path=self.resources.get().strip()
        if p and not path:raise ValueError('Choose the OrcaSlicer resources/profiles folder.')
        return p,pl,active,Path(path).resolve() if path else None,bool(pl and self.force.get())

    # Prepare the requested changes for review before applying them.
    def preview(self,opts,step):
        p,pl,active,res,force=opts;changes=[];pp=None;description=[]
        if (p or pl) and not self.config.exists():
            description.append("No existing OrcaSlicer user folder. After confirmation, this installer will create the selected component folders; OrcaSlicer will handle its own first-run setup.")
        if p:
            _,changes=native.plan(res,self.config/'system',step,allow_missing_active=True);description.append(f'Native printer: {len(changes)} file(s) to update; printer-list cache refresh included.')
            if native.first_time_install(changes,self.config/'system'):
                description.append('No active Sovol preset bundle found. First-time installation requires confirmation.')
        if pl:
            step('Inspecting local plugin metadata…');pp=pi.plan(BASE/'Plugin',self.config,active,force=force)
            if pp.action=='missing':raise ValueError(pp.detail)
            description.append(pp.detail)
            description.append(pi.lock_preview())
        return changes,pp,'\n'.join(description)

    # Check the current installation without applying changes.
    def check(self):
        try:opts=self.options()
        except Exception as e:self.msg.showerror('Check status',str(e),parent=self.root);return

        # Display the result of the completed operation.
        def done(result):
            changes,pp,summary=result
            if pp:self.plugin_info.set(pp.detail)
            self.status.set(summary or 'No components selected.')
            self.msg.showinfo('Check status',(summary or 'No components selected.')+'\n\nNo files changed.',parent=self.root)
        self.run(lambda step:self.preview(opts,step),done)

    # Open the folder containing the bundled plugin file.
    def open_plugin_folder(self):
        if self.busy:return
        try:os.startfile(str(BASE/'Plugin'))
        except (AttributeError,OSError) as e:self.msg.showerror('Open Plugin folder',str(e),parent=self.root)

    # Open the built-in instructions at the appropriate topic.
    def show_guide(self,topic=None):
        if self.busy or (self.mig and self.mig[2]()):return
        selected=topic or {'home':'start','install':'install','filaments':'transfer'}.get(self.page,'start')
        self.ui.guide(GUIDE_TOPICS,selected)

    # Open the plugin permissions instructions.
    def permissions(self):self.show_guide('permissions')

    # ============================================================
    # INSTALLATION AND RESTORATION ACTIONS
    # ============================================================

    # Preview and confirm installation of the selected components.
    def install(self):
        try:opts=self.options()
        except Exception as e:self.msg.showerror('Install',str(e),parent=self.root);return
        if not any(opts[:2]):return

        # Prepare the requested changes for review before applying them.
        def preview(step):native.require_closed();return self.preview(opts,step)

        # Continue only after the requested changes have been reviewed.
        def confirmed(result):
            changes,pp,summary=result
            forced=pp is not None and pp.action=='force'
            first_time=opts[0] and native.first_time_install(changes,self.config/'system')

            # Cancel the pending operation and refresh the controls.
            def cancel():
                self.force.set(False)
                self.refresh_install()
            # First-time users need just the short Sovol warning, not the
            # technical preview. Check status still provides those details.
            if first_time:
                if not self.msg.askyesno('First-time Sovol installation',native.FIRST_TIME_VENDOR_WARNING,parent=self.root,default='no'):
                    cancel();return
            # A forced downgrade remains a separately confirmed action even
            # when the user also approves the first-time printer install.
            if not first_time or forced:
                title='Confirm forced plugin installation' if forced else 'Confirm installation'
                extra=('\n\nThis will replace the existing plugin even though the bundled version compares older. '
                       'It may have fewer features or different compatibility. Continue ONLY if you trust this plugin.' if forced else '')
                footer='\n\nOnly selected components will change. This installer never grants plugin permissions. Continue?'
                message=pp.detail if first_time and forced else summary
                if not self.msg.askyesno(title,message+extra+footer,parent=self.root,default='no' if forced else 'yes'):
                    cancel();return

            # Perform the selected operation outside the interface thread.
            def work(step):
                results=[]
                if opts[0]:
                    back,warning=run_vendor(opts[3],self.config,self.vendor_backups,changes,None,step,allow_missing_active=first_time)
                    results.append('Native printer files verified. '+(str(back) if back else 'Already installed.')+(f'\nWarning: {warning}' if warning else ' Printer list will rebuild.'))
                if opts[1]:
                    try:
                        native.require_closed()
                        # Re-plan to guard against changed files or a replaced bundled plugin.
                        fresh=pi.plan(BASE/'Plugin',self.config,opts[2],force=opts[4])
                        if fresh!=pp:raise ValueError('Plugin changed since preview. Check status and retry.')
                        step('Checking M1D debug session lock…')
                        lock_result=pi.clear_session_lock(native.require_closed);step(lock_result)
                        back=native.transaction(list(pp.changes),self.plugin_backups,step)
                        results.append(pp.detail+'\n'+lock_result+(f'\nPlugin backup: {back}' if back else ''))
                    except Exception as e:
                        results.append(f'PLUGIN NOT INSTALLED: {e}. Any successful printer installation was retained.')
                        return results,False
                return results,True

            # Display the result of the confirmed installation.
            def completed(result):
                self.force.set(False)
                results,success=result;details='\n\n'.join(results)
                skipped=bool(pp and pp.action=='newer' and success)
                self.status.set('Plugin preserved — enable Force plugin install to replace it.' if skipped else ('Installation complete — verify in OrcaSlicer.' if success else 'Installation incomplete. Check the results.'))
                self.log(details)
                (self.msg.showinfo if success and not skipped else self.msg.showwarning)('Installation result',details,parent=self.root)
                if success:
                    if first_time:self.show_guide("activate")
                    elif pp and pp.action not in ("newer", "missing"):self.permissions()
                    elif opts[0]:self.show_guide("activate")
                self.refresh_install()
            self.run(work,completed)
        self.run(preview,confirmed)

    # Select and preview restoration of an existing backup.
    def restore(self):
        # Separate backups allow the printer or plugin to be restored independently.
        plugin=self.msg.askyesnocancel('Restore backup','Restore the PLUGIN?\n\nYes: plugin backup\nNo: printer/vendor backup\nCancel: return',parent=self.root)
        if plugin is None:return
        base=self.plugin_backups if plugin else self.vendor_backups
        v=self.dialog.askdirectory(title='Select transaction backup folder',initialdir=str(base) if base.exists() else str(Path.home()),parent=self.root)
        if not v:return
        backup=Path(v).resolve();res_text=self.resources.get().strip();res=Path(res_text).resolve() if res_text else None
        if not plugin and res is None:self.msg.showerror('Restore backup','Select the OrcaSlicer resources/profiles folder first.',parent=self.root);return

        # Prepare the requested changes for review before applying them.
        def preview(step):
            native.require_closed();return plugin_restore(backup,self.config) if plugin else vendor_restore(backup,res,self.config)

        # Continue only after the requested changes have been reviewed.
        def confirmed(changes):
            if not changes:self.msg.showinfo('Restore','No files require restoration.',parent=self.root);return
            if not self.msg.askyesno('Restore backup',f'Restore {len(changes)} file(s) from this backup?'+('\nPlugin permissions will require reapproval.' if plugin else ''),parent=self.root):return

            # Perform the selected operation outside the interface thread.
            def work(step):
                if plugin:
                    b=native.transaction(changes,self.plugin_backups,step)
                    for d in {p.parent for p,_,after in changes if after is None}:
                        try:d.rmdir()
                        except OSError:pass
                    return b,None
                return run_vendor(res,self.config,self.vendor_backups,changes,backup,step)

            # Display the result of the completed operation.
            def done(result):
                b,warning=result;self.status.set('Backup restored. '+(warning or 'Reopen OrcaSlicer to verify.'));self.msg.showinfo('Restore result',self.status.get(),parent=self.root);self.refresh_install()
            self.run(work,done)
        self.run(preview,confirmed)


# ============================================================
# APPLICATION ENTRY POINT
# ============================================================

# Launch the Preset Tool or its isolated helper entry point.
def main():
    if len(sys.argv)==3 and sys.argv[1]=='--vendor-helper':return elevated_helper(Path(sys.argv[2]))
    if os.name!='nt':raise RuntimeError('This application supports Windows OrcaSlicer 2.5.4 / 2.5.5.')
    from modern_ui import ctk
    root=ctk.CTk();App(root);root.mainloop();return 0

if __name__=='__main__':sys.exit(main())
