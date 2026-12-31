# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

import unittest, tempfile, json, sys, os, fcntl, subprocess
from unittest.mock import patch
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import preset_tool as tool, platform_paths as p, plugin_install as pi
import install_m1d as n, opc_codec as codec, m1d_filament_migrator as m

# ============================================================
# PORTABLE
# ============================================================

class Portable(unittest.TestCase):

    # Prepare isolated fixtures for each regression test.
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.home=Path(self.tmp.name).resolve()
        self.config=self.home/'OrcaSlicer'
        self.config.mkdir()
        (self.config/'user').mkdir()
        self.old=p.CONFIG_OVERRIDE
        p.CONFIG_OVERRIDE=self.config
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr,p,'CONFIG_OVERRIDE',self.old)

    # Verify paths.
    def test_paths(self):
        self.assertEqual(p.config_candidates(self.home,'darwin',{})[0],self.home/'Library/Application Support/OrcaSlicer')
        self.assertEqual(p.config_candidates(self.home,'linux',{'XDG_CONFIG_HOME':str(self.home/'custom')})[0],self.home/'custom/OrcaSlicer')
        self.assertEqual(p.select_config(str(self.config),home=self.home),self.config)
        self.assertEqual(m.orca_auto(),str(self.config))
        self.assertEqual(p.backup_home(self.home,'darwin'),self.home/'Library/Application Support/Project Howe')
        self.assertEqual(p.backup_home(self.home,'linux'),self.home/'.local/share/Project Howe')

    # Verify ambiguous.
    def test_ambiguous(self):
        candidates=p.config_candidates(self.home,'linux',{})
        for d in candidates:
            (d/'user').mkdir(parents=True)
        with self.assertRaisesRegex(ValueError,'Multiple'):p.select_config(home=self.home,platform='linux',environ={})

    # Verify flatpak.
    def test_flatpak(self):
        d=p.config_candidates(self.home,'linux',{})[-1]
        (d/'user').mkdir(parents=True)
        self.assertEqual(p.select_config(home=self.home,platform='linux',environ={}),d)

    # Verify unknown and symlink.
    def test_unknown_and_symlink(self):
        with self.assertRaises(ValueError):p.select_config(str(self.home/'missing'),home=self.home)
        link=self.home/'link'; link.symlink_to(self.config,target_is_directory=True)
        with self.assertRaisesRegex(ValueError,'Linked'):p.select_config(str(link),home=self.home)

    # Verify process.
    def test_process(self):
        for stdout,answer in [('/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer\n',True),('orca-slicer\n',True),('python3\n',False)]:
            with patch.object(p.subprocess,'run',return_value=subprocess.CompletedProcess([],0,stdout,'')):
                self.assertEqual(p.orca_running(),answer)
        with patch.object(p.subprocess,'run',side_effect=OSError()):
            self.assertIsNone(p.orca_running())
            with self.assertRaises(ValueError):n.require_closed()

    # Verify plugin install restore.
    def test_plugin_install_restore(self):
        plan=pi.plan(ROOT/'Plugin',self.config)
        self.assertEqual((plan.version,plan.action),('0.2.0-beta.5','install'))
        self.assertFalse((self.config/'orca_plugins').exists())
        state=json.loads(plan.changes[0][2])
        self.assertFalse(state['permissions']['full_access'])
        with patch.object(n,'running',return_value=False):
            back=n.transaction(plan.changes,self.home/'backups')
            self.assertEqual(pi.plan(ROOT/'Plugin',self.config).action,'same')
            restored=tool.plugin_restore(back,self.config)
            n.transaction(restored,self.home/'backups')
        self.assertFalse((plan.root/pi.FILENAME).exists())

    # Verify lock inode.
    def test_lock_inode(self):
        lock=pi.session_lock_path(self.home)
        lock.parent.mkdir(parents=True);lock.touch()
        inode=lock.stat().st_ino
        with lock.open('rb') as f:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with self.assertRaises(OSError):pi.clear_session_lock(lambda:None,self.home)
        pi.clear_session_lock(lambda:None,self.home)
        self.assertEqual(lock.stat().st_ino,inode)

    # Verify native fixture.
    def test_native_fixture(self):
        contents=n.verify_package()
        self.assertEqual(n.digest(contents['Sovol.opc']),n.PATCHED)
        cache=codec.Cache(contents['Sovol.opc'])
        self.assertEqual(len(cache.groups['machine']),35)
        sysdir=self.config/'system';sysdir.mkdir()
        # Original hash path exercised with synthetic original, never distributed.
        original=b'test original';(sysdir/'Sovol.opc').write_bytes(original)
        outside=self.home/'resources';outside.mkdir();(outside/'Sovol.opc').write_bytes(b'external')
        with patch.object(n,'ORIGINAL',n.digest(original)),patch.object(n,'running',return_value=False):
            _,changes=n.plan(outside,sysdir)
            self.assertTrue(all(x[0].is_relative_to(sysdir) for x in changes))
            back,_=tool.run_vendor(outside,self.config,self.home/'backup',changes,None,lambda _:None)
            self.assertEqual((sysdir/'Sovol.opc').read_bytes(),contents['Sovol.opc'])
            self.assertEqual((outside/'Sovol.opc').read_bytes(),b'external')
            self.assertFalse(n.plan(outside,sysdir)[1])
            changes=tool.vendor_restore(back,outside,self.config)
            tool.run_vendor(outside,self.config,self.home/'backup',changes,back,lambda _:None)
            self.assertEqual((sysdir/'Sovol.opc').read_bytes(),original)

    # Verify invalid native.
    def test_invalid_native(self):
        sysdir=self.config/'system';sysdir.mkdir()
        with self.assertRaisesRegex(ValueError,'missing'):n.plan(sysdir,sysdir)
        (sysdir/'Sovol.opc').write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError,'Unsupported'):n.plan(sysdir,sysdir)
        with self.assertRaisesRegex(ValueError,'First-time'):n.plan(sysdir,sysdir,allow_missing_active=True)
        (sysdir/'Sovol.json').write_text('{}')
        with self.assertRaisesRegex(ValueError,'JSON'):n.plan(sysdir,sysdir)

if __name__=='__main__':unittest.main()
