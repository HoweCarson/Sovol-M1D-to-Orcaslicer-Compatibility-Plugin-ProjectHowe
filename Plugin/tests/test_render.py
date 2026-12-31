# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

import copy
import tempfile
import unittest
from unittest.mock import patch
import OrcaSlicer_M1D_Compatibility as m
from pathlib import Path
from test_core import fixture,tc
from OrcaSlicer_M1D_Compatibility import (plan_gcode,render_candidate,ReviewError,
    atomic_candidate_write,allow_test_export,Selection,motion_timing,scan,validate_multi_candidate)

# ============================================================
# RENDER TESTS
# ============================================================

class RenderTests(unittest.TestCase):

    # Verify cached analysis scans once and matches uncached output.
    def test_cached_analysis_scans_once_and_matches_uncached_output(self):
        src=fixture(tc(0,1)+"\nG4 S70\n"+tc(1,0))
        with patch.object(m,"scan",wraps=m.scan) as counted:
            report,analysis=m.prepare_gcode(src)
            result,v=m.render_candidate(src,report,source_analysis=analysis)
            self.assertEqual(counted.call_count,1)
        uncached,other=m.render_candidate(src,report)
        self.assertEqual(result,uncached)
        self.assertEqual(v,other)

    # Verify cached analysis rejects changed source.
    def test_cached_analysis_rejects_changed_source(self):
        src=fixture(tc(0,1))
        report,analysis=m.prepare_gcode(src)
        changed=src.replace("G1 X20 Y10","G1 X21 Y10")
        self.assertEqual(len(src),len(changed))
        with self.assertRaisesRegex(m.ReviewError,"Cached source analysis"):
            m.render_candidate(changed,report,source_analysis=analysis)

    # Verify cached analysis independent of report timeline.
    def test_cached_analysis_independent_of_report_timeline(self):
        src=fixture(tc(0,1)+"\nG4 S70\n"+tc(1,0))
        report,analysis=m.prepare_gcode(src)
        report["tool_uses"]=[]
        for e in report["edits"]:
            e["operations"]=[o for o in e["operations"] if not o["reason"].startswith("Standby-return temperature wait")]
        with self.assertRaisesRegex(m.ReviewError,"Missing first-use or standby-return"):
            m.render_candidate(src,report,source_analysis=analysis)

    # Verify multi scan skip geometry retains unknown xy error.
    def test_multi_scan_skip_geometry_retains_unknown_xy_error(self):
        src=fixture().replace("G1 X10 Y10 Z.2 F600","G1 X10 Z.2 F600")
        with self.assertRaisesRegex(m.ReviewError,"Unknown XY"):
            m.prepare_gcode(src)

    # Verify multi render.
    def test_multi_render(self):
        src=fixture("M104 S220 T2 ; preheat T2 time: 60s\n"+tc(0,1)+"\nG4 S70\n"+tc(1,0))
        result,validation=render_candidate(src,plan_gcode(src))
        self.assertTrue(validation["motion_preserved"])
        self.assertEqual(validation["waited_tools"],[0,1])
        self.assertEqual(validation["wait_sequence"],[0,1,0])
        self.assertEqual(validation["standby_return_waits"],1)
        self.assertIn("M109 S220 T0\nT0\nSET_FAN_SPEED FAN=fan1 SPEED=0",result)
        self.assertEqual(validation["shutdown_tools"],[1])
        self.assertEqual(validation["tool_changes"],2)
        self.assertIn("T1\nSET_FAN_SPEED FAN=fan1 SPEED=1\nSET_FAN_SPEED FAN=fan0 SPEED=0",result)
        self.assertNotIn("preheat T2 time:",result)
        self.assertIn("; M1D_PROCESSING_STATUS: SUCCESS",result)
        with self.assertRaises(ReviewError):plan_gcode(result)

    # Verify short reuse no wait.
    def test_short_reuse_no_wait(self):
        src=fixture(tc(0,1)+"\nG4 S10\n"+tc(1,0))
        result,v=render_candidate(src,plan_gcode(src))
        self.assertEqual(v["wait_sequence"],[0,1])
        self.assertEqual(v["standby_return_waits"],0)
        self.assertEqual(result.count("M109 S220 T0"),1)

    # Verify standby return layer temperature.
    def test_standby_return_layer_temperature(self):
        src=fixture(tc(0,4)+"\nG4 S70\n"+tc(4,0)+"\n;LAYER_CHANGE\nG4 S70\n"+tc(0,4))
        result,v=render_candidate(src,plan_gcode(src))
        self.assertEqual(v["wait_sequence"],[0,4,0,4])
        self.assertEqual(v["standby_return_waits"],2)
        self.assertIn("M109 S215 T4\nT4",result)

    # Verify missing standby wait rejected.
    def test_missing_standby_wait_rejected(self):
        src=fixture(tc(0,1)+"\nG4 S70\n"+tc(1,0))
        report=plan_gcode(src)
        for e in report["edits"]:
            e["operations"]=[o for o in e["operations"] if not o["reason"].startswith("Standby-return temperature wait")]
        with self.assertRaisesRegex(ReviewError,"Missing first-use or standby-return"):
            render_candidate(src,report)

    # Verify unexpected short reuse wait rejected.
    def test_unexpected_short_reuse_wait_rejected(self):
        src=fixture(tc(0,1)+"\nG4 S10\n"+tc(1,0))
        report=plan_gcode(src)
        for e in report["edits"]:
            if e["original"]=="T0":
                e["operations"].append({"kind":"before","commands":["M109 S220 T0"],"reason":"unneeded wait"})
        with self.assertRaisesRegex(ReviewError,"Unexpected wait"):
            render_candidate(src,report)

    # Verify native second layer transition.
    def test_native_second_layer_transition(self):
        transition="M104 S215 T0 ; set nozzle temperature"
        src=fixture(";LAYER_CHANGE\n"+transition+"\n"+tc(0,1).replace("M104 S220","M104 S215"),
                    temp="215,215,215,215,215,215,215")
        result,v=render_candidate(src,plan_gcode(src))
        self.assertEqual(result.count(transition),1)
        self.assertIn(";LAYER_CHANGE\n"+transition,result)
        self.assertEqual(v["native_layer_temperature_transitions"],1)
        self.assertIn("M109 S215 T1",result)

    # Verify implicit second layer transition.
    def test_implicit_second_layer_transition(self):
        for t in (0,2,6):
            with self.subTest(t=t):
                src=fixture(";LAYER_CHANGE\nM104 S215 ; set nozzle temperature",
                            temp="215,215,215,215,215,215,215").replace("T0\nM109 S220 T0",f"T{t}\nM109 S220 T{t}")
                report=plan_gcode(src)
                out,v=render_candidate(src,report)
                self.assertIn(f";LAYER_CHANGE\nM104 S215 T{t} ; set nozzle temperature",out)
                self.assertEqual(v["native_layer_temperature_transitions"],1)
                self.assertEqual(v["waited_tools"],[t])
                self.assertTrue(any("without tool resolved" in a for a in report["information"]))
                self.assertFalse(any("without tool resolved" in a for a in report["advisories"]))

    # Verify implicit second layer wrong temperature rejected.
    def test_implicit_second_layer_wrong_temperature_rejected(self):
        for body in (";LAYER_CHANGE\nM104 S210 ; set nozzle temperature",
                     "M104 S215 ; set nozzle temperature",
                     ";LAYER_CHANGE\nM104 S215 ; unrelated command",
                     ";LAYER_CHANGE\n;LAYER_CHANGE\nM104 S215 ; set nozzle temperature"):
            with self.subTest(body=body):
                with self.assertRaisesRegex(ReviewError,"Unclassified"):
                    plan_gcode(fixture(body,temp="215,215,215,215,215,215,215"))

    # Verify implicit transition tamper rejected.
    def test_implicit_transition_tamper_rejected(self):
        src=fixture(";LAYER_CHANGE\nM104 S215 ; set nozzle temperature",temp="215,215,215,215,215,215,215")
        for replacement in ([],["M104 S220 T0 ; set nozzle temperature"],["M104 S215 T1 ; set nozzle temperature"],["M104 S215 ; set nozzle temperature"]):
            report=plan_gcode(src)
            for edit in report["edits"]:
                if edit["original"]=="M104 S215 ; set nozzle temperature":
                    edit["operations"][0]["commands"]=replacement
            with self.assertRaises(ReviewError):render_candidate(src,report)

    # Verify native second layer transition nonzero active.
    def test_native_second_layer_transition_nonzero_active(self):
        src=fixture(tc(0,4)+"\n;LAYER_CHANGE\nM104 S215 T4 ; set nozzle temperature")
        result,v=render_candidate(src,plan_gcode(src))
        self.assertEqual(v["native_layer_temperature_transitions"],1)
        self.assertIn("M104 S215 T4 ; set nozzle temperature",result)

    # Verify native second layer transition reject other commands.
    def test_native_second_layer_transition_reject_other_commands(self):
        for body in (";LAYER_CHANGE\nM104 S210 T0 ; set nozzle temperature",
                     ";LAYER_CHANGE\nM104 S215 T1 ; set nozzle temperature",
                     "M104 S215 T0 ; set nozzle temperature",
                     ";LAYER_CHANGE\n"+tc(0,1,"M104 S215 T1 ; set nozzle temperature")):
            with self.subTest(body=body):
                with self.assertRaisesRegex(ReviewError,"Unclassified"):
                    plan_gcode(fixture(body,temp="215,215,215,215,215,215,215"))

    # Verify profile matched active nonstandard temperature is advisory.
    def test_profile_matched_active_nonstandard_temperature_is_advisory(self):
        for body in (";LAYER_CHANGE\nM104 S215 T0",";LAYER_CHANGE\n;LAYER_CHANGE\nM104 S215 T0 ; custom comment"):
            src=fixture(body,temp="215,215,215,215,215,215,215")
            report=plan_gcode(src)
            self.assertTrue(any("nonstandard active-tool" in msg for msg in report["advisories"]))
            out,v=render_candidate(src,report)
            self.assertIn(body,out)
            self.assertEqual(v["advisory_temperature_transitions"],1)
            for e in report["edits"]:
                if e["original"].startswith("M104 S215 T0"):
                    e["operations"].append({"kind":"remove","commands":[],"reason":"tamper"})
            with self.assertRaisesRegex(ReviewError,"transition changed or moved"):
                render_candidate(src,report)

    # Verify native second layer transition tamper rejected.
    def test_native_second_layer_transition_tamper_rejected(self):
        src=fixture(";LAYER_CHANGE\nM104 S215 T0 ; set nozzle temperature",temp="215,215,215,215,215,215,215")
        report=plan_gcode(src)
        for e in report["edits"]:
            if e["original"]=="M104 S215 T0 ; set nozzle temperature":
                e["operations"].append({"kind":"remove","commands":[],"reason":"tamper"})
        with self.assertRaisesRegex(ReviewError,"transition changed or moved"):
            render_candidate(src,report)

    # Verify render paired native wait.
    def test_render_paired_native_wait(self):
        src=fixture()
        for mode in ("Copy","Mirror"):
            output,validation=render_candidate(src,plan_gcode(src,Selection(mode,1)))
            self.assertIn("M109 S220 T1\nM109 S220 T0\nT1\n"+mode.upper()+"_PRINT",output)
            self.assertEqual(validation["native_initial_waits"],1)
            self.assertEqual(validation["waited_tools"],[1,0])

    # Verify single all tools and first material.
    def test_single_all_tools_and_first_material(self):
        for t in range(7):
            src=fixture("M104 S205 T0",temp="205,220,220,220,215,215,215")
            result,v=render_candidate(src,plan_gcode(src,Selection("Single",t)),supervised=True)
            self.assertIn(f"M104 S220 T{t}\nM109 S220 T{t}\nT{t}",result)
            self.assertIn(f"M104 S205 T{t}",result)
            self.assertIn(f"; SELECTED_EXTRUDER: {t}",result)
            self.assertIn("SUPERVISED TEST",result)
            self.assertEqual(v["export_purpose"],"SUPERVISED_TEST")
            self.assertEqual(v["tool_changes"],0)

    # Verify single no native wait all tools.
    def test_single_no_native_wait_all_tools(self):
        src=fixture(";LAYER_CHANGE\nM104 S215 ; set nozzle temperature",temp="215,215,215,215,215,215,215").replace("M109 S220 T0\n","")
        for t in range(7):
            result,v=render_candidate(src,plan_gcode(src,Selection("Single",t)),supervised=True)
            self.assertIn(f"M104 S220 T{t}\nM109 S220 T{t}\nT{t}",result)
            self.assertIn(f"M104 S215 T{t}",result)
            self.assertEqual(v["native_initial_waits"],0)
            self.assertEqual(result.count("M109 "),1)

    # Verify single no native wait with ambiguous startup heat.
    def test_single_no_native_wait_with_ambiguous_startup_heat(self):
        for heat in ("M104 S190 T0","M104 S220","M104 S230 T1"):
            src=fixture().replace("M109 S220 T0",heat)
            with self.subTest(heat=heat):
                with self.assertRaisesRegex(ReviewError,"ambiguous startup"):
                    plan_gcode(src,Selection("Single",0))

    # Verify single no native wait late tool rejected.
    def test_single_no_native_wait_late_tool_rejected(self):
        src=fixture().replace("T0\nM109 S220 T0\n","").replace(";LAYER_CHANGE",";LAYER_CHANGE\nT0")
        with self.assertRaisesRegex(ReviewError,"T0 before the first layer"):
            plan_gcode(src,Selection("Single",0))

    # Verify single no native wait tampered wait rejected.
    def test_single_no_native_wait_tampered_wait_rejected(self):
        src=fixture().replace("M109 S220 T0\n","")
        report=plan_gcode(src,Selection("Single",6))
        for e in report["edits"]:
            for o in e["operations"]:
                if "M109 S220 T6" in o["commands"]:
                    o["commands"].remove("M109 S220 T6")
        with self.assertRaisesRegex(ReviewError,"mapping or heater routing"):
            render_candidate(src,report)

    # Verify paired no native wait all right tools.
    def test_paired_no_native_wait_all_right_tools(self):
        src=fixture(";LAYER_CHANGE\nM104 S215 ; set nozzle temperature\nM106 S127",temp="215,215,215,215,215,215,215").replace("M109 S220 T0\n","")
        for mode in ("Copy","Mirror"):
            for t in range(1,7):
                out,v=render_candidate(src,plan_gcode(src,Selection(mode,t)))
                self.assertIn(f"M104 S220 T0\nM104 S220 T{t}\nM109 S220 T{t}\nM109 S220 T0\nT{t}\n"+mode.upper()+"_PRINT",out)
                self.assertIn(f"M104 S215 T{t}\nM104 S215 T0",out)
                self.assertIn("M106 S127\nSET_FAN_SPEED FAN=fan1 SPEED=0.5",out)
                self.assertEqual(v["native_initial_waits"],0)

    # Verify paired bad commands and geometry.
    def test_paired_bad_commands_and_geometry(self):
        for body in (";LAYER_CHANGE\nM104 S999","M106 S256","M106 P1 S127","M107 P1","T0","T1","SET_DUAL_CARRIAGE CARRIAGE=1"):
            with self.assertRaises(ReviewError):
                plan_gcode(fixture(body),Selection("Copy",1))
        with self.assertRaises(ReviewError):plan_gcode(fixture(x=139),Selection("Mirror",1))
        with self.assertRaises(ReviewError):plan_gcode(fixture("G1 X139 F600"),Selection("Mirror",1))

    # Verify paired tampered fan wait and motion.
    def test_paired_tampered_fan_wait_and_motion(self):
        src=fixture("M106 S127")
        for original,replacement in [("SET_FAN_SPEED FAN=fan1 SPEED=0.5","SET_FAN_SPEED FAN=fan1 SPEED=1"),("M109 S220 T1","M109 S220 T2"),("COPY_PRINT","MIRROR_PRINT")]:
            report=plan_gcode(src,Selection("Copy",1))
            for e in report["edits"]:
                for o in e["operations"]:
                    o["commands"]=[replacement if c==original else c for c in o["commands"]]
            with self.assertRaises(ReviewError):render_candidate(src,report)

    # Verify single reject painted or tower.
    def test_single_reject_painted_or_tower(self):
        for body in (tc(0,1),";TYPE:Prime tower","T0"):
            with self.assertRaises(ReviewError):plan_gcode(fixture(body),Selection("Single",0))

    # Verify single reject tampered heater.
    def test_single_reject_tampered_heater(self):
        src=fixture();p=plan_gcode(src,Selection("Single",3))
        for e in p["edits"]:
            for o in e["operations"]:
                if "M109 S220 T3" in o["commands"]:
                    o["commands"][1]="M109 S220 T4"
        with self.assertRaisesRegex(ReviewError,"mapping or heater"):render_candidate(src,p,True)

    # Verify wrong anchor.
    def test_wrong_anchor(self):
        src=fixture();p=plan_gcode(src)
        p["edits"][0]["original"]="G28"
        with self.assertRaisesRegex(ReviewError,"anchor"):render_candidate(src,p)

    # Verify motion edit rejected.
    def test_motion_edit_rejected(self):
        src=fixture();p=plan_gcode(src)
        i=next(i for i,l in enumerate(src.splitlines(),1) if l.startswith("G1 X20"))
        p["edits"].append({"line":i,"original":src.splitlines()[i-1],"operations":[
            {"kind":"replace","commands":["G1 X25 Y10 E3 F600"],"reason":"tampered"}]})
        with self.assertRaisesRegex(ReviewError,"sequence changed"):render_candidate(src,p)

    # Verify invalid temperature rejected.
    def test_invalid_temperature_rejected(self):
        src=fixture();p=plan_gcode(src)
        for e in p["edits"]:
            for o in e["operations"]:
                if o["commands"]==["M109 S220 T0"]:o["commands"]=["M109 S230 T5"]
        with self.assertRaisesRegex(ReviewError,"Unexpected heater"):render_candidate(src,p)

    # Verify atomic replacement.
    def test_atomic_replacement(self):
        src=fixture();candidate,v=render_candidate(src,plan_gcode(src))
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/"working.gcode";f.write_text(src)
            atomic_candidate_write(f,src,candidate,v)
            self.assertEqual(f.read_text(),candidate)
            self.assertEqual(len(list(Path(d).iterdir())),1)
            with self.assertRaisesRegex(ReviewError,"changed"):atomic_candidate_write(f,src,candidate,v)

    # Verify supervised export any name.
    def test_supervised_export_any_name(self):
        for name in ("ordinary.gcode","my custom model 123.gcode","M1D_REVIEW.gcode",r"C:\temp\example.GCODE",""):
            self.assertTrue(allow_test_export("File",name))
        for host in ("Klipper","OctoPrint","Moonraker","unknown"):
            self.assertTrue(allow_test_export(host,"ordinary.gcode"))
        for host in ("","  ",None,False):
            self.assertFalse(allow_test_export(host,"ordinary.gcode"))

    # Verify acceleration estimate.
    def test_acceleration_estimate(self):
        moves=[(1,10,100,100,(1,0,0,0),5)]
        self.assertGreater(motion_timing(moves,set())[1],0.1)

    # Verify timing normalization.
    def test_timing_normalization(self):
        src=fixture("G4 S100\n; estimated printing time (normal mode) = 2m 0s")
        r=plan_gcode(src)
        self.assertEqual(r["timing"]["slicer_estimate_seconds"],120)
        self.assertEqual(r["timing"]["scheduled_seconds"],120)

if __name__=="__main__":unittest.main()
