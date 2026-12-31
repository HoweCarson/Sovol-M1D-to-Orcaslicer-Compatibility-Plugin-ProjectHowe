# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Mock transaction and control-to-worker integration; no native runtime claims."""
import types
import time
import test_panel
from test_core import fixture

# Inherit fixture setup/teardown without inheriting its test methods.
import unittest

# ============================================================
# REVISION ADAPTER
# ============================================================

class RevisionAdapter(unittest.TestCase):
    setUp=test_panel.PanelTests.setUp
    tearDown=test_panel.PanelTests.tearDown

    # Provide the configure helper for the regression fixtures.
    def configure(self,serialized=False):
        self.panel.on_load()
        self.mods=[]
        self.start="G28\nSTART_PRINT\n"
        if serialized: self.start=self.start.replace("\n",r"\n")
        self.initial=self.start
        self.system=False
        self.external=False
        self.no_apply=False
        self.geom={"printable_area":"0x0,360x0,360x300,0x300",
                   "extruder_printable_area":"known raw geometry","bed_exclude_area":"0x0"}

        # Provide the preset helper for the regression fixtures.
        def preset():
            return types.SimpleNamespace(name=self.profile,is_user=lambda:not (self.system or self.external),is_system=self.system,
                config_value=lambda k:self.start if k=="machine_start_gcode" else self.geom[k])
        self.mock.host.preset_bundle=lambda:types.SimpleNamespace(current_printer_preset=preset,current_filament_preset_names=lambda:["PLA"]*7)

        # Provide the begin helper for the regression fixtures.
        def begin():
            pending={}

            # Provide the set value helper for the regression fixtures.
            def set_value(k,v):
                self.mods.append((k,v))
                pending[k]=v

            # Provide the commit helper for the regression fixtures.
            def commit():
                if not self.no_apply:
                    for k,v in pending.items():
                        assert k=="machine_start_gcode"
                        self.start=v.replace("\n",r"\n") if serialized else v
                return {"ok":not self.no_apply}
            return types.SimpleNamespace(set=set_value,commit=commit)
        self.mock.host.preset=types.SimpleNamespace(printer=types.SimpleNamespace(begin_update=begin))
        self.panel.reminders=False

    # Provide the idle helper for the regression fixtures.
    def idle(self):
        deadline=time.monotonic()+3
        while self.mod.STATE.revision_busy and time.monotonic()<deadline:
            time.sleep(.01)
        self.assertFalse(self.mod.STATE.revision_busy)

    # Verify enable automatic mode tool thermal restore.
    def test_enable_automatic_mode_tool_thermal_restore(self):
        self.configure()
        cap=self.mod.ExperimentalRevision()
        self.assertEqual(cap.execute()[0],"success")
        self.assertIn("M1D_SLICE_REVISION: 1",self.start)
        self.panel.on_message({"action":"mode","value":"Single"});self.idle()
        self.assertIn("M1D_SLICE_REVISION: 2",self.start)
        self.panel.on_message({"action":"tool","value":2});self.idle()
        self.assertIn("M1D_SLICE_REVISION: 3",self.start)
        self.panel.on_message({"action":"thermal","value":{"lead":15,"keep_hot":40,"standby":135}});self.idle()
        self.assertIn("M1D_SLICE_REVISION: 4",self.start)
        self.panel.on_message({"action":"mode","value":"Multi"});self.idle()
        self.assertIn("M1D_SLICE_REVISION: 5",self.start)
        self.assertEqual(self.start.count("M1D_SLICE_REVISION:"),1)
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(self.start,self.initial)
        self.assertIsNone(self.mod.STATE.revision_experiment)
        self.assertEqual({k for k,v in self.mods},{"machine_start_gcode"})

    # Verify native serialized start enable automatic restore.
    def test_native_serialized_start_enable_automatic_restore(self):
        self.configure(serialized=True)
        cap=self.mod.ExperimentalRevision()
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(self.start,self.initial+r"; M1D_SLICE_REVISION: 1\n; M1D_SLICE_CYCLE: 1\n")
        self.assertNotIn("\n",self.start)
        self.panel.on_message({"action":"mode","value":"Single"});self.idle()
        self.assertEqual(self.start,self.initial+r"; M1D_SLICE_REVISION: 2\n; M1D_SLICE_CYCLE: 1\n")
        self.assertFalse(self.mod.STATE.revision_experiment["pending"])
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(self.start,self.initial)

    # Verify wrap twenty with second cycle marker.
    def test_wrap_twenty_with_second_cycle_marker(self):
        self.configure(serialized=True)
        self.mod.save_preferences(self.mod.PREF_PATH,slice_revision_counter=19,slice_revision_cycle=3)
        cap=self.mod.ExperimentalRevision()
        self.assertEqual(cap.execute()[0],"success")
        self.assertIn(r"; M1D_SLICE_REVISION: 20\n; M1D_SLICE_CYCLE: 3\n",self.start)
        self.panel.on_message({"action":"mode","value":"Single"});self.idle()
        self.assertIn(r"; M1D_SLICE_REVISION: 1\n; M1D_SLICE_CYCLE: 4\n",self.start)
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(self.start,self.initial)

    # Verify off by default and diagnostics read only.
    def test_off_by_default_and_diagnostics_read_only(self):
        self.configure()
        self.panel.on_message({"action":"mode","value":"Single"})
        self.assertEqual(self.mods,[])
        self.assertEqual(self.mod.BedDiagnostics().execute()[0],"success")
        self.assertEqual(self.mods,[])
        self.assertIn("known raw geometry",self.mod.LOGGER.file.read_text())

    # Verify system allowed working copy and restore.
    def test_system_allowed_working_copy_and_restore(self):
        self.configure(serialized=True); self.system=True
        saved_definition=self.start
        cap=self.mod.ExperimentalRevision()
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(self.start,saved_definition+r"; M1D_SLICE_REVISION: 1\n; M1D_SLICE_CYCLE: 1\n")
        self.panel.on_message({"action":"mode","value":"Single"});self.idle()
        self.assertEqual(self.start,saved_definition+r"; M1D_SLICE_REVISION: 2\n; M1D_SLICE_CYCLE: 1\n")
        self.panel.on_message({"action":"tool","value":4});self.idle()
        self.assertEqual(self.start,saved_definition+r"; M1D_SLICE_REVISION: 3\n; M1D_SLICE_CYCLE: 1\n")
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(self.start,saved_definition)
        self.assertEqual({k for k,v in self.mods},{"machine_start_gcode"})
        self.assertIn("'is_system': True",self.mod.LOGGER.file.read_text())

    # Verify imported neither user nor system allowed.
    def test_imported_neither_user_nor_system_allowed(self):
        self.configure(serialized=True); self.external=True
        cap=self.mod.ExperimentalRevision()
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(self.start,self.initial+r"; M1D_SLICE_REVISION: 1\n; M1D_SLICE_CYCLE: 1\n")
        self.panel.on_message({"action":"mode","value":"Single"});self.idle()
        self.assertEqual(self.start,self.initial+r"; M1D_SLICE_REVISION: 2\n; M1D_SLICE_CYCLE: 1\n")
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(self.start,self.initial)
        self.assertEqual({k for k,v in self.mods},{"machine_start_gcode"})
        log=self.mod.LOGGER.file.read_text()
        self.assertIn("'is_user': False",log)
        self.assertIn("'is_system': False",log)

    # Verify non M1D imported refused.
    def test_non_m1d_imported_refused(self):
        self.configure();self.external=True
        self.profile="Other printer"
        self.panel.on_lifecycle_event("PresetSelected",types.SimpleNamespace(msg="printer",name="Other printer"))
        self.assertEqual(self.mod.ExperimentalRevision().execute()[0],"recoverable")
        self.assertEqual(self.mods,[])

    # Verify missing origin metadata does not block active M1D.
    def test_missing_origin_metadata_does_not_block_active_m1d(self):
        self.configure(serialized=True)
        self.mock.host.preset_bundle=lambda:types.SimpleNamespace(current_printer_preset=lambda:types.SimpleNamespace(name=self.profile,config_value=lambda k:self.start),current_filament_preset_names=lambda:["PLA"]*7)
        cap=self.mod.ExperimentalRevision()
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(self.start,self.initial)

    # Verify system host rejection stays fail closed.
    def test_system_host_rejection_stays_fail_closed(self):
        self.configure(); self.system=True; self.no_apply=True
        self.assertEqual(self.mod.ExperimentalRevision().execute()[0],"recoverable")
        self.assertTrue(self.mod.STATE.revision_experiment["pending"])
        self.assertTrue(self.mod.STATE.revision_experiment["error"])
        self.assertEqual(self.start,self.initial)

    # Verify failed readback latches then restores.
    def test_failed_readback_latches_then_restores(self):
        self.configure(); self.no_apply=True
        cap=self.mod.ExperimentalRevision()
        self.assertEqual(cap.execute()[0],"recoverable")
        self.assertTrue(self.mod.STATE.revision_experiment["pending"])
        self.assertTrue(self.mod.STATE.revision_experiment["error"])
        self.no_apply=False
        self.assertEqual(cap.execute()[0],"success")
        self.assertEqual(self.start,self.initial)

    # Verify external start edit is not overwritten.
    def test_external_start_edit_is_not_overwritten(self):
        self.configure();cap=self.mod.ExperimentalRevision();cap.execute()
        old=self.start+"M117 user edit\n";self.start=old
        self.panel.on_message({"action":"mode","value":"Single"});self.idle()
        self.assertEqual(self.start,old)
        self.assertTrue(self.mod.STATE.revision_experiment["error"])

    # Verify switch printer does not write other preset.
    def test_switch_printer_does_not_write_other_preset(self):
        self.configure();cap=self.mod.ExperimentalRevision();cap.execute()
        self.profile="Other"
        self.panel.on_lifecycle_event("PresetSelected",types.SimpleNamespace(msg="printer",name="Other"))
        self.panel.on_message({"action":"poll"})
        self.assertEqual(len(self.mods),1)
        self.assertNotEqual(cap.execute()[0],"success")
        self.assertEqual(len(self.mods),1)

    # Verify old uuid refused.
    def test_old_uuid_refused(self):
        self.configure();self.start+="; M1D_SLICE_REVISION: existing-uuid\n"
        self.assertEqual(self.mod.ExperimentalRevision().execute()[0],"recoverable")
        self.assertEqual(self.mods,[])
