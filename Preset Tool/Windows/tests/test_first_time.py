# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""First-time Sovol installation: isolated filesystem and controller tests."""
import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import preset_tool as app
import install_m1d as n
import plugin_install as plugin
from test_preset_tool import FakeUI, FixtureUI, sample

# ============================================================
# FIRST TIME
# ============================================================

class FirstTime(unittest.TestCase):

    # Prepare isolated fixtures for each regression test.
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.addCleanup(self.t.cleanup)
        self.root=Path(self.t.name);self.resource=self.root/'resources/profiles'
        self.resource.mkdir(parents=True)
        self.config=self.root/'OrcaSlicer';self.system=self.config/'system'
        self.backup=self.root/'vendor';self.pbackup=self.root/'plugin-backup'
        # The full original fixture is optional for distribution. Use it when available.
        original=os.environ.get('M1D_ORIGINAL_OPC')
        self.old=Path(original).read_bytes() if original else b'fixture factory vendor'
        self._patch_original()
        (self.resource/'Sovol.opc').write_bytes(self.old)
        self.user=self.config/'user/default/filament/My PLA.json'
        self.user.parent.mkdir(parents=True);self.user.write_text('untouched')

    # Provide the patch original helper for the regression fixtures.
    def _patch_original(self):
        patcher=patch.object(n,'ORIGINAL',n.digest(self.old));patcher.start();self.addCleanup(patcher.stop)

    # Prepare the requested changes for review before applying them.
    def preview(self):return n.plan(self.resource,self.system,allow_missing_active=True)[1]

    # Verify ordinary plan requires confirmation.
    def test_ordinary_plan_requires_confirmation(self):
        with self.assertRaisesRegex(ValueError,'explicit confirmation'):
            n.plan(self.resource,self.system)
        self.assertFalse(self.system.exists())

    # Verify preview install and restore to absent.
    def test_preview_install_and_restore_to_absent(self):
        changes=self.preview();self.assertTrue(n.first_time_install(changes,self.system))
        self.assertFalse(self.system.exists());self.assertFalse(self.backup.exists())
        back,warn=app.run_vendor(self.resource,self.config,self.backup,changes,None,lambda _:None,allow_missing_active=True)
        self.assertIsNone(warn)
        for root in (self.resource,self.system):
            self.assertEqual(n.digest((root/'Sovol.opc').read_bytes()),n.PATCHED)
        rows=json.loads((back/'restore.json').read_text())
        self.assertEqual(next(r for r in rows if r['path']==str(self.system/'Sovol.opc'))['backup'],None)
        self.assertIsNotNone(next(r for r in rows if r['path']==str(self.resource/'Sovol.opc'))['backup'])
        self.assertEqual(self.preview(),[])
        n.transaction(app.vendor_restore(back,self.resource,self.config),self.backup)
        self.assertEqual((self.resource/'Sovol.opc').read_bytes(),self.old)
        self.assertFalse((self.system/'Sovol.opc').exists())
        self.assertEqual(self.user.read_text(),'untouched')

    # Verify existing partial assets backed up.
    def test_existing_partial_assets_backed_up(self):
        asset=self.system/'Sovol/Sovol M1D_cover.png';asset.parent.mkdir(parents=True);asset.write_bytes(b'prior image')
        keep=asset.parent/'Other model.png';keep.write_bytes(b'keep')
        back=n.transaction(self.preview(),self.backup)
        n.transaction(app.vendor_restore(back,self.resource,self.config),self.backup)
        self.assertEqual(asset.read_bytes(),b'prior image');self.assertEqual(keep.read_bytes(),b'keep')

    # Verify existing vendor still validated.
    def test_existing_vendor_still_validated(self):
        self.system.mkdir()
        active=self.system/'Sovol.opc';active.write_bytes(b'wrong revision')
        with self.assertRaisesRegex(ValueError,'Unsupported Sovol.opc'):self.preview()
        active.write_bytes(self.old)
        self.assertFalse(n.first_time_install(self.preview(),self.system))

    # Verify factory wrong revision refused.
    def test_factory_wrong_revision_refused(self):
        (self.resource/'Sovol.opc').write_bytes(b'wrong revision')
        with self.assertRaisesRegex(ValueError,'Unsupported Sovol.opc'):self.preview()
        self.assertFalse(self.system.exists())

    # Verify mixed JSON and directory refused.
    def test_mixed_json_and_directory_refused(self):
        self.system.mkdir()
        index=self.system/'Sovol.json';index.write_text('{}')
        with self.assertRaisesRegex(ValueError,'JSON vendor index'):self.preview()
        index.unlink();(self.system/'Sovol.opc').mkdir()
        with self.assertRaisesRegex(ValueError,'Not a regular file'):self.preview()

    # Verify changed active after confirmation stops.
    def test_changed_active_after_confirmation_stops(self):
        changes=self.preview()
        self.system.mkdir();(self.system/'Sovol.opc').write_bytes(self.old)
        with self.assertRaisesRegex(ValueError,'changed after preview'):
            app.run_vendor(self.resource,self.config,self.backup,changes,None,lambda _:None,allow_missing_active=True)
        self.assertFalse(self.backup.exists());self.assertEqual((self.resource/'Sovol.opc').read_bytes(),self.old)

    # Verify helper requires confirmation and fingerprint.
    def test_helper_requires_confirmation_and_fingerprint(self):
        changes=self.preview()
        req=self.root/'request.json'
        data={'config':str(self.config),'backup_home':str(self.backup),'resource':str(self.resource),'expected':app.fingerprint(changes),'restore':None}
        with patch.object(app,'account_paths',return_value=(self.config,self.backup,self.pbackup)):
            req.write_text(json.dumps(data));self.assertEqual(app.elevated_helper(req),1)
            data['allow_missing_active']=True;data['expected']=[]
            req.write_text(json.dumps(data));self.assertEqual(app.elevated_helper(req),1)
            self.assertFalse(self.system.exists())
            data['expected']=app.fingerprint(changes)
            req.write_text(json.dumps(data));self.assertEqual(app.elevated_helper(req),0)
            self.assertEqual(n.digest((self.system/'Sovol.opc').read_bytes()),n.PATCHED)

    # Verify gui check cancel accept and repeat.
    def test_gui_check_cancel_accept_and_repeat(self):
        fake=FakeUI();bundle=self.root/'Plugin';bundle.mkdir()
        (bundle/plugin.FILENAME).write_bytes(sample('0.2.0'))
        confirms=[];accept=[False];infos=[]

        # Ask for user approval before committing the previewed operation.
        def confirm(title,msg,**kw):confirms.append((title,msg,kw));return accept[0]
        fake.module.messagebox.askyesno=confirm
        fake.module.messagebox.showinfo=lambda title,msg,**kw:infos.append((title,msg))

        # Send current panel state to the visible dock.
        def sync(ui,job,done):done(job(lambda _:None))
        with patch.dict(sys.modules,{'tkinter':fake.module}),patch.dict(os.environ,{'LOCALAPPDATA':str(self.root)}),patch.object(app,'BASE',self.root),patch.object(app,'account_paths',return_value=(self.config,self.backup,self.pbackup)),patch.object(app.App,'run',sync),patch.object(n,'find_resource',return_value=self.resource),patch.object(n,'require_closed'):
            ui=app.App(fake.module.Tk(),ui_factory=FixtureUI)
            fake.click('Install M1D & Plugin')
            fake.click('Check status')
            self.assertFalse(confirms);self.assertFalse(self.system.exists())
            self.assertIn('First-time installation requires confirmation',infos[-1][1])
            fake.click('Install selected')
            self.assertEqual(confirms[-1][0],'First-time Sovol installation')
            self.assertEqual(confirms[-1][2]['default'],'no')
            self.assertEqual(confirms[-1][1],n.FIRST_TIME_VENDOR_WARNING)
            self.assertEqual(confirms[-1][1],(
                "It looks like you just installed OrcaSlicer or have never used a Sovol printer in OrcaSlicer. "
                "No backup of existing active Sovol presets is available.\n\n"
                "Continue with the installation? Select Yes only if you just installed OrcaSlicer or have never "
                "used a Sovol printer in OrcaSlicer. Otherwise, select No."
            ))
            self.assertFalse(self.system.exists());self.assertFalse(self.backup.exists())
            self.assertFalse((self.config/'orca_plugins').exists())
            accept[0]=True;fake.click('Install selected')
            self.assertEqual(len(confirms),2)
            self.assertEqual(n.digest((self.system/'Sovol.opc').read_bytes()),n.PATCHED)
            self.assertTrue((self.config/'orca_plugins'/plugin.FILENAME/plugin.FILENAME).exists())
            fake.click('Install selected')
            self.assertEqual(confirms[-1][0],'Confirm installation')
            self.assertNotIn('No backup of existing active Sovol presets',confirms[-1][1])
            self.assertEqual(self.user.read_text(),'untouched')

    # Verify first time forced plugin requires separate confirmation.
    def test_first_time_forced_plugin_requires_separate_confirmation(self):
        fake=FakeUI();bundle=self.root/'Plugin';bundle.mkdir()
        script=bundle/plugin.FILENAME;script.write_bytes(sample('0.2.0-beta.3ex'))
        installed=plugin.plan(bundle,self.config)
        n.transaction(list(installed.changes),self.pbackup)
        script.write_bytes(sample('0.2.0-beta.2'))
        confirms=[];responses=iter((True,False,True,True))

        # Ask for user approval before committing the previewed operation.
        def confirm(title,msg,**kw):
            confirms.append((title,msg,kw));return next(responses)
        fake.module.messagebox.askyesno=confirm

        # Send current panel state to the visible dock.
        def sync(ui,job,done):done(job(lambda _:None))
        with patch.dict(sys.modules,{'tkinter':fake.module}),patch.dict(os.environ,{'LOCALAPPDATA':str(self.root)}),patch.object(app,'BASE',self.root),patch.object(app,'account_paths',return_value=(self.config,self.backup,self.pbackup)),patch.object(app.App,'run',sync),patch.object(n,'find_resource',return_value=self.resource),patch.object(n,'require_closed'):
            ui=app.App(fake.module.Tk(),ui_factory=FixtureUI)
            fake.click('Install M1D & Plugin')
            ui.force.set(True)
            fake.click('Install selected')
            self.assertEqual([x[0] for x in confirms],['First-time Sovol installation','Confirm forced plugin installation'])
            self.assertEqual(confirms[0][1],n.FIRST_TIME_VENDOR_WARNING)
            self.assertEqual(confirms[0][2]['default'],'no')
            self.assertEqual(confirms[1][2]['default'],'no')
            self.assertIn('0.2.0-beta.3ex',confirms[1][1]);self.assertIn('0.2.0-beta.2',confirms[1][1])
            self.assertFalse(self.system.exists())
            self.assertEqual(plugin.metadata((installed.root/plugin.FILENAME).read_bytes()),'0.2.0-beta.3ex')
            ui.force.set(True)
            fake.click('Install selected')
            self.assertEqual(len(confirms),4)
            self.assertEqual(n.digest((self.system/'Sovol.opc').read_bytes()),n.PATCHED)
            self.assertEqual(plugin.metadata((installed.root/plugin.FILENAME).read_bytes()),'0.2.0-beta.2')

if __name__=='__main__':unittest.main(verbosity=2)
