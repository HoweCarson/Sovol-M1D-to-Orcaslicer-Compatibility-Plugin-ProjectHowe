# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

import copy
import tempfile
import unittest
from pathlib import Path
import OrcaSlicer_M1D_Compatibility as m
from test_core import fixture,tc

# ============================================================
# THERMAL AND PROGRESS
# ============================================================

class ThermalAndProgress(unittest.TestCase):

    # Verify defaults and persistence.
    def test_defaults_and_persistence(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"preferences.json"
            self.assertEqual(m.load_thermal(p),m.ThermalSettings(20,60,130))
            m.save_reminders(p,False)
            m.save_preferences(p,thermal={"lead":12,"keep_hot":35,"standby":145})
            self.assertFalse(m.load_reminders(p))
            m.save_reminders(p,True)
            self.assertEqual(m.load_thermal(p),m.ThermalSettings(12,35,145))

    # Verify invalid thermal.
    def test_invalid_thermal(self):
        for x in (m.ThermalSettings,):
            for args in ((-1,60,130),(20,float("nan"),130),(20,60,0)):
                with self.assertRaises(m.ReviewError): x(*args)
        self.assertTrue(m.ThermalSettings(30,10,130).warnings())

    # Verify separate keephot threshold.
    def test_separate_keephot_threshold(self):
        src=fixture(tc(0,1)+"\nG4 S35\n"+tc(1,0))
        a=m.ThermalSettings(10,60,145); b=m.ThermalSettings(10,20,145)
        for t,n in ((a,0),(b,1)):
            report,analysis=m.prepare_gcode(src,thermal=t)
            out,v=m.render_candidate(src,report,source_analysis=analysis)
            self.assertEqual(v["standby_return_waits"],n)
            self.assertEqual("M104 S145 T0\n" in out,bool(n))

    # Verify thermal snapshot.
    def test_thermal_snapshot(self):
        src=fixture(tc(0,1));r,a=m.prepare_gcode(src)
        r["thermal"]["keep_hot"]=100
        with self.assertRaisesRegex(m.ReviewError,"Thermal settings changed"):
            m.render_candidate(src,r,source_analysis=a)

    # Verify missing wait and inactive layer command.
    def test_missing_wait_and_inactive_layer_command(self):
        src=fixture(";LAYER_CHANGE\nM104 S220 T0 ; set nozzle temperature\nM104 S215 T4 ; set nozzle temperature\nG4 S90\n"+tc(0,4)).replace("M109 S220 T0\n","")
        r,a=m.prepare_gcode(src);out,v=m.render_candidate(src,r,source_analysis=a)
        self.assertIn("T0\nM109 S220 T0",out)
        self.assertIn("M104 S220 T0 ; set nozzle temperature",out)
        self.assertNotIn("M104 S215 T4 ; set nozzle temperature",out)
        self.assertIn("M109 S215 T4\nT4",out)

    # Verify missing wait late selection fails.
    def test_missing_wait_late_selection_fails(self):
        src=fixture().replace("T0\nM109 S220 T0\n","").replace(";LAYER_CHANGE",";LAYER_CHANGE\nT0")
        with self.assertRaises(m.ReviewError): m.prepare_gcode(src)

    # Verify unrecognized inactive heater fails.
    def test_unrecognized_inactive_heater_fails(self):
        for cmd in ("M104 S225 T4 ; set nozzle temperature","M104 S215 T4","M104 S215 T5 ; set nozzle temperature"):
            src=fixture(";LAYER_CHANGE\n"+cmd+"\n"+tc(0,4))
            with self.assertRaisesRegex(m.ReviewError,"Unclassified"):m.prepare_gcode(src)

    # Verify progress stages and invalidation.
    def test_progress_stages_and_invalidation(self):
        src=fixture(tc(0,1)); stages=[]
        callback=lambda stage,*args:stages.append(stage)
        r,a=m.prepare_gcode(src,progress=callback)
        m.render_candidate(src,r,source_analysis=a,progress=callback)
        self.assertIn("Estimating movement timing",stages)
        self.assertIn("Verifying output",stages)
        s=m.ModeState();s.progress={"stage":"processing"};s.invalidate()
        self.assertIsNone(s.progress)

# ============================================================
# REVISION EXPERIMENT
# ============================================================

class RevisionExperiment(unittest.TestCase):

    # Verify numbered counter persists with preferences.
    def test_numbered_counter_persists_with_preferences(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"prefs.json"
            m.save_reminders(path,False)
            self.assertEqual(m.next_revision(path),("1","1"))
            self.assertEqual(m.next_revision(path),("2","1"))
            self.assertFalse(m.load_reminders(path))
            self.assertEqual(m.load_thermal(path),m.ThermalSettings())

    # Verify only revision comment.
    def test_only_revision_comment(self):
        base="G28\r\nSTART_PRINT"
        self.assertEqual(m.revision_start(base,"1"),base+"\r\n"+m.REVISION_PREFIX+"1\r\n"+m.CYCLE_PREFIX+"1\r\n")
        with self.assertRaises(m.ReviewError):m.revision_start(m.revision_start(base,"1"),"2")

    # Verify native serialized revision line endings.
    def test_native_serialized_revision_line_endings(self):
        base=r"M140 S[bed_temperature_initial_layer_single]\nM190 S[bed_temperature_initial_layer_single]\nG28\nSTART_PRINT\n"
        expected=base+r"; M1D_SLICE_REVISION: 2\n; M1D_SLICE_CYCLE: 1\n"
        self.assertEqual(m.revision_start(base,"2"),expected)
        self.assertEqual(m.revision_start("G28","2"),r"G28\n; M1D_SLICE_REVISION: 2\n; M1D_SLICE_CYCLE: 1\n")
        self.assertEqual(m.revision_start(r"G28\\n","2"),r"G28\\n\n; M1D_SLICE_REVISION: 2\n; M1D_SLICE_CYCLE: 1\n")
        self.assertNotEqual(m.canonical_start(expected),m.canonical_start(expected.replace("START_PRINT","END_PRINT")))

    # Verify actual executable marker required.
    def test_actual_executable_marker_required(self):
        signature=(m.Selection("Single",0),m.ThermalSettings(),1)
        experiment=dict(profile="Sovol M1D",signature=signature,token="1",cycle="1",pending=False)
        src=fixture().replace("START_PRINT\n","START_PRINT\n"+m.REVISION_PREFIX+"1\n"+m.CYCLE_PREFIX+"1\n")
        m.require_slice_revision(src,experiment,"Sovol M1D",signature)
        for changed in (src.replace("CYCLE: 1","CYCLE: 2"),src.replace("REVISION: 1","REVISION: 2"),src.replace(m.REVISION_PREFIX+"1\n",""),src.replace(m.REVISION_PREFIX+"1\n","")+m.REVISION_PREFIX+"1\n"):
            with self.assertRaises(m.ReviewError):m.require_slice_revision(changed,experiment,"Sovol M1D",signature)
        with self.assertRaises(m.ReviewError):m.require_slice_revision(src,None,"Sovol M1D",signature)
        with self.assertRaises(m.ReviewError):m.require_slice_revision(src,experiment,"Sovol M1D",signature[:2]+(2,))
        with self.assertRaises(m.ReviewError):m.require_slice_revision(src,dict(experiment,pending=True),"Sovol M1D",signature)
