# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Mock contract only. Does not establish OrcaSlicer runtime compatibility."""
import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from test_core import fixture

# ============================================================
# RESULT
# ============================================================

class Result:

    # Provide the success helper for the regression fixtures.
    @staticmethod
    def success(message=""): return ("success",message)

    # Provide the skipped helper for the regression fixtures.
    @staticmethod
    def skipped(message=""): return ("skipped",message)

    # Provide the failure helper for the regression fixtures.
    @staticmethod
    def failure(status,message): return (status,message)

# ============================================================
# ADAPTER TESTS
# ============================================================

class AdapterTests(unittest.TestCase):

    # Verify registration and export guard.
    def test_registration_and_export_guard(self):
        registered=[]
        mock=types.SimpleNamespace(base=object, plugin=lambda cls:cls, register_capability=registered.append,
            script=types.SimpleNamespace(ScriptPluginCapabilityBase=object),
            slicing=types.SimpleNamespace(SlicingPipelineCapabilityBase=object,
                                          Step=types.SimpleNamespace(psGCodePostProcess="post")),
            ExecutionResult=Result,PluginResult=types.SimpleNamespace(FatalError="fatal",RecoverableError="recoverable"))
        here=Path(__file__).resolve().parents[1]/"OrcaSlicer_M1D_Compatibility.py"
        name="test_m1d_with_mock"
        spec=importlib.util.spec_from_file_location(name,here);mod=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{"orca":mock,name:mod}):
            spec.loader.exec_module(mod)
            mod.M1DPlugin().register_capabilities()
            self.assertEqual(registered,[mod.ModePanel,mod.ReviewPipeline])
            self.assertTrue(mod.TESTER_BUILD)
            self.assertEqual(mod.VERSION,"0.2.0-beta.5")
            with tempfile.TemporaryDirectory() as d:
                p=Path(d)/"test.gcode"
                mod.LOGGER=mod.SessionLog(Path(d)/"logs")
                try:
                    source=fixture();p.write_text(source)
                    mod.STATE.managed_geometry=False;mod.STATE.set_profile("Sovol M1D",7);mod.STATE.slice_revision=mod.STATE.revision
                    ctx=types.SimpleNamespace(step="post",gcode_path=str(p),orca_version="2.5.4",host="OctoPrint",output_name="M1D_REVIEW.gcode")
                    result=mod.ReviewPipeline().execute(ctx)
                    self.assertEqual(result[0],"success",result)
                    self.assertIn("M1D_PROCESSING_STATUS: SUCCESS",p.read_text())
                    p.write_text(source)
                    ctx.host="File";ctx.output_name="ordinary.gcode"
                    mod.STATE.geometry_experiment={"profile":"Sovol M1D"}
                    self.assertIn("Offline bed geometry",mod.ReviewPipeline().execute(ctx)[1])
                    self.assertEqual(p.read_text(),source)
                    mod.STATE.geometry_experiment=None
                    mod.STATE.auto_geometry={"profile":"Sovol M1D"}
                    self.assertIn("Offline bed geometry",mod.ReviewPipeline().execute(ctx)[1])
                    self.assertEqual(p.read_text(),source)
                    mod.STATE.auto_geometry=None
                    result=mod.ReviewPipeline().execute(ctx)
                    self.assertEqual(result[0],"success",result)
                    self.assertIn("; M1D_PROCESSING_STATUS: SUCCESS",p.read_text())
                    self.assertIn("SUPERVISED TEST",p.read_text())
                    self.assertEqual(mod.ReviewPipeline().execute(ctx)[0],"fatal")
                    self.assertIn("STRUCTURAL_VALIDATION_PASSED",mod.LOGGER.file.read_text())
                    p.write_text(source);ctx.output_name="Custom print (Multi).gcode"
                    self.assertEqual(mod.ReviewPipeline().execute(ctx)[0],"success")
                    self.assertIn("SUPERVISED TEST",p.read_text())
                    for mode,tool in (("Single",5),("Copy",1),("Mirror",1)):
                        p.write_text(source);mod.STATE.set_mode(mode);mod.STATE.set_tool(tool)
                        mod.STATE.slice_revision=mod.STATE.revision
                        ctx.output_name="My model "+mode+".gcode"
                        r=mod.ReviewPipeline().execute(ctx)
                        self.assertEqual(r[0],"success",r)
                        if mode=="Single":self.assertIn("M109 S220 T5",p.read_text())
                        else:self.assertIn(mode.upper()+"_PRINT",p.read_text())
                    # Muting warnings is not a waiver of G-code validation.
                    mod.STATE.set_mode("Multi")
                    mod.STATE.slicing_notifications=False
                    mod.STATE.notices.clear()  # earlier deliberate geometry advisories already delivered
                    mod.STATE.slice_revision=mod.STATE.revision
                    p.write_text(fixture(";LAYER_CHANGE\nM104 S220 T0"))
                    self.assertEqual(mod.ReviewPipeline().execute(ctx)[0],"success")
                    self.assertIn("nonstandard active-tool temperature command",mod.LOGGER.file.read_text())
                    self.assertEqual(mod.STATE.notices,[])
                    bad=fixture("M104 S999 T0")
                    p.write_text(bad)
                    self.assertEqual(mod.ReviewPipeline().execute(ctx)[0],"fatal")
                    self.assertEqual(p.read_text(),bad)
                    p.write_text(source)
                    mod.STATE.invalidate()
                    self.assertEqual("success",mod.ReviewPipeline().execute(ctx)[0])
                    self.assertIn("Slice freshness not observed",mod.LOGGER.file.read_text())
                    p.write_text(fixture(profile="Other"))
                    self.assertEqual(mod.ReviewPipeline().execute(ctx)[0],"skipped")
                finally: mod.LOGGER.close()


# ============================================================
# NETWORK ADAPTER TESTS
# ============================================================

class NetworkAdapterTests(unittest.TestCase):

    # Prepare isolated fixtures for each regression test.
    def setUp(self):
        mock=types.SimpleNamespace(base=object, plugin=lambda cls:cls, register_capability=lambda cls:None,
            script=types.SimpleNamespace(ScriptPluginCapabilityBase=object),
            slicing=types.SimpleNamespace(SlicingPipelineCapabilityBase=object,
                Step=types.SimpleNamespace(psGCodePostProcess="post")),
            ExecutionResult=Result,PluginResult=types.SimpleNamespace(FatalError="fatal",RecoverableError="recoverable"))
        here=Path(__file__).resolve().parents[1]/"OrcaSlicer_M1D_Compatibility.py"
        name="test_m1d_network_mock"
        spec=importlib.util.spec_from_file_location(name,here);self.mod=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{"orca":mock,name:self.mod}):spec.loader.exec_module(self.mod)
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.mod.LOGGER=self.mod.SessionLog(Path(self.temp.name)/"logs")
        self.addCleanup(self.mod.LOGGER.close)
        self.mod.STATE.managed_geometry=False
        self.mod.STATE.set_profile("Sovol M1D",7)
        self.path=Path(self.temp.name)/"orca-working.tmp"
        self.ctx=types.SimpleNamespace(step="post",gcode_path=str(self.path),orca_version="2.5.4",
            host="File",output_name="network folder/Custom model.gcode")
        self.pipeline=self.mod.ReviewPipeline()

    # Provide the export helper for the regression fixtures.
    def export(self,source,host):
        self.path.write_text(source)
        self.ctx.host=host
        self.mod.STATE.slice_revision=self.mod.STATE.revision
        result=self.pipeline.execute(self.ctx)
        return result,self.path.read_bytes()

    # Verify all modes all hosts byte identical.
    def test_all_modes_all_hosts_byte_identical(self):
        for mode,tool in (("Multi",0),("Single",5),("Copy",1),("Mirror",1)):
            self.mod.STATE.set_mode(mode);self.mod.STATE.set_tool(tool)
            outputs=[]
            for host in ("File","OctoPrint","Moonraker","Future transport"):
                with self.subTest(mode=mode,host=host):
                    result,out=self.export(fixture(),host)
                    self.assertEqual(result[0],"success",result)
                    self.assertIn(b"M1D_PROCESSING_STATUS: SUCCESS",out)
                    self.assertIn(hashlib.sha256(out).hexdigest(),self.mod.LOGGER.file.read_text())
                    outputs.append(out)
            self.assertTrue(all(out==outputs[0] for out in outputs))
        self.assertEqual(self.ctx.output_name,"network folder/Custom model.gcode")
        self.assertEqual(list(Path(self.temp.name).glob("*.gcode")),[])
        log=self.mod.LOGGER.file.read_text()
        for label in ("File","OctoPrint","Moonraker","Other native host"):
            self.assertIn("host="+label,log)
        self.assertIn("delivery status not observable",log)

    # Verify 255 all modes network and local.
    def test_255_all_modes_network_and_local(self):
        for mode,tool in (("Multi",0),("Single",5),("Copy",1),("Mirror",1)):
            self.mod.STATE.set_mode(mode);self.mod.STATE.set_tool(tool)
            self.ctx.orca_version="2.5.4"
            result,old=self.export(fixture(),"File")
            self.assertEqual(result[0],"success",result)
            self.ctx.orca_version="2.5.5"
            for host in ("File","OctoPrint","Moonraker"):
                result,out=self.export(fixture(),host)
                self.assertEqual(result[0],"success",result)
                self.assertEqual(out,old)

    # Verify missing host fails and non M1D skips.
    def test_missing_host_fails_and_non_m1d_skips(self):
        for host in ("","  ",None,0):
            with self.subTest(host=host):
                result,out=self.export(fixture(),host)
                self.assertEqual(result[0],"fatal",result)
                self.assertIn("destination context is missing",result[1])
                self.assertEqual(out,fixture().encode())
        result,out=self.export(fixture(profile="Other"),None)
        self.assertEqual(result[0],"skipped")
        self.assertEqual(out,fixture(profile="Other").encode())

    # Verify failure duplicate fresh retry.
    def test_failure_duplicate_fresh_retry(self):
        bad=fixture("M104 S999 T0")
        for host in ("OctoPrint","Moonraker"):
            result,out=self.export(bad,host)
            self.assertEqual(result[0],"fatal",result);self.assertEqual(out,bad.encode())
            self.assertIsNone(self.mod.STATE.export_token)
            self.assertIsNone(self.mod.STATE.progress)
            result,out=self.export(fixture(),host)
            self.assertEqual(result[0],"success",result)
            self.assertEqual(self.pipeline.execute(self.ctx)[0],"fatal")
            self.assertEqual(self.path.read_bytes(),out)
            result,again=self.export(fixture(),host)
            self.assertEqual(result[0],"success",result);self.assertEqual(again,out)
        # Normal slice lifecycle step must not process or overwrite a file.
        self.ctx.step="slice"
        self.assertEqual(self.pipeline.execute(self.ctx)[0],"success")
        self.assertEqual(self.path.read_bytes(),again)

    # Verify unknown host label not logged verbatim.
    def test_unknown_host_label_not_logged_verbatim(self):
        result,_=self.export(fixture(),"http://user:secret@192.0.2.10")
        self.assertEqual(result[0],"success",result)
        log=self.mod.LOGGER.file.read_text()
        self.assertIn("Other native host",log)
        self.assertNotIn("user:secret",log)
        self.assertNotIn("192.0.2.10",log)

    # Verify version guard stays in place.
    def test_version_guard_stays_in_place(self):
        self.ctx.orca_version="2.5.3"
        result,out=self.export(fixture(),"Moonraker")
        self.assertEqual(result[0],"fatal",result)
        self.assertIn("2.5.4",result[1])
        self.assertEqual(out,fixture().encode())

    # Verify pipeline panel status advisory only.
    def test_pipeline_panel_status_advisory_only(self):
        # Actual invocation is stronger evidence than potentially stale UI readback.
        self.mod.STATE.pipeline_status="missing"
        result,_=self.export(fixture(),"Moonraker")
        self.assertEqual(result[0],"success",result)
        self.assertIn("panel pipeline status=missing",self.mod.LOGGER.file.read_text())
