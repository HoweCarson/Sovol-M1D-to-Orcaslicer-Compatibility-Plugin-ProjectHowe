# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Default geometry + embedded-config export guard integration, mocked host."""
import time
import unittest
import types
from pathlib import Path
import test_geometry
from test_core import fixture

# ============================================================
# MANAGED GEOMETRY TESTS
# ============================================================

class ManagedGeometryTests(unittest.TestCase):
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
        m=self.mod
        # Fresh settings: automatic geometry default is true without a checkbox action.
        m.PREF_PATH.unlink()
        self.configure();self.panel.reminders=False
        self.idle()
        self.assertTrue(m.STATE.managed_geometry)
        self.assertTrue(m.STATE.auto_geometry["managed"])
        self.assertIsNone(m.STATE.auto_geometry["error"])

    # Provide the change helper for the regression fixtures.
    def change(self,action,value):
        self.panel.on_message({"action":action,"value":value})
        self.idle()
        if self.mod.STATE.auto_geometry:self.assertIsNone(self.mod.STATE.auto_geometry["error"])

    # Provide the source helper for the regression fixtures.
    def source(self):
        m=self.mod;a=m.STATE.auto_geometry
        return fixture(profile=self.profile).replace("START_PRINT\n","START_PRINT\n"+m.REVISION_PREFIX+a["token"]+"\n"+m.CYCLE_PREFIX+a["cycle"]+"\n",1).replace("; CONFIG_BLOCK_END","\n".join(f"; {k} = {v}" for k,v in self.effective.items())+"\n; CONFIG_BLOCK_END",1)

    # Provide the export helper for the regression fixtures.
    def export(self,text):
        m=self.mod
        self.mock.slicing.Step=types.SimpleNamespace(psGCodePostProcess="post")
        self.mock.PluginResult.FatalError="fatal"
        p=Path(self.temp.name)/"candidate.gcode";p.write_text(text)
        ctx=types.SimpleNamespace(step="post",gcode_path=str(p),orca_version="2.5.4",host="File",output_name="test.gcode")
        m.STATE.slice_revision=m.STATE.revision
        result=m.ReviewPipeline().execute(ctx)
        return result,p.read_text()

    # Verify default activation export and disable.
    def test_default_activation_export_and_disable(self):
        self.start();m=self.mod
        self.assertEqual(m.STATE.selection.mode,"Multi")
        good=self.source()
        r,output=self.export(good)
        self.assertEqual(r[0],"success",r)
        self.assertIn("M1D_PROCESSING_STATUS: SUCCESS",output)
        self.change("mode","Single")
        self.change("tool",4)
        good_single=self.source()
        r,output=self.export(good_single)
        self.assertEqual(r[0],"success",r)
        self.assertIn("M109 S220 T4",output)
        self.change("managed_geometry",False)
        self.assertIsNone(m.STATE.auto_geometry)
        self.assertEqual(self.own,self.base)
        self.assertEqual(m.STATE.selection.mode,"Multi")
        self.assertFalse(m.load_preferences(m.PREF_PATH)["managed_geometry"])

    # Verify stale revision and geometry warn.
    def test_stale_revision_and_geometry_warn(self):
        self.start();m=self.mod
        stale=self.source()
        self.change("mode","Single")
        good=self.source()
        # G-code fits the active Single mode: stale/mismatched snapshots are advisories.
        changed=good.replace(m.FULL_BED+"#",m.rect(0,300)+"#",1)
        for bad in (stale,changed,good.replace("; bed_exclude_area = 0x0","; bed_exclude_area = 0x1")):
            r,out=self.export(bad);self.assertEqual(r[0],"success",r);self.assertIn("M1D_PROCESSING_STATUS: SUCCESS",out)
        self.change("tool",3)
        r,out=self.export(good);self.assertEqual(r[0],"success");self.assertIn("M109 S220 T3",out)
        self.assertIn("revision advisory",m.LOGGER.file.read_text())
        self.assertIn("geometry unverified",m.LOGGER.file.read_text())

    # Verify copy mirror managed export.
    def test_copy_mirror_managed_export(self):
        self.start()
        for mode in ("Copy","Mirror"):
            self.change("mode",mode)
            text=self.source();r,out=self.export(text)
            self.assertEqual(r[0],"success",r)
            self.assertIn(mode.upper()+"_PRINT",out)
            self.assertIn("M1D_PROCESSING_STATUS: SUCCESS",out)

    # Verify managed profile switch pauses and resumes.
    def test_managed_profile_switch_pauses_and_resumes(self):
        self.start();m=self.mod
        self.change("mode","Single")
        count=len(self.mods)
        self.profile="Other";m.STATE.set_profile(self.profile)
        m.request_auto_revision();self.idle()
        self.assertEqual(len(self.mods),count)
        self.assertIsNone(m.STATE.auto_geometry)
        self.assertIn("Sovol M1D",m.STATE.managed_sessions)
        self.profile="Sovol M1D";m.STATE.set_profile(self.profile)
        m.request_auto_revision();self.idle()
        self.assertEqual(self.own["extruder_printable_area"],m.MULTI_TOOLS)
        self.assertEqual(m.STATE.selection.mode,"Multi")

    # Verify failed geometry warns for compatible file.
    def test_failed_geometry_warns_for_compatible_file(self):
        self.start();m=self.mod
        source=self.source()
        self.fail_key="bed_exclude_area"
        self.panel.on_message({"action":"mode","value":"Single"});self.idle()
        self.assertTrue(m.STATE.auto_geometry["error"])
        r,out=self.export(source);self.assertEqual(r[0],"success");self.assertIn("M1D_PROCESSING_STATUS: SUCCESS",out)
        self.assertIn("geometry unverified",m.LOGGER.file.read_text())
