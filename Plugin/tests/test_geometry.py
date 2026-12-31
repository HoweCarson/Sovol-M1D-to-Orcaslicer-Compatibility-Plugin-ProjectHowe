# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Mock tests for isolated unsaved geometry transactions."""
import types
import unittest
from pathlib import Path
from test_core import fixture
import test_panel

# ============================================================
# GEOMETRY TESTS
# ============================================================

class GeometryTests(unittest.TestCase):
    setUp=test_panel.PanelTests.setUp
    tearDown=test_panel.PanelTests.tearDown

    # Provide the configure helper for the regression fixtures.
    def configure(self):
        m=self.mod
        self.own=dict(printable_area=m.FULL_BED,extruder_printable_area=m.MULTI_TOOLS,
                      bed_exclude_area="0x0",machine_start_gcode=r"G28\nSTART_PRINT\n")
        self.effective={k:self.own[k] for k in m.BED_KEYS[:3]}
        self.base=self.own.copy()
        self.mods=[]
        self.native_ranges=self.own["extruder_printable_area"]
        self.corrupt=False
        self.fail_key=None
        self.fail_value=None
        self.mock.host.preset_bundle=lambda:types.SimpleNamespace(
            current_printer_preset=lambda:types.SimpleNamespace(name=self.profile,config_value=self.own.get),
            full_config_value=self.effective.get,current_filament_preset_names=lambda:["PLA"]*7)

        # Provide the begin helper for the regression fixtures.
        def begin():
            pending={}

            # Provide the set value helper for the regression fixtures.
            def set_value(k,v):
                self.mods.append((k,v));pending[k]=v

            # Provide the commit helper for the regression fixtures.
            def commit():
                for k,v in pending.items():
                    if k==self.fail_key and (self.fail_value is None or v==self.fail_value): raise RuntimeError("Mock transaction failed")
                    self.own[k]=v
                    if k in self.effective: self.effective[k]="0x0" if self.corrupt else v
                    # Model only the hypothesized native cache behavior, not a
                    # test of the actual Windows host.
                    if k=="bed_exclude_area": self.native_ranges=self.own["extruder_printable_area"]
                return {"ok":True}
            return types.SimpleNamespace(set=set_value,commit=commit)
        self.mock.host.preset=types.SimpleNamespace(printer=types.SimpleNamespace(begin_update=begin))
        self.cap=m.ExperimentalGeometry()
        self.panel.on_load()

    # Verify three modes independent changes and restore.
    def test_three_modes_independent_changes_and_restore(self):
        self.configure();m=self.mod
        for mode,key,value in [
            ("Single","extruder_printable_area","#".join([m.FULL_BED]*7)),
            ("Copy","bed_exclude_area",m.rect(178,360)),
            ("Mirror","bed_exclude_area",m.rect(138,360))]:
            m.STATE.set_mode(mode)
            self.assertEqual(self.cap.execute()[0],"success")
            if mode=="Single":
                self.assertEqual(self.mods[-3:],[(key,value),("bed_exclude_area",m.rect(178,360)),("bed_exclude_area",self.base["bed_exclude_area"])])
                self.assertEqual(self.native_ranges,value)
            else: self.assertEqual(self.mods[-1],(key,value))
            self.assertEqual(self.own,{**self.base,key:value})
            m.STATE.set_mode("Multi")
            self.assertEqual(self.own[key],value)  # no auto edits
            self.assertEqual(self.cap.execute()[0],"success")
            if mode=="Single":
                self.assertEqual(self.mods[-3:],[(key,self.base[key]),("bed_exclude_area",m.rect(178,360)),("bed_exclude_area",self.base["bed_exclude_area"])])
                self.assertEqual(self.native_ranges,self.base[key])
            else: self.assertEqual(self.mods[-1],(key,self.base[key]))
            self.assertEqual(self.own,self.base)
            self.assertIsNone(m.STATE.geometry_experiment)
        self.assertEqual(len(self.mods),10)

    # Verify reject unfamiliar geometry without edit.
    def test_reject_unfamiliar_geometry_without_edit(self):
        self.configure();self.mod.STATE.set_mode("Copy")
        self.own["bed_exclude_area"]="0x0,1x0,1x1,0x1"
        self.assertEqual(self.cap.execute()[0],"recoverable")
        self.assertEqual(self.mods,[])

    # Verify failed effective geometry latches until discard.
    def test_failed_effective_geometry_latches_until_discard(self):
        self.configure();m=self.mod;m.STATE.set_mode("Single");self.corrupt=True
        result=self.cap.execute()
        self.assertIn("strict preset/effective readback",result[1])
        self.assertIsNotNone(m.STATE.geometry_experiment)
        self.assertEqual(self.cap.execute()[0],"recoverable")
        self.assertEqual(len(self.mods),1)
        self.own.update(self.base)
        self.effective.update({k:self.base[k] for k in m.BED_KEYS[:3]})
        self.assertEqual(self.cap.execute()[0],"recoverable")
        self.assertIsNotNone(m.STATE.geometry_experiment)
        self.assertEqual(len(self.mods),1)

    # Verify revision mutually exclusive.
    def test_revision_mutually_exclusive(self):
        self.configure();m=self.mod;m.STATE.set_mode("Copy")
        self.assertEqual(m.ExperimentalRevision().execute()[0],"success")
        self.assertEqual(self.cap.execute()[0],"recoverable")
        self.assertEqual(m.ExperimentalRevision().execute()[0],"success")
        self.assertEqual(self.cap.execute()[0],"success")
        self.assertEqual(m.ExperimentalRevision().execute()[0],"recoverable")
        self.assertEqual(self.cap.execute()[0],"success")

    # Verify flattened baseline mismatch refused.
    def test_flattened_baseline_mismatch_refused(self):
        self.configure();self.mod.STATE.set_mode("Single")
        self.effective["extruder_printable_area"]="0x0"
        self.assertEqual(self.cap.execute()[0],"recoverable")
        self.assertEqual(self.mods,[])

    # Verify noop multi and wrong profile restore.
    def test_noop_multi_and_wrong_profile_restore(self):
        self.configure();m=self.mod
        self.assertEqual(self.cap.execute()[0],"recoverable")
        m.STATE.set_mode("Mirror")
        self.assertEqual(self.cap.execute()[0],"success")
        self.profile="Other M1D";m.STATE.set_profile(self.profile,7)
        self.assertEqual(self.cap.execute()[0],"recoverable")
        self.assertEqual(len(self.mods),1)


    # Verify single refresh failure latches.
    def test_single_refresh_failure_latches(self):
        self.configure();m=self.mod;m.STATE.set_mode("Single")
        self.fail_key="bed_exclude_area"
        self.assertEqual(self.cap.execute()[0],"recoverable")
        self.assertIsNotNone(m.STATE.geometry_experiment)
        self.assertIn("Mock transaction failed",m.STATE.geometry_experiment["error"])
        self.assertEqual(self.mods[0],("extruder_printable_area","#".join([m.FULL_BED]*7)))
        self.assertEqual(len(self.mods),2)
        self.assertEqual(self.native_ranges,self.base["extruder_printable_area"])

    # Verify single refresh with empty original exclusion.
    def test_single_refresh_with_empty_original_exclusion(self):
        self.configure();m=self.mod;m.STATE.set_mode("Single")
        self.base["bed_exclude_area"]=self.own["bed_exclude_area"]=self.effective["bed_exclude_area"]=""
        self.assertEqual(self.cap.execute()[0],"success")
        self.assertEqual(self.mods[-1],("bed_exclude_area",""))
        self.assertEqual(self.own["bed_exclude_area"],"")
        self.assertEqual(self.cap.execute()[0],"success")
        self.assertEqual(self.own,self.base)

    # Verify failed pulse removal blocks and preserves unknown state.
    def test_failed_pulse_removal_blocks_and_preserves_unknown_state(self):
        self.configure();m=self.mod;m.STATE.set_mode("Single")
        self.fail_key="bed_exclude_area";self.fail_value="0x0"
        self.assertEqual(self.cap.execute()[0],"recoverable")
        self.assertEqual(self.own["bed_exclude_area"],m.rect(178,360))
        self.assertIsNotNone(m.STATE.geometry_experiment)
        self.fail_key=None
        self.assertEqual(self.cap.execute()[0],"recoverable")
        self.assertEqual(len(self.mods),3)
        # Baseline configuration alone cannot prove the native refresh; keep
        # the export guard until the user discards and restarts.
        self.own.update(self.base)
        self.effective.update({k:self.base[k] for k in m.BED_KEYS[:3]})
        self.assertEqual(self.cap.execute()[0],"recoverable")
        self.assertIsNotNone(m.STATE.geometry_experiment)
