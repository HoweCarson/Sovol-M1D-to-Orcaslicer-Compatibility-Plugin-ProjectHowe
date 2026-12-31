# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Multiple independent export callbacks. Native Orca batch scheduling unverified."""
import threading
import types
import unittest
from pathlib import Path
import test_geometry
import test_managed_geometry
from test_core import fixture,tc

# ============================================================
# MULTI PLATE TESTS
# ============================================================

class MultiPlateTests(unittest.TestCase):
    setUp=test_geometry.GeometryTests.setUp
    tearDown=test_geometry.GeometryTests.tearDown
    configure=test_geometry.GeometryTests.configure
    idle=test_managed_geometry.ManagedGeometryTests.idle
    start=test_managed_geometry.ManagedGeometryTests.start
    change=test_managed_geometry.ManagedGeometryTests.change
    source=test_managed_geometry.ManagedGeometryTests.source

    # Provide the export helper for the regression fixtures.
    def export(self,text,name="plate.gcode"):
        m=self.mod
        self.mock.slicing.Step=types.SimpleNamespace(psGCodePostProcess="post")
        self.mock.PluginResult.FatalError="fatal"
        p=Path(self.temp.name)/name;p.write_text(text)
        ctx=types.SimpleNamespace(step="post",gcode_path=str(p),orca_version="2.5.4",host="File",output_name=name)
        result=m.ReviewPipeline().execute(ctx)
        return result,p.read_text()

    # Verify batch without global slice events all modes.
    def test_batch_without_global_slice_events_all_modes(self):
        self.start();m=self.mod
        for mode in ("Multi","Single","Copy","Mirror"):
            self.change("mode",mode)
            self.assertEqual(m.STATE.slice_revision,-1)
            src=self.source()
            for n,x in [(1,20),(2,25)]:
                # Independent file bodies; no SliceStarted between callbacks.
                text=src.replace("G1 X20 Y10 E1",f"G1 X{x} Y10 E1")
                r,out=self.export(text,f"{mode}_{n}.gcode")
                self.assertEqual(r[0],"success",r)
                self.assertIn(f"; PRINT_MODE: {mode.upper()}",out)
                self.assertIn(f"G1 X{x} Y10 E1",out)
            self.assertIsNone(m.STATE.export_token)
        self.assertNotIn("Slice freshness not observed",m.LOGGER.file.read_text())

    # Verify edit unrelated plate during export.
    def test_edit_unrelated_plate_during_export(self):
        self.start();m=self.mod
        original=m.prepare_gcode

        # Provide the prepare helper for the regression fixtures.
        def prepare(*args,**kwargs):
            self.panel.on_lifecycle_event("ObjectChanged",types.SimpleNamespace())
            return original(*args,**kwargs)
        m.prepare_gcode=prepare
        r,out=self.export(self.source())
        self.assertEqual(r[0],"success",r)
        self.assertIn("M1D_PROCESSING_STATUS: SUCCESS",out)
        self.assertIsNone(m.STATE.export_token)

    # Verify control change in flight aborts without write.
    def test_control_change_in_flight_aborts_without_write(self):
        self.start();m=self.mod
        original=m.prepare_gcode

        # Provide the prepare helper for the regression fixtures.
        def prepare(*args,**kwargs):
            with m.STATE_LOCK:m.STATE.set_mode("Single")
            return original(*args,**kwargs)
        m.prepare_gcode=prepare
        src=self.source();r,out=self.export(src)
        self.assertEqual(r[0],"fatal",r);self.assertEqual(out,src)
        self.assertIn("controls changed",r[1])
        self.assertIsNone(m.STATE.export_token)

    # Verify stale or missing marker not a gate.
    def test_stale_or_missing_marker_not_a_gate(self):
        self.start();m=self.mod
        old=self.source()
        self.change("mode","Copy")
        for src in (old,fixture(profile=self.profile)):
            r,out=self.export(src)
            self.assertEqual(r[0],"success",r)
            self.assertIn("COPY_PRINT",out)
        self.assertIn("geometry unverified",m.LOGGER.file.read_text())
        self.assertIn("revision advisory",m.LOGGER.file.read_text())

    # Verify one failed plate does not poison next.
    def test_one_failed_plate_does_not_poison_next(self):
        self.start();m=self.mod
        self.change("mode","Mirror")
        src=self.source()
        for text in (src.replace("G1 X20 Y10 E1","G1 X160 Y10 E1"),fixture(tc(0,1),profile=self.profile)):
            r,out=self.export(text,"invalid.gcode")
            self.assertEqual(r[0],"fatal",r);self.assertEqual(out,text)
        r,out=self.export(src,"valid.gcode")
        self.assertEqual(r[0],"success",r);self.assertIn("MIRROR_PRINT",out)

    # Verify stale single extrusion outside multi nozzle range.
    def test_stale_single_extrusion_outside_multi_nozzle_range(self):
        self.start();m=self.mod
        self.change("mode","Single")
        src=self.source().replace("G1 X20 Y10 E1","G1 X320 Y10 E1")
        self.change("mode","Multi")
        r,out=self.export(src)
        self.assertEqual(r[0],"fatal",r);self.assertEqual(out,src)
        self.assertIn("outside stock nozzle range",r[1])

    # Verify parallel callbacks are serialized.
    def test_parallel_callbacks_are_serialized(self):
        self.start();m=self.mod
        src=self.source();out={}

        # Execute a requested operation and report its result through the interface.
        def run(n):
            out[n]=self.export(src.replace("G1 X20 Y10 E1",f"G1 X{20+n} Y10 E1"),f"plate{n}.gcode")
        threads=[threading.Thread(target=run,args=(n,)) for n in (1,2)]
        for t in threads:t.start()
        for t in threads:t.join(3)
        self.assertFalse(any(t.is_alive() for t in threads))
        for n in (1,2):
            r,text=out[n];self.assertEqual(r[0],"success",r)
            self.assertIn(f"G1 X{20+n} Y10 E1",text)
        self.assertIsNone(m.STATE.export_token)

if __name__=="__main__":unittest.main()
