# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Read-only fixture tests; no real Orca installation, no plugin execution, no UAC."""
import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch, Mock
import preset_tool as app
import plugin_install as p
import install_m1d as n
from test_gui_flow import FakeUI


# Build a synthetic plugin metadata fixture without executing it.
def sample(version,extra=''):
    return (f'# /// script\n# requires-python = ">=3.10"\n# dependencies = []\n# [tool.orcaslicer.plugin]\n# name = "{p.NAME}"\n# version = "{version}"\n# ///\nraise RuntimeError("DO NOT EXECUTE")\n{extra}').encode()

# ============================================================
# PLUGIN
# ============================================================

class Plugin(unittest.TestCase):

    # Prepare isolated fixtures for each regression test.
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.bundle=self.root/'Plugin';self.bundle.mkdir();self.config=self.root/'OrcaSlicer';self.config.mkdir();self.backups=self.root/'backup';self.file=self.bundle/p.FILENAME

    # Provide the stage helper for the regression fixtures.
    def stage(self,ver='0.2.0-beta.3ex',extra=''):self.file.write_bytes(sample(ver,extra))

    # Provide the plan helper for the regression fixtures.
    def plan(self,active=True):return p.plan(self.bundle,self.config,active)

    # Preview and confirm installation of the selected components.
    def install(self,active=True):
        plan=self.plan(active);backup=n.transaction(list(plan.changes),self.backups);return plan,backup

    # Verify missing folder entry.
    def test_missing_folder_entry(self):
        plan=self.plan();self.assertEqual(plan.action,'missing');self.assertEqual(plan.detail,'OrcaSlicer_M1D_Compatibility.py is missing from the Plugin folder.');self.assertEqual(plan.changes,());self.assertFalse((self.config/'orca_plugins').exists())

    # Verify install activation and no grants.
    def test_install_activation_and_no_grants(self):
        self.stage();plan,backup=self.install()
        self.assertEqual(plan.action,'install');self.assertEqual((plan.root/p.FILENAME).read_bytes(),self.file.read_bytes());self.assertTrue(backup.is_dir())
        state=json.loads((plan.root/p.SIDECAR).read_bytes());self.assertTrue(state['enabled']);self.assertFalse(state['permissions']['full_access']);self.assertFalse(state['permissions']['threading']);self.assertEqual(state['permissions']['fs_read'],[]);self.assertEqual(plan.changes[0][0].name,p.SIDECAR)

    # Verify install inactive.
    def test_install_inactive(self):
        self.stage();plan,_=self.install(False);self.assertFalse(json.loads((plan.root/p.SIDECAR).read_bytes())['enabled'])

    # Verify same preserves permission.
    def test_same_preserves_permission(self):
        self.stage();plan,_=self.install();side=plan.root/p.SIDECAR;state=json.loads(side.read_bytes());state['permissions']['full_access']=True;side.write_text(json.dumps(state));before=side.read_bytes();self.assertEqual(self.plan().action,'same');self.assertEqual(self.plan().changes,());self.assertEqual(side.read_bytes(),before)

    # Verify update resets grants and backup.
    def test_update_resets_grants_and_backup(self):
        self.stage('0.1.30');plan,_=self.install();side=plan.root/p.SIDECAR;state=json.loads(side.read_bytes());state['permissions']['full_access']=True;side.write_text(json.dumps(state));self.stage('0.2.0-beta.3ex');new,backup=self.install();self.assertEqual(new.action,'update');self.assertFalse(json.loads(side.read_text())['permissions']['full_access']);self.assertTrue((backup/'restore.json').exists())

    # Verify preserve newer release.
    def test_preserve_newer_release(self):
        self.stage('0.2.0');plan,_=self.install();before=(plan.root/p.FILENAME).read_bytes();self.stage('0.2.0-beta.3ex');self.assertEqual(self.plan().action,'newer');self.assertEqual(self.plan().changes,());self.assertEqual((plan.root/p.FILENAME).read_bytes(),before)

    # Verify force beta replacement backup permissions and restore.
    def test_force_beta_replacement_backup_permissions_and_restore(self):
        self.stage('0.2.0-beta.3ex');original,_=self.install();entry=original.root/p.FILENAME;side=original.root/p.SIDECAR
        before=entry.read_bytes();state=json.loads(side.read_text());state['permissions']['full_access']=True;side.write_text(json.dumps(state))
        self.stage('0.2.0-beta.2')
        normal=self.plan();self.assertEqual(normal.action,'newer');self.assertIn('0.2.0-beta.2',normal.detail);self.assertEqual(normal.changes,())
        forced=p.plan(self.bundle,self.config,False,force=True)
        self.assertEqual(forced.action,'force');self.assertIn('0.2.0-beta.3ex',forced.detail);self.assertIn('0.2.0-beta.2',forced.detail)
        self.assertEqual(entry.read_bytes(),before);self.assertTrue(json.loads(side.read_text())['permissions']['full_access'])
        back=n.transaction(list(forced.changes),self.backups)
        self.assertEqual(entry.read_bytes(),self.file.read_bytes());self.assertTrue((back/'restore.json').is_file())
        state=json.loads(side.read_text());self.assertEqual(state['installed_version'],'0.2.0-beta.2');self.assertFalse(state['permissions']['full_access']);self.assertFalse(state['enabled'])
        changes=app.plugin_restore(back,self.config);n.transaction(changes,self.backups)
        self.assertEqual(entry.read_bytes(),before);self.assertFalse(json.loads(side.read_text())['permissions']['full_access'])

    # Verify force does not reinstall identical or override same version conflict.
    def test_force_does_not_reinstall_identical_or_override_same_version_conflict(self):
        self.stage();self.install()
        self.assertEqual(p.plan(self.bundle,self.config,force=True).action,'same')
        self.stage(extra='# different')
        with self.assertRaisesRegex(ValueError,'different bytes'):p.plan(self.bundle,self.config,force=True)

    # Verify force does not override cloud or invalid metadata.
    def test_force_does_not_override_cloud_or_invalid_metadata(self):
        self.stage('0.2.0');installed,_=self.install();self.stage('0.1.0')
        side=installed.root/p.SIDECAR;state=json.loads(side.read_text());state['cloud_uuid']='cloud';side.write_text(json.dumps(state))
        with self.assertRaisesRegex(ValueError,'not a local plugin'):p.plan(self.bundle,self.config,force=True)
        self.file.write_text('not plugin metadata')
        with self.assertRaisesRegex(ValueError,'PEP 723'):p.plan(self.bundle,self.config,force=True)

    # Verify force does not override duplicate plugin.
    def test_force_does_not_override_duplicate_plugin(self):
        self.stage('0.2.0');installed,_=self.install();self.stage('0.1.0')
        dup=self.config/'orca_plugins'/'duplicate';dup.mkdir();(dup/p.FILENAME).write_bytes(sample('0.2.0'))
        with self.assertRaisesRegex(ValueError,'Multiple local M1D'):p.plan(self.bundle,self.config,force=True)

    # Verify force newer bundle is normal update.
    def test_force_newer_bundle_is_normal_update(self):
        self.stage('0.1.0');self.install();self.stage('0.2.0')
        self.assertEqual(p.plan(self.bundle,self.config,force=True).action,'update')

    # Verify same version changed bytes refused.
    def test_same_version_changed_bytes_refused(self):
        self.stage();self.install();self.stage(extra='# changed');self.assertRaisesRegex(ValueError,'different bytes',self.plan)

    # Verify duplicate renamed copy.
    def test_duplicate_renamed_copy(self):
        self.stage();d=self.config/'orca_plugins'/'old.py';d.mkdir(parents=True);(d/'old.py').write_bytes(self.file.read_bytes());self.assertRaisesRegex(ValueError,'renamed M1D',self.plan)

    # Verify selection and metadata.
    def test_selection_and_metadata(self):
        self.stage();(self.bundle/'other.py').write_text('# extra');self.assertRaisesRegex(ValueError,'exactly one',self.plan);(self.bundle/'other.py').unlink();self.file.write_text('import os');self.assertRaisesRegex(ValueError,'PEP 723',self.plan)

    # Verify restore update resets grants and old code.
    def test_restore_update_resets_grants_and_old_code(self):
        self.stage('0.1.30');old,_=self.install();self.stage();new,backup=self.install();side=new.root/p.SIDECAR;obj=json.loads(side.read_text());obj['permissions']['full_access']=True;side.write_text(json.dumps(obj));changes=app.plugin_restore(backup,self.config);n.transaction(changes,self.backups);self.assertEqual(p.metadata((new.root/p.FILENAME).read_bytes()),'0.1.30');self.assertFalse(json.loads(side.read_text())['permissions']['full_access'])

    # Verify restore fresh removes our files not unrelated.
    def test_restore_fresh_removes_our_files_not_unrelated(self):
        self.stage();plan,back=self.install();other=plan.root/'keep.txt';other.write_text('keep');n.transaction(app.plugin_restore(back,self.config),self.backups);self.assertFalse((plan.root/p.FILENAME).exists());self.assertFalse((plan.root/p.SIDECAR).exists());self.assertEqual(other.read_text(),'keep')

    # Verify restore refuses changed plugin.
    def test_restore_refuses_changed_plugin(self):
        self.stage();plan,back=self.install();(plan.root/p.FILENAME).write_bytes(sample('0.4.0'));self.assertRaisesRegex(ValueError,'changed or upgraded',app.plugin_restore,back,self.config)

    # Verify process open guard.
    def test_process_open_guard(self):
        self.stage();plan=self.plan()
        with patch.object(n,'running',return_value=True):self.assertRaisesRegex(ValueError,'close OrcaSlicer',n.transaction,list(plan.changes),self.backups)
        self.assertFalse(plan.root.exists())

    # Verify plugin link refused.
    def test_plugin_link_refused(self):
        self.stage();d=self.root/'elsewhere';d.mkdir();(self.config/'orca_plugins').symlink_to(d,target_is_directory=True);self.assertRaisesRegex(ValueError,'Linked path',self.plan)

    # Verify backup path scope.
    def test_backup_path_scope(self):
        self.stage();plan,back=self.install();manifest=back/'restore.json';rows=json.loads(manifest.read_text());rows[0]['path']=str(self.root/'victim.json');manifest.write_text(json.dumps(rows));self.assertRaisesRegex(ValueError,'Unexpected backup path',app.plugin_restore,back,self.config)

    # Verify stale changes preflight.
    def test_stale_changes_preflight(self):
        self.stage();plan,back=self.install();self.stage('0.3.0');next_=self.plan();(plan.root/p.FILENAME).write_bytes(b'changed');self.assertRaisesRegex(ValueError,'changed since preview',app.preflight,next_.changes)

    # Verify version order.
    def test_version_order(self):
        self.assertLess(p.version_key('0.2.0-beta.3ex'),p.version_key('0.2.0'));self.assertLess(p.version_key('0.2.0-beta.9'),p.version_key('0.2.0-beta.10'))

    # Verify permission instructions are manual.
    def test_permission_instructions_are_manual(self):
        self.assertIn('Permissions tab',app.PERMISSIONS);self.assertIn('Full access switch',app.PERMISSIONS);self.assertIn('ONLY if you trust this plugin',app.PERMISSIONS);self.assertIn('This installer does not automatically grant plugin permissions',app.PERMISSIONS);self.assertFalse(json.loads(p.new_state('0.2.0',True))['permissions']['full_access'])

# ============================================================
# VENDOR WRAPPER
# ============================================================

class VendorWrapper(unittest.TestCase):

    # Verify elevation only on preflight permission error.
    def test_elevation_only_on_preflight_permission_error(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);changes=[]
            with patch.object(app,'preflight',side_effect=PermissionError('protected')),patch.object(app.os,'name','nt'),patch.object(app,'elevate_vendor',return_value=(None,None)) as elevate,patch.object(n,'require_closed'):
                self.assertEqual(app.run_vendor(root,root,root,changes,None,lambda _:None),(None,None));elevate.assert_called_once()

    # Verify no elevation for stale preview.
    def test_no_elevation_for_stale_preview(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)
            with patch.object(app,'preflight',side_effect=ValueError('changed')),patch.object(app,'elevate_vendor') as elevate:
                self.assertRaisesRegex(ValueError,'changed',app.run_vendor,root,root,root,[],None,lambda _:None);elevate.assert_not_called()

    # Verify helper refuses different account.
    def test_helper_refuses_different_account(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);req=root/'request.json';req.write_text(json.dumps({'config':str(root/'wrong_account'),'backup_home':str(root/'backups')}))
            with patch.object(app,'account_paths',return_value=(root/'actual',root/'backups',root/'plugin')):
                self.assertEqual(app.elevated_helper(req),1)
            self.assertIn('differs',json.loads((root/'result.json').read_text())['error'])

# ============================================================
# FIXTURE UI
# ============================================================

class FixtureUI:
    """Adapter for controller tests; real CustomTkinter smoke test is separate."""

    # Initialize the FixtureUI state.
    def __init__(self,root,palettes,mode):self.ttk=sys.modules['tkinter'].ttk;self.guide_calls=[];self.card_icons=[]

    # Create a styled button using the selected theme.
    def button(self,parent,**kwargs):return self.ttk.Button(parent,**kwargs)

    # Create a themed checkbox bound to its setting.
    def checkbox(self,parent,**kwargs):return self.ttk.Checkbutton(parent,**kwargs)

    # Create a themed text entry field.
    def entry(self,parent,**kwargs):return self.ttk.Entry(parent,**kwargs)

    # Load and retain the appropriate branding image.
    def logo(self,parent,small=False):return self.ttk.Label(parent)

    # Update processing progress for the active operation.
    def progress(self,parent):return self.ttk.Frame(parent)

    # Apply the requested light or dark appearance.
    def theme(self,mode):pass

    # Create a selectable menu card with hover and focus styling.
    def card(self,parent,title,description,symbol,command,primary=False):self.card_icons.append(symbol);return self.ttk.Button(parent,text=title,command=command)

    # Open a themed help window with topic navigation.
    def guide(self,topics,selected):self.guide_calls.append((selected,topics[selected]))


# ============================================================
# LOG LOCK
# ============================================================

class LogLock(unittest.TestCase):

    # Prepare isolated fixtures for each regression test.
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        self.lock=self.base/'OrcaSlicer-M1D'/'logs'/'session.lock'
        self.lock.parent.mkdir(parents=True)
        self.log=self.lock.parent/'debug_0.log';self.log.write_text('keep this log')

    # Verify preview is read only.
    def test_preview_is_read_only(self):
        self.lock.write_text('0');self.assertIn('found',p.lock_preview(self.base))
        self.assertEqual(self.lock.read_text(),'0')

    # Verify missing lock is not created.
    def test_missing_lock_is_not_created(self):
        with patch.object(p,'_delete_unlocked_windows') as delete:
            self.assertIn('No M1D',p.clear_session_lock(lambda:None,self.base));delete.assert_not_called()
        self.assertFalse(self.lock.exists())

    # Verify stale lock deleted logs retained.
    def test_stale_lock_deleted_logs_retained(self):
        self.lock.write_text('0')
        with patch.object(p,'_delete_unlocked_windows',side_effect=lambda path:(path.unlink() or True)) as delete:
            self.assertIn('Removed stale',p.clear_session_lock(lambda:None,self.base));delete.assert_called_once_with(self.lock)
        self.assertFalse(self.lock.exists());self.assertEqual(self.log.read_text(),'keep this log')

    # Verify open Orca prevents deletion.
    def test_open_orca_prevents_deletion(self):
        self.lock.write_text('0')
        with patch.object(p,'_delete_unlocked_windows') as delete:
            with self.assertRaisesRegex(ValueError,'close Orca'):
                p.clear_session_lock(lambda:(_ for _ in ()).throw(ValueError('close Orca')),self.base)
            delete.assert_not_called()
        self.assertTrue(self.lock.exists())

    # Verify held lock is not deleted.
    def test_held_lock_is_not_deleted(self):
        self.lock.write_text('0')
        with patch.object(p,'_delete_unlocked_windows',side_effect=OSError('lock in use')):
            with self.assertRaisesRegex(OSError,'in use'):p.clear_session_lock(lambda:None,self.base)
        self.assertTrue(self.lock.exists());self.assertTrue(self.log.exists())

    # Verify exclusive delete api contract.
    def test_exclusive_delete_api_contract(self):
        import ctypes
        self.lock.write_text('0')
        kernel=Mock();kernel.CreateFileW.return_value=123
        kernel.CloseHandle.side_effect=lambda handle:(self.lock.unlink() or True)
        with patch.object(ctypes,'WinDLL',return_value=kernel,create=True):
            self.assertTrue(p._delete_unlocked_windows(self.lock))
        kernel.CreateFileW.assert_called_once_with(str(self.lock),0x00010080,0,None,3,0x04200000,None)
        kernel.CloseHandle.assert_called_once_with(123)

    # Verify windows sharing violation never closes or deletes.
    def test_windows_sharing_violation_never_closes_or_deletes(self):
        import ctypes
        self.lock.write_text('0');kernel=Mock();kernel.CreateFileW.return_value=ctypes.c_void_p(-1).value
        with patch.object(ctypes,'WinDLL',return_value=kernel,create=True),patch.object(ctypes,'get_last_error',return_value=32,create=True):
            with self.assertRaisesRegex(OSError,'could not be removed exclusively'):p._delete_unlocked_windows(self.lock)
        kernel.CloseHandle.assert_not_called();self.assertTrue(self.lock.exists())

    # Verify link refused.
    def test_link_refused(self):
        self.lock.symlink_to(self.log)
        with self.assertRaisesRegex(ValueError,'Linked path'):p.lock_preview(self.base)


# ============================================================
# EMBEDDED
# ============================================================

class Embedded(unittest.TestCase):

    # Verify navigation and embedded migrator.
    def test_navigation_and_embedded_migrator(self):
        fake=FakeUI();fake.module.ttk.Progressbar=fake.module.ttk.Frame
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);config=base/'OrcaSlicer';config.mkdir();source=base/'SovolSlicer';source.mkdir()
            with patch.dict(sys.modules,{'tkinter':fake.module}),patch.object(app,'account_paths',return_value=(config,base/'vendor',base/'plugin')),patch.object(app.App,'refresh_install',lambda self:self.update_controls()),patch.object(app.migrator,'source_auto',return_value=''),patch.object(app.migrator,'orca_auto',return_value=str(config)):
                root=fake.module.Tk();ui=app.App(root,ui_factory=FixtureUI)
                self.assertEqual(ui.page,'home');self.assertEqual(ui.ui.card_icons,['install','repair']);fake.click('Help & Setup');self.assertEqual(ui.ui.guide_calls[-1][0],'start');fake.click('Install M1D & Plugin');self.assertEqual(ui.page,'install');fake.click('Help & Setup');self.assertEqual(ui.ui.guide_calls[-1][0],'install');fake.click('Plugin permissions');self.assertEqual(ui.ui.guide_calls[-1][0],'permissions');self.assertTrue(ui.plugin.get());self.assertEqual(ui.plugin_check.kw['state'],'normal');fake.click('‹ Home');fake.click('Filament Migrator & Repair');self.assertEqual(ui.page,'filaments');fake.click('Help & Setup');self.assertEqual(ui.ui.guide_calls[-1][0],'transfer');self.assertIsNotNone(ui.mig);self.assertFalse(ui.mig[2]());self.assertTrue(any(w.kw.get('text')=='Preview repair' for w in fake.widgets));ui.toggle_theme();fake.click('‹ Home');self.assertEqual(ui.page,'home');self.assertFalse(root.destroyed)

    # Verify install and identical plugin clear session lock.
    def test_install_and_identical_plugin_clear_session_lock(self):
        fake=FakeUI()
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);config=base/'OrcaSlicer';config.mkdir();(base/'Plugin').mkdir()
            (base/'Plugin'/p.FILENAME).write_bytes(sample('0.2.0'))
            lock=base/'OrcaSlicer-M1D'/'logs'/'session.lock';lock.parent.mkdir(parents=True)
            log=lock.parent/'debug_0.log';log.write_text('keep')

            # Send current panel state to the visible dock.
            def sync(ui,job,done):done(job(lambda _:None))
            infos=[];fake.module.messagebox.showinfo=lambda title,msg,**kw:infos.append((title,msg))
            with patch.dict(sys.modules,{'tkinter':fake.module}),patch.dict(os.environ,{'LOCALAPPDATA':str(base)}),patch.object(app,'BASE',base),patch.object(app,'account_paths',return_value=(config,base/'vendor',base/'backups')),patch.object(app.App,'refresh_install',lambda self:self.update_controls()),patch.object(app.App,'run',sync),patch.object(n,'require_closed'),patch.object(p,'_delete_unlocked_windows',side_effect=lambda path:(path.unlink() or True)):
                ui=app.App(fake.module.Tk(),ui_factory=FixtureUI)
                fake.click('Install M1D & Plugin');ui.printer.set(False);ui.update_controls()
                lock.write_text('0');fake.click('Check status');self.assertTrue(lock.exists())
                fake.click('Install selected');self.assertFalse(lock.exists());self.assertEqual(ui.ui.guide_calls[-1][0],'permissions')
                self.assertTrue((config/'orca_plugins'/p.FILENAME/p.FILENAME).exists())
                lock.write_text('0');fake.click('Install selected');self.assertFalse(lock.exists())
                self.assertEqual(log.read_text(),'keep');self.assertTrue(any('Removed stale M1D session.lock' in msg for _,msg in infos))
                lock.write_text('0')
                with patch.object(p,'_delete_unlocked_windows',side_effect=OSError('lock in use')):
                    fake.click('Install selected')
                self.assertTrue(lock.exists());self.assertTrue(any('PLUGIN NOT INSTALLED' in msg for _,msg in fake.errors))


# ============================================================
# FORCE FLOW
# ============================================================

class ForceFlow(unittest.TestCase):

    # Verify force checkbox preview cancel accept and reset.
    def test_force_checkbox_preview_cancel_accept_and_reset(self):
        fake=FakeUI()
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);cfg=base/'OrcaSlicer';cfg.mkdir();bundle=base/'Plugin';bundle.mkdir()
            plugin=bundle/p.FILENAME;plugin.write_bytes(sample('0.2.0-beta.3ex'))
            initial=p.plan(bundle,cfg);n.transaction(list(initial.changes),base/'backups')
            entry=initial.root/p.FILENAME;side=initial.root/p.SIDECAR;state=json.loads(side.read_text());state['permissions']['full_access']=True;side.write_text(json.dumps(state))
            plugin.write_bytes(sample('0.2.0-beta.2'))
            lock=base/'OrcaSlicer-M1D'/'logs'/'session.lock';lock.parent.mkdir(parents=True);lock.write_text('0')

            # Send current panel state to the visible dock.
            def sync(ui,job,done):done(job(lambda _:None))
            confirms=[];accept=[False]

            # Ask for user approval before committing the previewed operation.
            def confirm(title,msg,**kw):confirms.append((title,msg,kw));return accept[0]
            fake.module.messagebox.askyesno=confirm
            with patch.dict(sys.modules,{'tkinter':fake.module}),patch.dict(os.environ,{'LOCALAPPDATA':str(base)}),patch.object(app,'BASE',base),patch.object(app,'account_paths',return_value=(cfg,base/'vendor',base/'backups')),patch.object(app.App,'run',sync),patch.object(n,'find_resource',return_value=None),patch.object(n,'require_closed'),patch.object(p,'_delete_unlocked_windows',side_effect=lambda path:(path.unlink() or True)):
                ui=app.App(fake.module.Tk(),ui_factory=FixtureUI);fake.click('Install M1D & Plugin');ui.printer.set(False);ui.update_controls()
                self.assertFalse(ui.force.get());self.assertIn('compares newer',ui.plugin_info.get());self.assertEqual(ui.force_check.kw['state'],'normal')
                ui.force.set(True);fake.click('Force plugin install');fake.click('Check status');self.assertIn('Force install',ui.plugin_info.get());self.assertTrue(lock.exists())
                fake.click('Install selected');self.assertEqual(confirms[-1][0],'Confirm forced plugin installation');self.assertEqual(confirms[-1][2]['default'],'no')
                self.assertIn('0.2.0-beta.3ex',confirms[-1][1]);self.assertIn('0.2.0-beta.2',confirms[-1][1]);self.assertFalse(ui.force.get())
                self.assertTrue(lock.exists());self.assertEqual(p.metadata(entry.read_bytes()),'0.2.0-beta.3ex');self.assertTrue(json.loads(side.read_text())['permissions']['full_access'])
                accept[0]=True;ui.force.set(True);fake.click('Force plugin install')
                with patch.object(p,'_delete_unlocked_windows',side_effect=OSError('lock in use')):
                    fake.click('Install selected')
                self.assertFalse(ui.force.get());self.assertTrue(lock.exists());self.assertEqual(p.metadata(entry.read_bytes()),'0.2.0-beta.3ex')
                self.assertTrue(any('lock in use' in msg for _,msg in fake.errors))
                ui.force.set(True);fake.click('Force plugin install');fake.click('Install selected')
                self.assertFalse(ui.force.get());self.assertFalse(lock.exists());self.assertEqual(p.metadata(entry.read_bytes()),'0.2.0-beta.2');self.assertFalse(json.loads(side.read_text())['permissions']['full_access'])
                self.assertEqual(ui.ui.guide_calls[-1][0],'permissions')
                ui.force.set(True);ui.plugin.set(False);ui.update_controls();self.assertFalse(ui.force.get());self.assertEqual(ui.force_check.kw['state'],'disabled')


# ============================================================
# GUIDE FLOW
# ============================================================

class GuideFlow(unittest.TestCase):

    # Verify printer only success opens activation guide.
    def test_printer_only_success_opens_activation_guide(self):
        fake=FakeUI()
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);cfg=base/'OrcaSlicer';cfg.mkdir();(base/'Plugin').mkdir()

            # Send current panel state to the visible dock.
            def sync(ui,job,done):done(job(lambda _:None))
            with patch.dict(sys.modules,{'tkinter':fake.module}),patch.object(app,'BASE',base),patch.object(app,'account_paths',return_value=(cfg,base/'vendor',base/'backups')),patch.object(app.App,'refresh_install',lambda self:self.update_controls()),patch.object(app.App,'run',sync),patch.object(n,'require_closed'),patch.object(n,'plan',return_value=([],[])),patch.object(app,'run_vendor',return_value=(None,None)):
                ui=app.App(fake.module.Tk(),ui_factory=FixtureUI)
                fake.click('Install M1D & Plugin');ui.resources.set(str(base/'profiles'))
                fake.click('Install selected');self.assertEqual(ui.ui.guide_calls[-1][0],'activate')

    # Verify open plugin folder and refresh detection.
    def test_open_plugin_folder_and_refresh_detection(self):
        fake=FakeUI()
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);cfg=base/'OrcaSlicer';cfg.mkdir();(base/'Plugin').mkdir()

            # Send current panel state to the visible dock.
            def sync(ui,job,done):done(job(lambda _:None))
            with patch.dict(sys.modules,{'tkinter':fake.module}),patch.object(app,'BASE',base),patch.object(app,'account_paths',return_value=(cfg,base/'vendor',base/'backups')),patch.object(app.App,'run',sync),patch.object(n,'find_resource',return_value=None),patch.object(os,'startfile',create=True) as start:
                ui=app.App(fake.module.Tk(),ui_factory=FixtureUI)
                fake.click('Install M1D & Plugin')
                self.assertIn('is missing from the Plugin folder.',ui.plugin_info.get())
                fake.click('Open Plugin folder');start.assert_called_once_with(str(base/'Plugin'))
                (base/'Plugin'/p.FILENAME).write_bytes(sample('0.2.0'))
                fake.click('Refresh');self.assertEqual(ui.plugin_check.kw['state'],'normal')
                self.assertIn('Install local v0.2.0',ui.plugin_info.get())


# ============================================================
# GUIDE ASSETS
# ============================================================

class GuideAssets(unittest.TestCase):

    # Verify all user tasks have in program guidance.
    def test_all_user_tasks_have_in_program_guidance(self):
        self.assertEqual(set(app.GUIDE_TOPICS),{'start','install','activate','permissions','transfer','repair','troubleshoot'})
        self.assertIn('Open Plugin folder',app.GUIDE_TOPICS['install'][1])
        self.assertIn('Preview repair',app.GUIDE_TOPICS['repair'][1])
        self.assertIn('View details',app.GUIDE_TOPICS['repair'][1])
        self.assertIn('session.lock',app.GUIDE_TOPICS['troubleshoot'][1])
        self.assertIn('Restore backup',app.GUIDE_TOPICS['troubleshoot'][1])
        self.assertEqual(app.GUIDE_TOPICS['permissions'][1],app.PERMISSIONS)

    # Verify icon assets have transparency and correct sizes.
    def test_icon_assets_have_transparency_and_correct_sizes(self):
        import struct
        from modern_ui import MENU_SIZES, menu_asset_size
        for name in ('install','repair'):
            for size in MENU_SIZES:
                data=(app.BASE/'Assets'/'Menu'/f'{name}-{size}.png').read_bytes()
                self.assertEqual(data[:8],b'\x89PNG\r\n\x1a\n')
                self.assertEqual(struct.unpack('>II',data[16:24]),(size,size))
                self.assertEqual(data[25],6)  # RGBA PNG
        for scale,expected in [(1,48),(1.25,60),(1.5,72),(2,96)]:
            self.assertEqual(menu_asset_size(scale),expected)


if __name__=='__main__':unittest.main(verbosity=2)
