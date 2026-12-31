# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Exploratory nozzle configuration: mocked host, no printer or native slicer."""
import types
import unittest
from unittest.mock import patch
from pathlib import Path
import test_panel
from test_core import fixture, tc
from OrcaSlicer_M1D_Compatibility import (
    Selection, ReviewError, nozzle_vector, effective_nozzle_config,
    physical_nozzle_config, process_edit_plan, nozzle_export_check, plan_gcode,
    render_candidate, config_from, standard_layer_limits, paired_mismatch,
)

SIZES=(.4,.6,.2,.4,.6,.4,.4)
LIMITS={"nozzle_diameter":SIZES,"min_layer_height":(.08,.12,.04,.08,.12,.08,.08),
        "max_layer_height":(.32,.48,.16,.32,.48,.32,.32)}

# Provide the serial helper for the regression fixtures.
def serial(v):return ",".join(f"{n:g}" for n in v)

# ============================================================
# CORE
# ============================================================

class Core(unittest.TestCase):

    # Verify standard limits.
    def test_standard_limits(self):
        self.assertEqual(standard_layer_limits((.2,.4,.6,.8,.25,.5,1)),
            {"min_layer_height":(.04,.08,.12,.16,.05,.1,.2),
             "max_layer_height":(.16,.32,.48,.64,.2,.4,.8)})

    # Verify paired mismatch.
    def test_paired_mismatch(self):
        for mode in ("Mirror","Copy"):
            self.assertEqual(paired_mismatch(LIMITS,Selection(mode,1)),{"left":.4,"right":.6,"tool":1})
            self.assertIsNone(paired_mismatch(LIMITS,Selection(mode,3)))
        self.assertIsNone(paired_mismatch(LIMITS,Selection("Single",1)))
        self.assertIsNone(paired_mismatch(LIMITS,Selection()))

    # Verify vectors.
    def test_vectors(self):
        self.assertEqual(nozzle_vector(serial(SIZES)),SIZES)
        for v in [[.4]*6,[.4]*6+[0],[.4]*6+[float("nan")],[.4]*6+[True]]:
            with self.assertRaises(ReviewError):nozzle_vector(v)
        with self.assertRaises(ReviewError):physical_nozzle_config({"nozzle_diameter":SIZES,"min_layer_height":[.4]*7,"max_layer_height":[.2]*7})

    # Verify every single tool and multi restore.
    def test_every_single_tool_and_multi_restore(self):
        for i in range(7):
            eff=effective_nozzle_config(LIMITS,Selection("Single",i))
            for k in LIMITS:
                self.assertEqual(eff[k],(LIMITS[k][i],)+LIMITS[k][1:])
        self.assertEqual(effective_nozzle_config(LIMITS,Selection()),LIMITS)
        self.assertEqual(effective_nozzle_config(LIMITS,Selection("Mirror",1)),LIMITS)

    # Verify process width percentage conversion preserves auto.
    def test_process_width_percentage_conversion_preserves_auto(self):
        vals={"line_width":"0.45","outer_wall_line_width":"110%","inner_wall_line_width":"0",
              "sparse_infill_line_width":"0.48","outer_wall_filament_id":"0","sparse_infill_filament_id":"1",
              "infill_combination":False,"infill_combination_max_layer_height":"0"}
        changes=process_edit_plan(vals,{"convert":True,"outer_wall_filament_id":"1","sparse_infill_filament_id":"2",
              "combination":"1","combination_max":"80%"},.4)
        self.assertEqual(changes,{"line_width":"112.5%","sparse_infill_line_width":"120%",
              "outer_wall_filament_id":"1","sparse_infill_filament_id":"2","infill_combination":"1",
              "infill_combination_max_layer_height":"80%"})
        with self.assertRaises(ReviewError):process_edit_plan(vals,{"internal_solid_filament_id":"3"},.4)

    # Verify export stale and pair.
    def test_export_stale_and_pair(self):
        cfg={k:serial(v) for k,v in LIMITS.items()}
        self.assertTrue(nozzle_export_check(cfg,Selection(),LIMITS))
        with self.assertRaises(ReviewError):nozzle_export_check(cfg,Selection("Single",1),LIMITS)
        eff=effective_nozzle_config(LIMITS,Selection("Single",1))
        nozzle_export_check({k:serial(v) for k,v in eff.items()},Selection("Single",1),LIMITS)
        for mode in ("Mirror","Copy"):
            with self.assertRaises(ReviewError):nozzle_export_check(cfg,Selection(mode,1),LIMITS)
            nozzle_export_check(cfg,Selection(mode,3),LIMITS)
        with self.assertRaises(ReviewError):nozzle_export_check({},Selection(),LIMITS)

    # Verify mixed toolchange heat and fans.
    def test_mixed_toolchange_heat_and_fans(self):
        text=fixture(tc(0,1)+"\n;WIDTH:0.66\nG1 X30 Y30 E2 F600").replace("; CONFIG_BLOCK_END","; nozzle_diameter = "+serial(SIZES)+"\n; CONFIG_BLOCK_END")
        report=plan_gcode(text)
        candidate,validation=render_candidate(text,report,supervised=True)
        self.assertIn("M109 S220 T1",candidate)
        self.assertIn("G1 X30 Y30 E2 F600",candidate)
        self.assertIn(";WIDTH:0.66",candidate)
        self.assertTrue(any("Mixed nozzle source" in msg for msg in report["information"]))

    # Verify multi render preserves mixed source.
    def test_multi_render_preserves_mixed_source(self):
        text=fixture().replace("; CONFIG_BLOCK_END","; nozzle_diameter = "+serial(SIZES)+"\n; CONFIG_BLOCK_END")
        report=plan_gcode(text)
        candidate,validation=render_candidate(text,report,supervised=True)
        self.assertEqual(config_from(candidate.splitlines())["nozzle_diameter"],serial(SIZES))
        self.assertIn("G1 X20 Y10 E1 F600",candidate)

# ============================================================
# SYNC THREAD
# ============================================================

class SyncThread:

    # Initialize the SyncThread state.
    def __init__(self,target,**kwargs):self.target=target

    # Provide the start helper for the regression fixtures.
    def start(self):self.target()

# ============================================================
# HOST
# ============================================================

class Host(unittest.TestCase):
    setUp=test_panel.PanelTests.setUp
    tearDown=test_panel.PanelTests.tearDown

    # Provide the configure helper for the regression fixtures.
    def configure(self):
        m=self.mod
        self.own={k:serial(v) for k,v in LIMITS.items()}
        self.effective=dict(self.own)
        self.process={k:"0" for k in m.EX_PROCESS_KEYS}
        self.process.update(line_width="0.45",outer_wall_line_width="110%",layer_height="0.2")
        self.process_effective=dict(self.process)
        self.writes=[];self.fail_readback=False

        # Provide the bundle helper for the regression fixtures.
        def bundle():
            return types.SimpleNamespace(current_printer_preset=lambda:types.SimpleNamespace(name=self.profile,config_value=self.own.get),
                current_process_preset=lambda:types.SimpleNamespace(name="Test process",config_value=self.process.get),
                current_filament_preset_names=lambda:["PLA"]*7,
                full_config_value=lambda k:self.effective.get(k,self.process_effective.get(k)))
        self.mock.host.preset_bundle=bundle

        # Provide the begin helper for the regression fixtures.
        def begin(kind):
            pending={}

            # Provide the commit helper for the regression fixtures.
            def commit():
                self.writes.append((kind,pending.copy()))
                own,eff=(self.own,self.effective) if kind=="printer" else (self.process,self.process_effective)
                own.update(pending)
                if not self.fail_readback:eff.update(pending)
                return True
            return types.SimpleNamespace(set=lambda k,v:pending.update({k:v}),commit=commit)
        self.mock.host.preset=types.SimpleNamespace(printer=types.SimpleNamespace(begin_update=lambda:begin("printer")),
            process=types.SimpleNamespace(begin_update=lambda:begin("process")))
        m.save_preferences(m.PREF_PATH,nozzle_controls=True);self.panel.on_load();self.panel.reminders=False
        self.mock.host.ui.show_dialog=lambda **kw:{"decision":"continue","ok":True}

    # Provide the action helper for the regression fixtures.
    def action(self,action,value=None):
        with patch.object(self.mod.threading,"Thread",SyncThread):
            self.panel.on_message({"action":action,"value":value})
            self.panel.on_message({"action":"poll"})

    # Verify explicit opt in then single and restore.
    def test_explicit_opt_in_then_single_and_restore(self):
        self.configure();m=self.mod
        self.assertEqual(self.writes,[])
        self.action("nozzle_apply",{"nozzle_diameter":SIZES})
        self.assertEqual(self.writes,[])
        self.action("mode","Single");self.action("tool",1)
        self.assertEqual(m.nozzle_snapshot(self.profile),effective_nozzle_config(LIMITS,Selection("Single",1)))
        self.assertEqual(m.STATE.nozzle_sessions[self.profile]["physical"],LIMITS)
        self.action("tool",2)
        self.assertEqual(m.nozzle_snapshot(self.profile),effective_nozzle_config(LIMITS,Selection("Single",2)))
        self.action("mode","Multi")
        self.assertEqual(m.nozzle_snapshot(self.profile),LIMITS)
        self.action("nozzle_forget")
        self.assertNotIn(self.profile,m.STATE.nozzle_sessions)
        self.assertEqual(m.nozzle_snapshot(self.profile),LIMITS)

    # Verify new physical values and recovery after reload.
    def test_new_physical_values_and_recovery_after_reload(self):
        self.configure();m=self.mod
        sizes=list(SIZES);sizes[4]=.8
        self.action("nozzle_apply",{"nozzle_diameter":sizes})
        self.action("mode","Single");self.action("tool",4)
        self.assertEqual(m.nozzle_snapshot(self.profile)["nozzle_diameter"][0],.8)
        m.STATE.nozzle_sessions.clear()
        m.STATE.nozzle_verified.clear()
        self.panel.load_preferences()
        m.STATE.set_mode("Multi")
        self.action("poll")
        self.assertEqual(m.nozzle_snapshot(self.profile)["nozzle_diameter"],tuple(sizes))

    # Verify external edit not overwritten.
    def test_external_edit_not_overwritten(self):
        self.configure();m=self.mod
        self.action("nozzle_apply",{"nozzle_diameter":SIZES})
        self.own["nozzle_diameter"]=self.effective["nozzle_diameter"]="0.4,0.4,0.4,0.4,0.4,0.4,0.4"
        self.action("mode","Single")
        self.assertEqual(self.writes,[])
        self.assertIn("changed externally",m.STATE.nozzle_errors[self.profile])

    # Verify auto limits and manual override.
    def test_auto_limits_and_manual_override(self):
        self.configure();m=self.mod
        self.own["max_layer_height"]=self.effective["max_layer_height"]="0.32,"*6+"0.32"
        self.action("poll")
        self.assertEqual(self.writes,[])
        sizes=list(SIZES);sizes[4]=.8
        self.action("nozzle_apply",{"nozzle_diameter":sizes})
        expected=standard_layer_limits(sizes)
        for k,v in expected.items():
            self.assertEqual(m.nozzle_snapshot(self.profile)[k],v)
        custom={"nozzle_diameter":sizes,"min_layer_height":[.05]*7,"max_layer_height":[.15]*7}
        self.action("nozzle_apply",custom)
        self.assertEqual(m.nozzle_snapshot(self.profile)["min_layer_height"],(.05,)*7)
        self.assertEqual(m.nozzle_snapshot(self.profile)["max_layer_height"],(.15,)*7)
        self.action("mode","Single");self.action("tool",4)
        self.action("mode","Multi")
        self.assertEqual(m.nozzle_snapshot(self.profile)["min_layer_height"],(.05,)*7)

    # Verify external reversion in single requires recovery.
    def test_external_reversion_in_single_requires_recovery(self):
        self.configure();m=self.mod
        self.action("nozzle_apply",{"nozzle_diameter":SIZES})
        self.action("mode","Single");self.action("tool",1)
        for k,v in LIMITS.items():self.own[k]=self.effective[k]=serial(v)
        n=len(self.writes)
        self.action("poll")
        self.assertEqual(len(self.writes),n)
        self.assertIn("externally",m.STATE.nozzle_view["conflict"])
        self.mock.host.ui.show_dialog=lambda **kw:{"ok":False}
        self.action("nozzle_restore")
        self.assertEqual(len(self.writes),n)
        self.mock.host.ui.show_dialog=lambda **kw:{"ok":True}
        self.action("nozzle_restore")
        self.assertEqual(m.nozzle_snapshot(self.profile),effective_nozzle_config(LIMITS,Selection("Single",1)))
        self.assertFalse(m.STATE.nozzle_view["conflict"])
        self.action("nozzle_forget")
        self.assertEqual(m.nozzle_snapshot(self.profile),LIMITS)
        self.assertEqual(m.STATE.selection.mode,"Multi")
        self.assertNotIn(self.profile,m.STATE.nozzle_sessions)
        self.assertIn("stopped",m.STATE.nozzle_feedback[self.profile])

    # Verify adopt external native values.
    def test_adopt_external_native_values(self):
        self.configure();m=self.mod
        self.action("nozzle_apply",{"nozzle_diameter":SIZES})
        self.own["nozzle_diameter"]=self.effective["nozzle_diameter"]="0.4,0.4,0.4,0.4,0.4,0.4,0.4"
        self.action("poll")
        self.assertIn("externally",m.STATE.nozzle_view["conflict"])
        n=len(self.writes)
        self.action("nozzle_adopt")
        self.assertEqual(len(self.writes),n+1)
        current=m.nozzle_snapshot(self.profile)
        self.assertEqual(current["min_layer_height"],(.08,)*7)
        self.assertEqual(current["max_layer_height"],(.32,)*7)
        self.assertEqual(m.STATE.nozzle_sessions[self.profile]["physical"]["nozzle_diameter"],(.4,)*7)
        self.assertFalse(m.STATE.nozzle_view["conflict"])
        self.assertIn("adopted",m.STATE.nozzle_feedback[self.profile])

    # Verify original survives apply adopt and restart.
    def test_original_survives_apply_adopt_and_restart(self):
        self.configure();m=self.mod
        # Actual original preset includes custom limits, not all standard.
        original={"nozzle_diameter":(.4,)*7,"min_layer_height":(.06,)*7,"max_layer_height":(.30,)*7}
        for k,v in original.items():self.own[k]=self.effective[k]=serial(v)
        self.action("nozzle_apply",{"nozzle_diameter":SIZES})
        self.assertEqual(m.STATE.nozzle_sessions[self.profile]["original"],original)
        sizes=list(SIZES);sizes[1]=.8
        self.action("nozzle_apply",{"nozzle_diameter":sizes})
        self.action("mode","Single");self.action("tool",2)
        self.action("mode","Multi")
        # Change native T2 only, retain custom limits on unchanged T0.
        current=m.nozzle_snapshot(self.profile);changed=list(current["nozzle_diameter"]);changed[2]=.4
        self.own["nozzle_diameter"]=self.effective["nozzle_diameter"]=serial(changed)
        self.own["min_layer_height"]=self.effective["min_layer_height"]="0.07,0.16,0.04,0.08,0.12,0.08,0.08"
        self.action("poll");self.action("nozzle_adopt")
        self.assertEqual(m.nozzle_snapshot(self.profile)["max_layer_height"][2],.32)
        self.assertEqual(m.nozzle_snapshot(self.profile)["min_layer_height"][0],.07)
        m.STATE.nozzle_sessions.clear();m.STATE.nozzle_verified.clear()
        self.panel.load_preferences()
        self.assertEqual(m.STATE.nozzle_sessions[self.profile]["original"],original)
        self.action("mode","Single");self.action("tool",1)
        self.action("nozzle_forget")
        self.assertEqual(m.nozzle_snapshot(self.profile),original)
        self.assertNotIn(self.profile,m.STATE.nozzle_sessions)
        self.assertIn("Original preset restored",m.STATE.nozzle_feedback[self.profile])

    # Verify legacy entry stop does not invent baseline.
    def test_legacy_entry_stop_does_not_invent_baseline(self):
        self.configure();m=self.mod
        m.persist_nozzle_entry(self.profile,{"physical":LIMITS,"accepted":[LIMITS]})
        m.STATE.nozzle_sessions.clear()
        self.panel.load_preferences()
        self.action("poll")
        self.assertFalse(m.STATE.nozzle_view["original_known"])
        self.action("nozzle_forget")
        self.assertNotIn(self.profile,m.STATE.nozzle_sessions)
        self.assertEqual(m.nozzle_snapshot(self.profile),LIMITS)
        self.assertIn("Original unavailable",m.STATE.nozzle_feedback[self.profile])

    # Verify interrupted stop requires confirmation.
    def test_interrupted_stop_requires_confirmation(self):
        self.configure();m=self.mod
        self.action("nozzle_apply",{"nozzle_diameter":[.8]*7})
        entry=m.STATE.nozzle_sessions[self.profile]
        m.persist_nozzle_entry(self.profile,{**entry,"stop_pending":True})
        n=len(self.writes)
        self.action("poll")
        self.assertEqual(len(self.writes),n)
        self.assertIn("interrupted",m.STATE.nozzle_view["conflict"])
        self.action("nozzle_forget")
        self.assertEqual(m.nozzle_snapshot(self.profile),LIMITS)
        self.assertNotIn(self.profile,m.STATE.nozzle_sessions)

    # Verify default off and confirmed disable.
    def test_default_off_and_confirmed_disable(self):
        self.configure();m=self.mod
        # Simulate default preference with no earlier session.
        m.save_preferences(m.PREF_PATH,nozzle_controls=False)
        self.panel.load_preferences()
        self.action("poll")
        self.assertFalse(m.STATE.nozzle_controls)
        self.assertEqual(m.STATE.nozzle_view,{})
        self.action("nozzle_apply",{"nozzle_diameter":[.8]*7})
        self.assertEqual(self.writes,[])
        self.action("nozzle_controls",True)
        self.assertTrue(m.STATE.nozzle_controls)
        self.action("nozzle_apply",{"nozzle_diameter":[.8]*7})
        self.action("mode","Single");self.action("tool",2)
        self.mock.host.ui.show_dialog=lambda **kw:{"ok":False}
        self.action("nozzle_controls",False)
        self.assertTrue(m.STATE.nozzle_controls)
        self.mock.host.ui.show_dialog=lambda **kw:{"ok":True}
        self.action("nozzle_controls",False)
        self.assertFalse(m.STATE.nozzle_controls)
        self.assertEqual(m.nozzle_snapshot(self.profile),LIMITS)
        self.assertNotIn(self.profile,m.STATE.nozzle_sessions)
        self.assertFalse(m.load_preferences(m.PREF_PATH)["nozzle_controls"])

    # Verify paused legacy session does not mutate until enabled.
    def test_paused_legacy_session_does_not_mutate_until_enabled(self):
        self.configure();m=self.mod
        self.action("nozzle_apply",{"nozzle_diameter":[.8]*7})
        m.save_preferences(m.PREF_PATH,nozzle_controls=False)
        self.panel.load_preferences()
        n=len(self.writes)
        self.action("mode","Single");self.action("tool",1)
        self.assertEqual(len(self.writes),n)
        self.assertIn("disabled",m.STATE.nozzle_view["conflict"])
        self.action("nozzle_forget")
        self.assertEqual(m.nozzle_snapshot(self.profile),LIMITS)

    # Verify pipeline selection readback.
    def test_pipeline_selection_readback(self):
        self.configure();m=self.mod
        key="slicing_pipeline_plugin"
        for raw,status in [('','missing'),('"M1D G-code Review (development)"', 'duplicate/obsolete'),
                           ('"M1D G-code Processing"','selected'),
                           ('"M1D G-code Processing";"M1D G-code Processing"','duplicate/obsolete')]:
            self.process[key]=self.process_effective[key]=raw
            self.action("poll")
            self.assertEqual(m.STATE.pipeline_status,status)
            self.assertEqual(bool(m.STATE.pipeline_warning),status!="selected")
        self.process_effective[key]=""
        self.action("poll")
        self.assertEqual(m.STATE.pipeline_status,"unknown")

    # Verify pipeline correction consent and preservation.
    def test_pipeline_correction_consent_and_preservation(self):
        self.configure();m=self.mod;key="slicing_pipeline_plugin"
        raw='"Other; plugin";"M1D G-code Review (development)";"Another";"M1D G-code Processing";"M1D G-code Processing"'
        self.process[key]=self.process_effective[key]=raw
        self.action("poll")
        self.assertTrue(m.STATE.pipeline_can_repair)
        self.mock.host.ui.show_dialog=lambda **kw:{"ok":False}
        self.action("correct_pipeline")
        self.assertEqual(self.writes,[])
        self.mock.host.ui.show_dialog=lambda **kw:{"ok":True}
        self.action("correct_pipeline")
        self.assertEqual(self.writes,[("process",{key:'"Other; plugin";"M1D G-code Processing";"Another"'})])
        self.assertEqual(m.STATE.pipeline_status,"selected")
        self.assertEqual(m.STATE.pipeline_result,"");self.assertTrue(any("Reslice" in item[1] for item in self.notices))
        self.assertFalse(m.STATE.pipeline_busy)
        self.assertFalse(m.STATE.pipeline_can_repair)

    # Verify auto pipeline opt in persists and notifies once per repair.
    def test_auto_pipeline_opt_in_persists_and_notifies_once_per_repair(self):
        self.configure();m=self.mod;key="slicing_pipeline_plugin"
        raw='"Other"'
        self.process[key]=self.process_effective[key]=raw
        self.action("poll")
        self.assertFalse(m.STATE.auto_pipeline)
        self.assertEqual(self.writes,[])
        self.notices.clear()

        # Provide the unexpected dialog helper for the regression fixtures.
        def unexpected_dialog(**kw):raise AssertionError("Auto repair must not prompt")
        self.mock.host.ui.show_dialog=unexpected_dialog
        self.action("auto_pipeline",True)
        self.assertTrue(m.load_preferences(m.PREF_PATH)["auto_pipeline"])
        self.assertEqual(self.writes,[("process",{key:'"Other";"M1D G-code Processing"'})])
        self.assertEqual(m.STATE.pipeline_warning,"")
        self.assertEqual(m.STATE.pipeline_result,"")
        self.assertEqual([n[1] for n in self.notices],["M1D G-code Processing added. Reslice affected plates."])
        self.action("poll");self.action("poll")
        self.assertEqual(len(self.writes),1)
        self.assertEqual(len(self.notices),1)
        self.process[key]=self.process_effective[key]=raw
        self.action("poll")
        self.assertEqual(len(self.writes),2)
        self.assertEqual(len(self.notices),2)
        self.action("auto_pipeline",False)
        self.process[key]=self.process_effective[key]=raw
        self.action("poll")
        self.assertEqual(len(self.writes),2)
        self.assertFalse(m.load_preferences(m.PREF_PATH)["auto_pipeline"])

    # Verify auto pipeline obsolete duplicate and non M1D.
    def test_auto_pipeline_obsolete_duplicate_and_non_m1d(self):
        self.configure();m=self.mod;key="slicing_pipeline_plugin"
        raw='"A";"M1D G-code Review (development)";"M1D G-code Processing";"M1D G-code Processing";"B"'
        self.process[key]=self.process_effective[key]=raw
        self.action("auto_pipeline",True)
        self.assertEqual(self.writes,[("process",{key:'"A";"M1D G-code Processing";"B"'})])
        self.assertTrue(any("selection corrected" in n[1] for n in self.notices))
        self.profile="Other printer"
        self.process[key]=self.process_effective[key]=""
        self.action("poll");self.assertEqual(len(self.writes),1)
        self.profile="Sovol M1D"
        self.action("poll");self.assertEqual(len(self.writes),2)

    # Verify auto pipeline unknown busy and failure latch.
    def test_auto_pipeline_unknown_busy_and_failure_latch(self):
        self.configure();m=self.mod;key="slicing_pipeline_plugin"
        self.process[key]="";self.process_effective[key]='"Other"'
        self.action("auto_pipeline",True)
        self.assertEqual(self.writes,[])
        self.process_effective[key]=""
        m.STATE.export_token=object()
        self.action("poll");self.assertEqual(self.writes,[])
        m.STATE.export_token=None
        self.fail_readback=True
        self.action("poll")
        self.assertEqual(len(self.writes),1)
        self.assertIn("Readback not verified",m.STATE.pipeline_result)
        self.assertFalse(any("Processing added" in n[1] for n in self.notices))
        # Simulate a native rollback: same failed input must not loop.
        self.process[key]=self.process_effective[key]=""
        self.action("poll");self.action("poll")
        self.assertEqual(len(self.writes),1)
        self.fail_readback=False
        self.action("refresh")
        self.assertEqual(len(self.writes),2)
        self.assertEqual(m.STATE.pipeline_status,"selected")

    # Verify auto pipeline loads saved preference and repairs at startup.
    def test_auto_pipeline_loads_saved_preference_and_repairs_at_startup(self):
        self.configure();m=self.mod;key="slicing_pipeline_plugin"
        self.process[key]=self.process_effective[key]=""
        m.save_preferences(m.PREF_PATH,auto_pipeline=True)
        with patch.object(m.threading,"Thread",SyncThread):
            self.panel.on_load()
            self.panel.on_message({"action":"poll"})
        self.assertTrue(m.STATE.auto_pipeline)
        self.assertEqual(self.writes,[("process",{key:'"M1D G-code Processing"'})])
        self.assertTrue(any("Processing added" in n[1] for n in self.notices))

    # Verify pipeline unknown and failed readback.
    def test_pipeline_unknown_and_failed_readback(self):
        self.configure();m=self.mod;key="slicing_pipeline_plugin"
        self.process[key]="";self.process_effective[key]='"Other"'
        self.action("poll")
        self.assertFalse(m.STATE.pipeline_can_repair)
        self.action("correct_pipeline")
        self.assertEqual(self.writes,[])
        self.process_effective[key]=""
        self.fail_readback=True
        self.action("correct_pipeline")
        self.assertEqual(len(self.writes),1)
        self.assertIn("Readback not verified",m.STATE.pipeline_result)
        self.assertEqual(m.STATE.pipeline_status,"unknown")
        self.action("poll")
        self.assertEqual(len(self.writes),1)

    # Verify pipeline switch after consent no write.
    def test_pipeline_switch_after_consent_no_write(self):
        self.configure();m=self.mod;key="slicing_pipeline_plugin"
        self.process[key]=self.process_effective[key]=""

        # Provide the dialog helper for the regression fixtures.
        def dialog(**kw):
            self.process[key]=self.process_effective[key]='"Other"'
            return {"ok":True}
        self.mock.host.ui.show_dialog=dialog
        self.action("correct_pipeline")
        self.assertEqual(self.writes,[])
        self.assertIn("Preset changed",m.STATE.pipeline_result)

    # Verify readback fail latches.
    def test_readback_fail_latches(self):
        self.configure();m=self.mod;self.fail_readback=True
        self.action("nozzle_apply",{"nozzle_diameter":[.8]*7})
        self.assertIn(self.profile,m.STATE.nozzle_errors)
        self.action("poll")
        self.assertEqual(len(self.writes),1)

    # Verify process apply explicit.
    def test_process_apply_explicit(self):
        self.configure();m=self.mod
        self.action("exploratory_process",{"convert":True,"reference":.4,"outer_wall_filament_id":"1","sparse_infill_filament_id":"2",
            "combination":"1","combination_max":"0.4"})
        self.assertEqual(self.process["line_width"],"112.5%")
        self.assertEqual(self.process["outer_wall_line_width"],"110%")
        self.assertEqual(self.process["sparse_infill_filament_id"],"2")
        self.assertIn("Verified",m.STATE.exploratory_process_status)
        self.assertFalse(m.STATE.process_busy)

    # Verify stale native export refused without write.
    def test_stale_native_export_refused_without_write(self):
        self.configure();m=self.mod
        self.action("nozzle_apply",{"nozzle_diameter":SIZES})
        self.action("mode","Single");self.action("tool",1)
        self.mock.slicing.Step=types.SimpleNamespace(psGCodePostProcess="post")
        self.mock.PluginResult.FatalError="fatal"
        raw=fixture().replace("; CONFIG_BLOCK_END","\n".join(f"; {k} = {serial(v)}" for k,v in LIMITS.items())+"\n; CONFIG_BLOCK_END")
        p=Path(self.temp.name)/"stale.gcode";p.write_text(raw)
        ctx=types.SimpleNamespace(step="post",gcode_path=str(p),orca_version="2.5.4",host="File",output_name="test.gcode")
        result=m.ReviewPipeline().execute(ctx)
        self.assertEqual(result[0],"fatal",result)
        self.assertIn("reslice",result[1])
        self.assertEqual(p.read_text(),raw)
        good=raw
        for k,v in LIMITS.items():good=good.replace(f"; {k} = {serial(v)}",f"; {k} = {serial(effective_nozzle_config(LIMITS,Selection('Single',1))[k])}")
        p.write_text(good)
        result=m.ReviewPipeline().execute(ctx)
        self.assertEqual(result[0],"success",result)
        self.assertIn("M109 S220 T1",p.read_text())
