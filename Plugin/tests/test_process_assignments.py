# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

import types
import unittest
from unittest.mock import patch
import test_panel
from OrcaSlicer_M1D_Compatibility import process_filament_issues

# ============================================================
# ASSIGNMENT TEST
# ============================================================

class AssignmentTest(unittest.TestCase):
    setUp=test_panel.PanelTests.setUp
    tearDown=test_panel.PanelTests.tearDown

    # Provide the setup process helper for the regression fixtures.
    def setup_process(self):
        self.own={"support_filament":0,"support_interface_filament":"3","outer_wall_filament_id":1,
                  "sparse_infill_filament_id":4,"internal_solid_filament_id":0,"unrelated":77}
        self.effective=dict(self.own)
        self.process="Process A"
        self.writes=[]
        original=self.mock.host.preset_bundle

        # Provide the bundle helper for the regression fixtures.
        def bundle():
            b=original()
            b.current_process_preset=lambda:types.SimpleNamespace(name=self.process,config_value=self.own.get)
            b.full_config_value=self.effective.get
            return b
        self.mock.host.preset_bundle=bundle

        # Provide the begin helper for the regression fixtures.
        def begin():
            pending={}

            # Provide the set value helper for the regression fixtures.
            def set_value(k,v):pending[k]=v

            # Provide the commit helper for the regression fixtures.
            def commit():
                self.writes.append(dict(pending))
                self.own.update(pending);self.effective.update(pending)
            return types.SimpleNamespace(set=set_value,commit=commit)
        self.mock.host.preset=types.SimpleNamespace(process=types.SimpleNamespace(begin_update=begin))
        self.panel.on_load()
        self.panel.reminders=False
        self.mock.host.ui.show_dialog=lambda **_:{"decision":"continue"}

    # Display the selected help topic.
    def choose(self,decision):
        self.mock.host.ui.show_dialog=lambda **_:{"decision":decision}
        self.panel.on_message({"action":"mode","value":"Copy"})

    # Verify only explicit nonfirst values.
    def test_only_explicit_nonfirst_values(self):
        self.assertEqual(process_filament_issues({"support_filament":0,"support_interface_filament":"2",
            "outer_wall_filament_id":True,"sparse_infill_filament_id":"1","internal_solid_filament_id":"invalid"}),{"support_interface_filament":2})

    # Verify continue and cancel.
    def test_continue_and_cancel(self):
        self.setup_process()
        self.choose("cancel")
        self.assertEqual(self.mod.STATE.selection.mode,"Multi")
        self.choose("continue")
        self.assertEqual(self.mod.STATE.selection.mode,"Copy")
        self.assertIn("Filament 3",self.panel.snapshot()["assignment_warning"])
        self.assertEqual(self.writes,[])

    # Verify correction unsaved and only conflicting fields.
    def test_correction_unsaved_and_only_conflicting_fields(self):
        self.setup_process()
        class Sync:

            # Initialize the Sync state.
            def __init__(self,target,**_):self.target=target

            # Provide the start helper for the regression fixtures.
            def start(self):self.target()
        with patch.object(self.mod.threading,"Thread",Sync):
            self.choose("correct")
        self.assertEqual(self.writes,[{"support_interface_filament":"1","sparse_infill_filament_id":"1"}])
        self.assertEqual(self.own["unrelated"],77)
        self.assertEqual(self.own["support_filament"],0)
        self.assertEqual(self.panel.snapshot()["assignment_warning"],"")
        self.assertFalse(self.mod.STATE.process_busy)

    # Verify stale consent does not write.
    def test_stale_consent_does_not_write(self):
        self.setup_process()
        class Deferred:

            # Initialize the Deferred state.
            def __init__(self,target,**_):self.target=target

            # Provide the start helper for the regression fixtures.
            def start(self):self_outer.callback=self.target
        self_outer=self
        with patch.object(self.mod.threading,"Thread",Deferred):
            self.choose("correct")
        self.process="Different process"
        self.callback()
        self.assertEqual(self.writes,[])
        self.assertFalse(self.mod.STATE.process_busy)

    # Verify native dialog and direct sidebar correction.
    def test_native_dialog_and_direct_sidebar_correction(self):
        self.setup_process()
        calls=[]
        self.mock.host.ui.message=lambda text,**kw:(calls.append((text,kw)) or "no")
        self.mock.host.ui.show_dialog=lambda **_:self.fail("Native message should be preferred")
        self.panel.on_message({"action":"mode","value":"Copy"})
        self.assertEqual(calls[0][1]["buttons"],"yes_no_cancel")
        self.assertTrue(calls[0][0].startswith(self.mod.ASSIGNMENT_RULE))
        self.assertIn("Support interface: Filament 3 (not Filament 1)",calls[0][0])
        self.assertIn("Sparse infill: Filament 4 (not Filament 1)",calls[0][0])
        self.assertEqual(self.writes,[])
        self.panel.on_message({"action":"poll"})
        self.assertEqual(len(calls),1)
        class Sync:

            # Initialize the Sync state.
            def __init__(self,target,**_):self.target=target

            # Provide the start helper for the regression fixtures.
            def start(self):self.target()
        with patch.object(self.mod.threading,"Thread",Sync):
            self.panel.on_message({"action":"correct_assignments"})
        self.assertEqual(len(calls),1)
        self.assertEqual(self.writes,[{"support_interface_filament":"1","sparse_infill_filament_id":"1"}])
        self.assertEqual(self.panel.snapshot()["assignment_warning"],"")

    # Verify fallback dialog explains assignment rule.
    def test_fallback_dialog_explains_assignment_rule(self):
        self.setup_process()
        calls=[]
        self.mock.host.ui.message=lambda *a,**kw:None
        self.mock.host.ui.show_dialog=lambda **kw:(calls.append(kw["html"]) or {"decision":"continue"})
        self.assertEqual(self.panel.review_assignments(self.mod.assignment_snapshot()),"continue")
        self.assertIn(self.mod.ASSIGNMENT_RULE,calls[0])
        self.assertIn("Support interface: Filament 3 (not Filament 1)",calls[0])
        self.assertIn("Correct only these process defaults to Filament 1?",calls[0])

    # Verify native modal cancel and new assignment prompt.
    def test_native_modal_cancel_and_new_assignment_prompt(self):
        self.setup_process()
        calls=[]
        self.mock.host.ui.message=lambda text,**kw:(calls.append(text) or "cancel")
        self.panel.on_message({"action":"mode","value":"Copy"})
        self.assertEqual(self.mod.STATE.selection.mode,"Multi")
        self.mock.host.ui.message=lambda text,**kw:(calls.append(text) or "no")
        self.panel.on_message({"action":"mode","value":"Copy"})
        self.own["support_interface_filament"]=self.effective["support_interface_filament"]=6
        self.panel.on_message({"action":"poll"});self.panel.on_message({"action":"poll"})
        self.assertEqual(len(calls),3)
        self.assertIn("Filament 6",self.panel.snapshot()["assignment_warning"])
        self.assertFalse(self.mod.STATE.notices)

    # Verify correction failure visible with notifications disabled.
    def test_correction_failure_visible_with_notifications_disabled(self):
        self.setup_process()
        self.panel.on_message({"action":"slicing_notifications","value":False})
        self.panel.on_message({"action":"mode","value":"Copy"})
        self.mock.host.preset.process.begin_update=lambda:(_ for _ in ()).throw(RuntimeError("host denied correction"))
        class Sync:

            # Initialize the Sync state.
            def __init__(self,target,**_):self.target=target

            # Provide the start helper for the regression fixtures.
            def start(self):self.target()
        with patch.object(self.mod.threading,"Thread",Sync):
            self.panel.on_message({"action":"correct_assignments"})
        self.assertIn("host denied correction",self.panel.snapshot()["assignment_result"])
        self.assertIn("Filament 3",self.panel.snapshot()["assignment_warning"])
        self.assertEqual(self.writes,[])

    # Verify multi and non M1D no changes.
    def test_multi_and_non_m1d_no_changes(self):
        self.setup_process()
        self.panel.on_message({"action":"review_assignments"})
        self.assertEqual(self.writes,[])
        self.assertEqual(self.panel.snapshot()["assignment_warning"],"")
        self.profile="Other printer"
        self.panel.on_message({"action":"poll"})
        self.assertEqual(self.writes,[])

# ============================================================
# ASSIGNMENT EXPORT TEST
# ============================================================

class AssignmentExportTest(unittest.TestCase):
    import test_managed_geometry
    helper=test_managed_geometry.ManagedGeometryTests
    setUp=helper.setUp
    tearDown=helper.tearDown
    configure=helper.configure
    idle=helper.idle
    start=helper.start
    change=helper.change
    source=helper.source
    export=helper.export

    # Verify export advisory does not block compatible G-code.
    def test_export_advisory_does_not_block_compatible_gcode(self):
        self.start()
        self.change("mode","Copy")
        text=self.source().replace("; CONFIG_BLOCK_END","; support_interface_filament = 3\n; CONFIG_BLOCK_END")
        result,candidate=self.export(text)
        self.assertEqual(result[0],"success",result)
        self.assertIn("; M1D_PROCESSING_STATUS: SUCCESS",candidate)
        self.assertIn("Process filament assignments: Support interface: Filament 3",self.mod.LOGGER.file.read_text())
