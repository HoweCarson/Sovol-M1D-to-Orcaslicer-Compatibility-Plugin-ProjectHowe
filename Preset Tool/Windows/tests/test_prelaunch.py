# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Completely fresh Orca data directory (not merely a missing active vendor)."""
import json, os, shutil, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import preset_tool as app
import install_m1d as n
import plugin_install as plugin
from test_preset_tool import FakeUI, FixtureUI, sample
from opc_codec import Cache

# ============================================================
# BEFORE FIRST LAUNCH
# ============================================================

class BeforeFirstLaunch(unittest.TestCase):

    # Prepare isolated fixtures for each regression test.
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        self.config=self.base/'AppData/Roaming/OrcaSlicer'
        self.config.parent.mkdir(parents=True)
        self.system=self.config/'system'
        self.res=self.base/'Program Files/OrcaSlicer/resources/profiles'
        self.res.mkdir(parents=True)
        self.backups=self.base/'vendor-backups'
        self.plugin_backups=self.base/'plugin-backups'
        self.bundle=self.base/'Plugin';self.bundle.mkdir()
        self.source=self.bundle/plugin.FILENAME
        self.source.write_bytes(sample('0.2.0'))
        original=os.environ.get('M1D_ORIGINAL_OPC')
        self.original=Path(original).read_bytes() if original else b'fixture original vendor'
        patcher=patch.object(n,'ORIGINAL',n.digest(self.original))
        patcher.start();self.addCleanup(patcher.stop)
        (self.res/'Sovol.opc').write_bytes(self.original)

    # Assert that the operation did not create user settings.
    def assert_no_settings(self):
        self.assertFalse((self.config/'user').exists())
        self.assertEqual([p for p in self.config.iterdir() if p.is_file()],[])

    # Verify plugin preview without configuration does not create it.
    def test_plugin_preview_without_configuration_does_not_create_it(self):
        plan=plugin.plan(self.bundle,self.config)
        self.assertEqual(plan.action,'install')
        self.assertEqual(len(plan.changes),2)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.plugin_backups.exists())
        # The plan remains identical after the vendor step creates the directory.
        self.config.mkdir()
        self.assertEqual(plugin.plan(self.bundle,self.config),plan)

    # Verify plugin only install before first run and restore.
    def test_plugin_only_install_before_first_run_and_restore(self):
        plan=plugin.plan(self.bundle,self.config)
        back=n.transaction(list(plan.changes),self.plugin_backups)
        self.assertEqual((plan.root/plugin.FILENAME).read_bytes(),self.source.read_bytes())
        side=json.loads((plan.root/plugin.SIDECAR).read_text())
        self.assertTrue(side['enabled'])
        self.assertFalse(side['permissions']['full_access'])
        self.assertEqual(side['permissions']['fs_readwrite'],[])
        self.assertFalse(self.system.exists());self.assert_no_settings()
        n.transaction(app.plugin_restore(back,self.config),self.plugin_backups)
        self.assertFalse((plan.root/plugin.FILENAME).exists())
        self.assertFalse((plan.root/plugin.SIDECAR).exists())
        self.assert_no_settings()

    # Verify wrong config and plugin path types still rejected.
    def test_wrong_config_and_plugin_path_types_still_rejected(self):
        self.config.write_text('not a directory')
        with self.assertRaisesRegex(ValueError,'Expected an OrcaSlicer directory'):
            plugin.plan(self.bundle,self.config)
        self.config.unlink();self.config.mkdir()
        (self.config/'orca_plugins').write_text('not a folder')
        with self.assertRaisesRegex(ValueError,'Expected an OrcaSlicer directory'):
            plugin.plan(self.bundle,self.config)

    # Verify linked configuration is rejected.
    def test_linked_configuration_is_rejected(self):
        elsewhere=self.base/'elsewhere';elsewhere.mkdir()
        try:self.config.symlink_to(elsewhere,target_is_directory=True)
        except (OSError,NotImplementedError):self.skipTest('No symlink privileges')
        with self.assertRaisesRegex(ValueError,'Linked path'):
            plugin.plan(self.bundle,self.config)
        self.assertEqual(list(elsewhere.iterdir()),[])

    # Verify elevated helper can stage before first launch.
    def test_elevated_helper_can_stage_before_first_launch(self):
        before=plugin.plan(self.bundle,self.config)
        _,changes=n.plan(self.res,self.system,allow_missing_active=True)
        req=self.base/'request.json'
        data={'config':str(self.config),'backup_home':str(self.backups),
              'resource':str(self.res),'restore':None,
              'allow_missing_active':True,'expected':app.fingerprint(changes)}
        req.write_text(json.dumps(data))
        self.assertFalse(self.config.exists())
        with patch.object(app,'account_paths',return_value=(self.config,self.backups,self.plugin_backups)):
            self.assertEqual(app.elevated_helper(req),0)
        self.assertEqual(n.digest((self.res/'Sovol.opc').read_bytes()),n.PATCHED)
        self.assertEqual(n.digest((self.system/'Sovol.opc').read_bytes()),n.PATCHED)
        self.assertEqual(plugin.plan(self.bundle,self.config),before)
        self.assert_no_settings()
        n.transaction(list(before.changes),self.plugin_backups)
        self.assertTrue((before.root/plugin.FILENAME).is_file())
        self.assertFalse(json.loads((before.root/plugin.SIDECAR).read_text())['permissions']['full_access'])

    # Verify both components before first launch cancel then accept.
    def test_both_components_before_first_launch_cancel_then_accept(self):
        fake=FakeUI();confirms=[];infos=[];accept=[False]

        # Ask for user approval before committing the previewed operation.
        def confirm(title,msg,**kw):
            confirms.append((title,msg,kw));return accept[0]
        fake.module.messagebox.askyesno=confirm
        fake.module.messagebox.showinfo=lambda title,msg,**kw:infos.append((title,msg))

        # Send current panel state to the visible dock.
        def sync(ui,job,done):done(job(lambda _:None))
        with patch.dict(sys.modules,{'tkinter':fake.module}),patch.dict(os.environ,{'LOCALAPPDATA':str(self.base)}),patch.object(app,'BASE',self.base),patch.object(app,'account_paths',return_value=(self.config,self.backups,self.plugin_backups)),patch.object(app.App,'run',sync),patch.object(n,'find_resource',return_value=self.res),patch.object(n,'require_closed'):
            ui=app.App(fake.module.Tk(),ui_factory=FixtureUI)
            fake.click('Install M1D & Plugin')
            self.assertIn('Install local v0.2.0',ui.plugin_info.get())
            fake.click('Check status')
            self.assertFalse(self.config.exists());self.assertFalse(confirms)
            self.assertIn('No existing OrcaSlicer user folder',infos[-1][1])
            fake.click('Install selected')
            self.assertEqual(confirms[-1][0],'First-time Sovol installation')
            self.assertEqual(confirms[-1][1],n.FIRST_TIME_VENDOR_WARNING)
            self.assertEqual(confirms[-1][2]['default'],'no')
            self.assertFalse(self.config.exists());self.assertFalse(self.backups.exists());self.assertFalse(self.plugin_backups.exists())
            self.assertEqual((self.res/'Sovol.opc').read_bytes(),self.original)
            accept[0]=True;fake.click('Install selected')
            self.assertEqual(fake.errors,[])
            self.assertEqual(ui.ui.guide_calls[-1][0],'activate')
            self.assertEqual(set(p.name for p in self.config.iterdir()),{'system','orca_plugins'})
            self.assert_no_settings()
            for root in (self.res,self.system):
                data=(root/'Sovol.opc').read_bytes()
                self.assertEqual(n.digest(data),n.PATCHED)
                cache=Cache(data)
                self.assertTrue(any(model.id=='Sovol M1D' and '0.4' in model.variants for v in cache.vendors for model in v.models))
                self.assertTrue(any(m.name=='Sovol M1D 0.4 nozzle' for m in cache.groups['machine']))
                for rel in n.FILES:
                    self.assertTrue((root/rel).is_file())
            plugin_root=self.config/'orca_plugins'/plugin.FILENAME
            self.assertEqual((plugin_root/plugin.FILENAME).read_bytes(),self.source.read_bytes())
            self.assertFalse(json.loads((plugin_root/plugin.SIDECAR).read_text())['permissions']['full_access'])
            self.assertTrue(self.backups.is_dir());self.assertTrue(self.plugin_backups.is_dir())
            # Orca can remove disabled active vendors during its initialization.
            # Even if it does so, the setup wizard can read the patched resource.
            shutil.rmtree(self.system)
            cache=Cache((self.res/'Sovol.opc').read_bytes())
            self.assertTrue(any(model.id=='Sovol M1D' and '0.4' in model.variants for v in cache.vendors for model in v.models))
            self.assertTrue((self.res/'Sovol/Sovol M1D_cover.png').is_file())

if __name__=='__main__':unittest.main(verbosity=2)
