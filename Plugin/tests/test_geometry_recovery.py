# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Recovery from older sessions and explicit reset (mocked host only)."""
import unittest
import time
import test_geometry
import test_managed_geometry

# ============================================================
# RECOVERY TESTS
# ============================================================

class RecoveryTests(unittest.TestCase):
    setUp=test_geometry.GeometryTests.setUp
    tearDown=test_geometry.GeometryTests.tearDown
    configure=test_geometry.GeometryTests.configure
    idle=test_managed_geometry.ManagedGeometryTests.idle
    change=test_managed_geometry.ManagedGeometryTests.change
    source=test_managed_geometry.ManagedGeometryTests.source
    export=test_managed_geometry.ManagedGeometryTests.export

    # Provide the seed helper for the regression fixtures.
    def seed(self, **values):
        self.configure();self.panel.reminders=False
        self.own.update(values)
        self.effective.update({k:v for k,v in values.items() if k in self.effective})
        self.native_ranges=self.own["extruder_printable_area"]
        self.mod.STATE.set_mode("Mirror")

    # Provide the enable helper for the regression fixtures.
    def enable(self):
        self.panel.on_message({"action":"managed_geometry","value":True})
        self.idle()

    # Provide the verified multi helper for the regression fixtures.
    def verified_multi(self):
        m=self.mod
        self.assertIsNotNone(m.STATE.auto_geometry)
        self.assertIsNone(m.STATE.auto_geometry["error"])
        self.assertEqual(m.STATE.selection,m.Selection())
        self.assertEqual(self.own["extruder_printable_area"],m.MULTI_TOOLS)
        self.assertEqual(self.native_ranges,m.MULTI_TOOLS)
        self.assertEqual(self.own["bed_exclude_area"],"0x0")
        self.assertEqual(self.own["printable_area"],m.FULL_BED)
        self.assertEqual(self.own["machine_start_gcode"].count(m.REVISION_PREFIX),1)
        self.assertEqual(self.own["machine_start_gcode"].count(m.CYCLE_PREFIX),1)

    # Verify recover single with stale marker and preserve start.
    def test_recover_single_with_stale_marker_and_preserve_start(self):
        m=self.mod
        base=r"G28\nSTART_PRINT\n; custom start comment\n"
        self.seed(extruder_printable_area=m.SINGLE_TOOLS,machine_start_gcode=m.revision_start(base,"1","1"))
        self.enable();self.verified_multi()
        self.assertGreater(int(m.STATE.auto_geometry["cycle"]),1)
        self.assertIn("Geometry recovery recognized automatic",m.LOGGER.file.read_text())
        good=self.source()
        # Stale markers are advisory; compatible file is processed under current mode.
        stale=good.replace(m.REVISION_PREFIX+m.STATE.auto_geometry["token"],m.REVISION_PREFIX+"1").replace(m.CYCLE_PREFIX+m.STATE.auto_geometry["cycle"],m.CYCLE_PREFIX+"1")
        r,out=self.export(stale);self.assertEqual(r[0],"success");self.assertIn("M1D_PROCESSING_STATUS: SUCCESS",out)
        self.assertIn("revision advisory",m.LOGGER.file.read_text())
        r,out=self.export(good);self.assertEqual(r[0],"success",r)
        self.change("mode","Single")
        self.change("managed_geometry",False)
        self.assertEqual(self.own["machine_start_gcode"],base)
        self.assertEqual(self.own["extruder_printable_area"],m.MULTI_TOOLS)

    # Verify known geometry classifications.
    def test_known_geometry_classifications(self):
        m=self.mod
        own=dict(printable_area=m.FULL_BED,extruder_printable_area=m.MULTI_TOOLS,
                 bed_exclude_area="0x0",machine_start_gcode=r"G28\nSTART_PRINT\n")
        for nozzle,excl in [(m.MULTI_TOOLS,m.rect(x,360)+end) for x in (178,138,140) for end in ("",f",{x}x0")]+[(m.SINGLE_TOOLS,"0x0"),("","0x0")]:
            with self.subTest(nozzle=nozzle[:20],excl=excl):
                src=dict(own,extruder_printable_area=nozzle,bed_exclude_area=excl)
                baseline,_=m.recover_geometry_baseline((src,{k:src[k] for k in m.BED_KEYS[:3]}))
                self.assertEqual(baseline[0],own)

    # Verify legacy mirror closed polygon.
    def test_legacy_mirror_closed_polygon(self):
        m=self.mod
        self.seed(bed_exclude_area=m.rect(140,360)+",140x0")
        self.enable();self.verified_multi()

    # Verify previous multi markers only.
    def test_previous_multi_markers_only(self):
        m=self.mod
        self.seed(machine_start_gcode=m.revision_start(self.base_start(),"20","3"))
        self.enable();self.verified_multi()

    # Provide the base start helper for the regression fixtures.
    def base_start(self):return r"G28\nSTART_PRINT\n"

    # Verify unknown manual reset confirm cancel.
    def test_unknown_manual_reset_confirm_cancel(self):
        m=self.mod
        self.seed(printable_area=m.rect(0,350),bed_exclude_area="10x10,11x10,11x11,10x11")
        self.enable()
        self.assertEqual(self.mods,[])
        self.assertTrue(self.panel.snapshot()["can_restore_geometry"])
        self.mock.host.ui.show_dialog=lambda **kw:{"ok":False}
        self.panel.on_message({"action":"restore_geometry"})
        self.assertEqual(self.mods,[])
        self.mock.host.ui.show_dialog=lambda **kw:{"ok":True}
        self.panel.on_message({"action":"restore_geometry"})
        self.idle();self.verified_multi()
        self.assertFalse(self.panel.snapshot()["can_restore_geometry"])
        self.assertIn("Geometry recovery confirmed manual",m.LOGGER.file.read_text())
        self.change("managed_geometry",False)
        self.assertEqual(self.own["printable_area"],m.FULL_BED)
        self.assertEqual(self.own["bed_exclude_area"],"0x0")
        self.assertEqual(self.own["machine_start_gcode"],self.base_start())

    # Verify confirmed snapshot changed no write.
    def test_confirmed_snapshot_changed_no_write(self):
        m=self.mod
        self.seed(bed_exclude_area="10x10,11x10,11x11,10x11")
        self.enable()

        # Provide the change helper for the regression fixtures.
        def change(**kw):
            self.own["bed_exclude_area"]=self.effective["bed_exclude_area"]="20x20,21x20,21x21,20x21"
            return {"ok":True}
        self.mock.host.ui.show_dialog=change
        self.panel.on_message({"action":"restore_geometry"})
        self.idle();self.assertEqual(self.mods,[])
        self.assertIsNone(m.STATE.auto_geometry)

    # Verify unknown effective mismatch not resettable.
    def test_unknown_effective_mismatch_not_resettable(self):
        m=self.mod
        self.seed(bed_exclude_area="10x10,11x10,11x11,10x11")
        self.effective["bed_exclude_area"]="0x0"
        self.enable()
        self.assertFalse(self.panel.snapshot()["can_restore_geometry"])
        self.assertEqual(self.mods,[])

    # Verify recheck after resolved mismatch.
    def test_recheck_after_resolved_mismatch(self):
        m=self.mod
        self.seed()
        self.effective["bed_exclude_area"]="20x20,21x20,21x21,20x21"
        self.enable()
        self.assertTrue(self.panel.snapshot()["geometry_recheck"])
        self.assertEqual(self.mods,[])
        self.panel.on_message({"action":"recheck_geometry"});self.idle()
        self.assertEqual(self.mods,[])
        self.effective["bed_exclude_area"]=self.own["bed_exclude_area"]
        self.panel.on_message({"action":"recheck_geometry"});self.idle()
        self.assertIsNone(m.STATE.auto_geometry["error"])
        self.assertFalse(self.panel.snapshot()["geometry_recheck"])

    # Verify failed recovery latches.
    def test_failed_recovery_latches(self):
        m=self.mod
        self.seed(extruder_printable_area=m.SINGLE_TOOLS)
        self.fail_key="bed_exclude_area"
        self.enable()
        self.assertTrue(m.STATE.auto_geometry["error"])
        self.assertTrue(self.panel.snapshot()["can_restore_geometry"])
        count=len(self.mods)
        self.fail_key=None
        m.request_auto_geometry();self.idle()
        self.assertEqual(count,len(self.mods))
        self.mock.host.ui.show_dialog=lambda **kw:{"ok":True}
        self.panel.on_message({"action":"restore_geometry"});self.idle()
        self.verified_multi()

    # Verify marker strip raw encoded and legacy.
    def test_marker_strip_raw_encoded_and_legacy(self):
        m=self.mod
        for base in ("G28\nSTART_PRINT\n", "G28\r\nSTART_PRINT\r\n",r"G28\nSTART_PRINT\n",r"G28\r\nSTART_PRINT\r\n",r'M118 literal\\n\nSTART_PRINT\n'):
            with self.subTest(base=base):
                src=m.revision_start(base,"12","4")
                self.assertEqual(m.strip_revision_markers(src),(base,[m.REVISION_PREFIX+"12",m.CYCLE_PREFIX+"4"]))
        old=r"G28\nSTART_PRINT\n; M1D_SLICE_REVISION: 0123456789abcdef0123456789abcdef\n"
        self.assertEqual(m.strip_revision_markers(old)[0],self.base_start())
        with self.assertRaises(m.ReviewError):m.strip_revision_markers(r"G28\nM118 ; M1D_SLICE_REVISION: 1\n")
        with self.assertRaises(m.ReviewError):m.strip_revision_markers(r"G28\n; M1D_SLICE_REVISION: unknown\n")

    # Verify tester registration only normal controls.
    def test_tester_registration_only_normal_controls(self):
        m=self.mod
        registered=[]
        self.mock.register_capability=registered.append
        m.TESTER_BUILD=True
        m.M1DPlugin().register_capabilities()
        self.assertEqual(registered,[m.ModePanel,m.ReviewPipeline])

if __name__=="__main__":unittest.main()
