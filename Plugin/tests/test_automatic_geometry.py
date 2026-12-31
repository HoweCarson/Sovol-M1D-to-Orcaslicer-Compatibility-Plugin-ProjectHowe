# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Mock integration of automatic geometry, revision and UI changes."""
import time
import unittest
import test_geometry

# ============================================================
# AUTOMATIC GEOMETRY TESTS
# ============================================================

class AutomaticGeometryTests(unittest.TestCase):
    setUp=test_geometry.GeometryTests.setUp
    tearDown=test_geometry.GeometryTests.tearDown
    configure=test_geometry.GeometryTests.configure

    # Provide the idle helper for the regression fixtures.
    def idle(self):
        m=self.mod
        deadline=time.monotonic()+3
        while m.STATE.geometry_busy and time.monotonic()<deadline:time.sleep(.01)
        self.assertFalse(m.STATE.geometry_busy)

    # Provide the start helper for the regression fixtures.
    def start(self):
        self.configure(); self.panel.reminders=False
        self.auto=self.mod.AutomaticGeometry()
        result=self.auto.execute()
        self.assertEqual(result[0],"success",result)

    # Provide the change helper for the regression fixtures.
    def change(self,action,value):
        self.panel.on_message({"action":action,"value":value})
        self.idle()
        self.assertIsNone(self.mod.STATE.auto_geometry["error"])
        self.assertEqual(self.mod.STATE.auto_geometry["signature"],self.mod.revision_signature(self.mod.STATE))

    # Verify direct transitions and stop.
    def test_direct_transitions_and_stop(self):
        self.start();m=self.mod
        self.assertEqual(self.own["bed_exclude_area"],"0x0")
        self.assertIn("M1D_SLICE_REVISION: 1",self.own["machine_start_gcode"])
        full="#".join([m.FULL_BED]*7)
        self.change("mode","Single")
        self.assertEqual(self.native_ranges,full)
        self.assertEqual(self.own["bed_exclude_area"],"0x0")
        start=len(self.mods)
        self.change("tool",4)
        self.assertEqual([key for key,value in self.mods[start:]],["machine_start_gcode"])
        start=len(self.mods)
        self.change("thermal",{"lead":15,"keep_hot":40,"standby":135})
        self.assertEqual([key for key,value in self.mods[start:]],["machine_start_gcode"])
        self.change("mode","Copy")
        self.assertEqual(self.native_ranges,m.MULTI_TOOLS)
        self.assertEqual(self.own["bed_exclude_area"],m.rect(178,360))
        self.change("mode","Mirror")
        self.assertEqual(self.own["bed_exclude_area"],m.rect(138,360))
        self.change("mode","Single")
        self.assertEqual(self.native_ranges,full)
        self.assertEqual(self.own["bed_exclude_area"],"0x0")
        self.change("mode","Multi")
        self.assertEqual(self.native_ranges,m.MULTI_TOOLS)
        self.assertEqual(self.own["bed_exclude_area"],"0x0")
        self.assertEqual(self.auto.execute()[0],"success")
        self.assertEqual(self.own,self.base)
        self.assertIsNone(m.STATE.auto_geometry)

    # Verify stop from single refreshes stock ranges.
    def test_stop_from_single_refreshes_stock_ranges(self):
        self.start();m=self.mod
        self.change("mode","Single")
        self.assertEqual(self.auto.execute()[0],"success")
        self.assertEqual(self.native_ranges,m.MULTI_TOOLS)
        self.assertEqual(self.own,self.base)
        self.assertEqual(m.STATE.selection.mode,"Multi")

    # Verify mutual exclusion and profile switch.
    def test_mutual_exclusion_and_profile_switch(self):
        self.start();m=self.mod
        self.assertEqual(m.ExperimentalRevision().execute()[0],"recoverable")
        self.assertEqual(m.ExperimentalGeometry().execute()[0],"recoverable")
        self.change("mode","Single")
        count=len(self.mods)
        self.profile="Other printer";m.STATE.set_profile(self.profile)
        m.request_auto_geometry();self.idle()
        self.assertEqual(len(self.mods),count)
        self.assertEqual(self.auto.execute()[0],"recoverable")
        self.assertIsNone(m.STATE.auto_geometry["error"])
        self.profile="Sovol M1D";m.STATE.set_profile(self.profile,7)
        m.request_auto_geometry();self.idle()
        self.assertEqual(self.own["extruder_printable_area"],m.MULTI_TOOLS)
        self.assertEqual(self.auto.execute()[0],"success")

    # Verify failure latches no more edits.
    def test_failure_latches_no_more_edits(self):
        self.start();m=self.mod
        self.fail_key="bed_exclude_area"
        self.panel.on_message({"action":"mode","value":"Single"});self.idle()
        self.assertTrue(m.STATE.auto_geometry["error"])
        count=len(self.mods)
        self.fail_key=None
        self.panel.on_message({"action":"mode","value":"Multi"});self.idle()
        self.assertEqual(len(self.mods),count)
        self.assertEqual(self.auto.execute()[0],"recoverable")
        self.assertIsNotNone(m.STATE.auto_geometry)

    # Verify disable restores and stops.
    def test_disable_restores_and_stops(self):
        self.start();m=self.mod
        self.change("mode","Single")
        self.panel.on_message({"action":"enabled","value":False});self.idle()
        self.assertEqual(self.own,self.base)
        self.assertIsNone(m.STATE.auto_geometry)
        self.assertFalse(m.STATE.enabled)

    # Verify other experiment already active refuses.
    def test_other_experiment_already_active_refuses(self):
        self.configure();m=self.mod
        self.assertEqual(m.ExperimentalRevision().execute()[0],"success")
        self.assertEqual(m.AutomaticGeometry().execute()[0],"recoverable")
        self.assertIsNone(m.STATE.auto_geometry)

    # Verify counter rollover.
    def test_counter_rollover(self):
        self.configure();m=self.mod
        self.panel.reminders=False
        m.save_preferences(m.PREF_PATH,slice_revision_counter=19,slice_revision_cycle=2)
        self.auto=m.AutomaticGeometry()
        self.assertEqual(self.auto.execute()[0],"success")
        self.assertIn("M1D_SLICE_REVISION: 20",self.own["machine_start_gcode"])
        self.change("mode","Single")
        self.assertIn("M1D_SLICE_REVISION: 1",self.own["machine_start_gcode"])
        self.assertIn("M1D_SLICE_CYCLE: 3",self.own["machine_start_gcode"])
        self.assertEqual(self.auto.execute()[0],"success")
        self.assertEqual(self.own,self.base)
