# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Display-only statistics: exact Orca summary, no motion/extrusion rewriting."""
import unittest
import test_geometry
import test_managed_geometry
from test_core import fixture
from OrcaSlicer_M1D_Compatibility import Selection, export_statistics

TAIL="""
; filament used [mm] = 1000.00,0.00,0.00,0.00,0.00,0.00,0.00
; total filament used [g] = 5.19
; total filament cost = 0.10
; estimated printing time (normal mode) = 15m 1s
"""

# ============================================================
# STATISTICS TESTS
# ============================================================

class StatisticsTests(unittest.TestCase):

    # Verify mode adjustments.
    def test_mode_adjustments(self):
        for mode,mult in (("Copy",2),("Mirror",2),("Single",1),("Multi",1)):
            with self.subTest(mode=mode):
                data=export_statistics(fixture()+TAIL,Selection.default(mode),"cube.gcode")
                self.assertEqual(data["weight_g"],5.19*mult)
                self.assertEqual(data["length_mm"],1000*mult)
                self.assertEqual(data["cost"],.1*mult)
                self.assertEqual(data["time_seconds"],901)
                self.assertEqual(data["filename"],"cube.gcode")

    # Verify absent or invalid values.
    def test_absent_or_invalid_values(self):
        data=export_statistics(fixture(),Selection(),"cube.gcode")
        self.assertTrue(all(data[k] is None for k in ("weight_g","length_mm","cost","time_seconds")))
        data=export_statistics(fixture()+TAIL.replace("5.19","NaN").replace("0.10","-2"),Selection(),"cube.gcode")
        self.assertIsNone(data["weight_g"]);self.assertIsNone(data["cost"])
        self.assertEqual(data["time_seconds"],901)

    # Verify multi uses Orca total not sum of rounded weights.
    def test_multi_uses_orca_total_not_sum_of_rounded_weights(self):
        data=export_statistics(fixture()+TAIL+"; filament used [g] = 2.60,2.60\n",Selection(),"cube.gcode")
        self.assertEqual(data["weight_g"],5.19)

# ============================================================
# STATISTICS PANEL TESTS
# ============================================================

class StatisticsPanelTests(unittest.TestCase):
    setUp=test_geometry.GeometryTests.setUp
    tearDown=test_geometry.GeometryTests.tearDown
    configure=test_geometry.GeometryTests.configure
    idle=test_managed_geometry.ManagedGeometryTests.idle
    start=test_managed_geometry.ManagedGeometryTests.start
    change=test_managed_geometry.ManagedGeometryTests.change
    source=test_managed_geometry.ManagedGeometryTests.source
    export=test_managed_geometry.ManagedGeometryTests.export

    # Verify toggle does not invalidate and persists.
    def test_toggle_does_not_invalidate_and_persists(self):
        self.start();m=self.mod
        before=m.STATE.revision
        self.panel.on_message({"action":"show_statistics","value":True})
        self.assertEqual(m.STATE.revision,before)
        self.assertTrue(self.panel.snapshot()["show_statistics"])
        self.assertTrue(m.load_preferences(m.PREF_PATH)["show_statistics"])
        self.panel.load_preferences();self.assertTrue(m.STATE.show_statistics)
        self.panel.on_message({"action":"show_statistics","value":False})
        self.assertFalse(self.panel.snapshot()["show_statistics"])
        self.assertEqual(m.STATE.revision,before)

    # Verify export summary and invalidation.
    def test_export_summary_and_invalidation(self):
        self.start();m=self.mod
        self.change("mode","Copy")
        self.panel.on_message({"action":"show_statistics","value":True})
        src=self.source()+TAIL
        r,out=self.export(src);self.assertEqual(r[0],"success",r)
        data=self.panel.snapshot()["last_statistics"]
        self.assertEqual(data["weight_g"],10.38);self.assertEqual(data["time_seconds"],901)
        self.assertEqual(data["filename"],"test.gcode")
        self.change("mode","Multi")
        self.assertIsNone(self.panel.snapshot()["last_statistics"])

    # Verify stats failure never fails export.
    def test_stats_failure_never_fails_export(self):
        self.start();m=self.mod

        # Provide the unavailable helper for the regression fixtures.
        def unavailable(*a,**k):raise ValueError("optional statistics unavailable")
        m.export_statistics=unavailable
        r,out=self.export(self.source())
        self.assertEqual(r[0],"success",r)
        self.assertIn("M1D_PROCESSING_STATUS: SUCCESS",out)
        self.assertIsNone(self.panel.snapshot()["last_statistics"])
