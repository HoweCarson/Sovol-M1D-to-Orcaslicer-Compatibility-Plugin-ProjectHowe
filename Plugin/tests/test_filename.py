# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Only legacy filename migration remains in beta; native output names are untouched."""
import unittest
import json
from unittest.mock import patch
import types
from OrcaSlicer_M1D_Compatibility import filename_with_suffix,Selection,ReviewError
import test_panel

# ============================================================
# TEMPLATE TESTS
# ============================================================

class TemplateTests(unittest.TestCase):

    # Verify modes and preserve placeholders.
    def test_modes_and_preserve_placeholders(self):
        base="{plate_name}_{print_time}.gcode"
        for mode,tool,suffix in (("Multi",0,"_Multi"),("Single",4,"_Single_T4"),("Copy",2,"_Copy_T0-T2"),("Mirror",6,"_Mirror_T0-T6")):
            with self.subTest(mode=mode):
                self.assertEqual(filename_with_suffix(base,Selection(mode,tool)),base[:-6]+suffix+".gcode")
        self.assertEqual(filename_with_suffix("Cube.GCODE.3MF",Selection()),"Cube_Multi.GCODE.3MF")
        self.assertEqual(filename_with_suffix("Cube",Selection()),"Cube_Multi")

    # Verify unowned suffix not removed.
    def test_unowned_suffix_not_removed(self):
        self.assertEqual(filename_with_suffix("Cube_Multi.gcode",Selection()),"Cube_Multi.gcode")
        with self.assertRaises(ReviewError):filename_with_suffix("Cube_Multi.gcode",Selection("Single",1))

    # Verify bad input no guess.
    def test_bad_input_no_guess(self):
        for v in ("",None,"abc.txt","foo\nbar.gcode"):
            with self.assertRaises(ReviewError):filename_with_suffix(v,Selection())

# ============================================================
# SYNC
# ============================================================

class Sync:

    # Initialize the Sync state.
    def __init__(self,target,**_):self.target=target

    # Provide the start helper for the regression fixtures.
    def start(self):self.target()

# ============================================================
# FILENAME HOST TESTS
# ============================================================

class FilenameHostTests(unittest.TestCase):
    setUp=test_panel.PanelTests.setUp
    tearDown=test_panel.PanelTests.tearDown

    # Provide the setup filename helper for the regression fixtures.
    def setup_filename(self):
        self.process="Native M1D process"
        self.base="{plate_name}_{print_time}.gcode"
        self.templates={self.process:self.base,"Second process":"{input_filename_base}.GCODE"}
        self.writes=[]
        self.bad_effective=False
        self.fail=False
        self.metadata="original"
        self.change_metadata_on_commit=False
        original=self.mock.host.preset_bundle

        # Provide the bundle helper for the regression fixtures.
        def bundle():
            b=original()
            b.current_process_preset=lambda:types.SimpleNamespace(name=self.process,file="test/"+self.process+"/"+self.metadata,
                         bundle_id="Sovol/"+self.metadata,config_value=lambda k:self.templates[self.process] if k=="filename_format" else None)
            b.full_config_value=lambda k:("other.gcode" if self.bad_effective else self.templates[self.process]) if k=="filename_format" else None
            return b
        self.mock.host.preset_bundle=bundle

        # Provide the begin helper for the regression fixtures.
        def begin():
            pending={}

            # Provide the set value helper for the regression fixtures.
            def set_value(k,v):pending[k]=v

            # Provide the commit helper for the regression fixtures.
            def commit():
                if self.fail:raise RuntimeError("unsupported process transaction")
                self.writes.append((self.process,dict(pending)))
                self.templates[self.process]=pending["filename_format"]
                if self.change_metadata_on_commit:self.metadata+="x"
            return types.SimpleNamespace(set=set_value,commit=commit)
        self.mock.host.preset=types.SimpleNamespace(process=types.SimpleNamespace(begin_update=begin))
        self.panel.reminders=False
        self.mod.save_preferences(self.mod.PREF_PATH,mode_reminders=False)
        with patch.object(self.mod.threading,"Thread",Sync):
            self.panel.on_load()

    # Provide the action helper for the regression fixtures.
    def action(self,action,value=None):
        with patch.object(self.mod.threading,"Thread",Sync):
            self.panel.on_message({"action":action,"value":value})


    # Provide the seed legacy helper for the regression fixtures.
    def seed_legacy(self,metadata="original"):
        self.templates[self.process]=self.base[:-6]+"_Multi.gcode"
        key=json.dumps([self.process,"test/"+self.process+"/"+metadata,"Sovol/"+metadata])
        entry=dict(base=self.base,applied=self.templates[self.process],previous=self.templates[self.process])
        self.mod.save_preferences(self.mod.filename_journal_path(),entries={key:entry})
        return key,entry

    # Verify no preset edits new install.
    def test_no_preset_edits_new_install(self):
        self.setup_filename()
        for mode in ("Single","Copy","Mirror","Multi"):
            self.action("mode",mode)
        # Obsolete preferences and messages must not revive automatic naming.
        self.mod.save_preferences(self.mod.PREF_PATH,append_filename=True)
        self.panel.load_preferences()
        self.action("append_filename",True)
        self.assertFalse(hasattr(self.mod.STATE,"append_filename"))
        self.assertEqual(self.templates[self.process],self.base)
        self.assertEqual(self.writes,[])
        self.assertFalse(self.mod.filename_journal_path().exists())

    # Verify restore exact legacy template once.
    def test_restore_exact_legacy_template_once(self):
        self.setup_filename();self.seed_legacy()
        self.action("poll")
        self.assertEqual(self.templates[self.process],self.base)
        self.assertEqual(self.mod.filename_journal(),{})
        self.action("mode","Copy");self.action("poll")
        self.assertEqual(len(self.writes),1)

    # Verify restore legacy after metadata change.
    def test_restore_legacy_after_metadata_change(self):
        self.setup_filename();self.seed_legacy()
        self.metadata="rebuilt"
        self.action("poll")
        self.assertEqual(self.templates[self.process],self.base)
        self.assertEqual(self.mod.filename_journal(),{})

    # Verify restore even with old disabled preference.
    def test_restore_even_with_old_disabled_preference(self):
        self.setup_filename();self.seed_legacy()
        self.mod.save_preferences(self.mod.PREF_PATH,append_filename=False)
        self.panel.load_preferences()
        self.action("poll")
        self.assertEqual(self.templates[self.process],self.base)
        self.assertFalse(hasattr(self.mod.STATE,"append_filename"))

    # Verify user modified legacy template preserved.
    def test_user_modified_legacy_template_preserved(self):
        self.setup_filename();self.seed_legacy()
        self.templates[self.process]="custom.gcode"
        self.action("poll")
        self.assertEqual(self.templates[self.process],"custom.gcode")
        self.assertEqual(self.writes,[])

    # Verify legacy mismatch and failed write nonblocking.
    def test_legacy_mismatch_and_failed_write_nonblocking(self):
        self.setup_filename();self.seed_legacy()
        self.bad_effective=True;self.action("poll")
        self.assertEqual(self.writes,[])
        self.assertIn("differ",self.mod.STATE.filename_recovery_status)
        self.bad_effective=False;self.fail=True;self.action("refresh")
        self.assertIn("unsupported process transaction",self.mod.STATE.filename_recovery_status)
        self.fail=False;self.action("refresh")
        self.assertEqual(self.templates[self.process],self.base)

    # Verify ambiguous legacy record preserved.
    def test_ambiguous_legacy_record_preserved(self):
        self.setup_filename();key,entry=self.seed_legacy()
        ledger={key:entry,json.dumps([self.process,"another","bundle"]):entry}
        self.mod.save_preferences(self.mod.filename_journal_path(),entries=ledger)
        self.metadata="different";self.action("poll")
        self.assertEqual(self.writes,[])
        self.assertIn("Multiple filename ownership",self.mod.STATE.filename_recovery_status)


# ============================================================
# NATIVE NAMING TESTS
# ============================================================

class NativeNamingTests(unittest.TestCase):
    setUp=test_panel.PanelTests.setUp
    tearDown=test_panel.PanelTests.tearDown

    # Verify manual names in all modes.
    def test_manual_names_in_all_modes(self):
        from pathlib import Path
        from test_core import fixture
        m=self.mod
        self.mock.slicing.Step=types.SimpleNamespace(psGCodePostProcess="post")
        self.mock.PluginResult.FatalError="fatal"
        self.mock.LifecycleEvtCode=types.SimpleNamespace(Ok="ok",Error="error")
        m.STATE.set_profile("Sovol M1D",7)
        m.STATE.managed_geometry=False
        m.save_preferences(m.PREF_PATH,append_filename=True)
        self.panel.load_preferences()
        root=Path(self.temp.name)
        work=root/"working.gcode"
        pipeline=m.ReviewPipeline()
        self.assertFalse(hasattr(pipeline,"on_lifecycle_event"))
        self.assertFalse(hasattr(m,"complete_export_names"))
        for i,(mode,tool) in enumerate((("Multi",0),("Single",4),("Copy",2),("Mirror",6))):
            with self.subTest(mode=mode):
                m.STATE.set_mode(mode);m.STATE.set_tool(tool)
                m.STATE.slice_revision=m.STATE.revision
                work.write_text(fixture())
                final=root/f"My file {i}.gcode"
                final.write_bytes(b"existing file")
                ctx=types.SimpleNamespace(step="post",gcode_path=str(work),orca_version="2.5.4",host="File",output_name=str(final))
                with patch.object(m.os,"rename",side_effect=AssertionError("Unexpected rename")):
                    r=pipeline.execute(ctx)
                    self.assertEqual(r[0],"success",r)
                    self.assertIn("; M1D_PROCESSING_STATUS: SUCCESS",work.read_text())
                    self.assertEqual(final.read_bytes(),b"existing file")
                    # Simulate Orca's normal copy to the user-selected destination.
                    final.write_bytes(work.read_bytes())
                    self.panel.on_lifecycle_event("GCodeExportFinished",types.SimpleNamespace(code="ok",msg=str(final),name="model"))
                    self.panel.on_lifecycle_event("SlicingJobComplete",types.SimpleNamespace(code="ok"))
                    self.assertTrue(final.exists())
                    self.assertEqual(final.read_bytes(),work.read_bytes())
                    self.assertEqual(m.STATE.last_statistics["filename"],final.name)
        self.assertEqual(len(list(root.glob("*.gcode"))),5)
        self.assertFalse(m.filename_journal_path().exists())
