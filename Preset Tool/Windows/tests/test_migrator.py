# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from m1d_filament_migrator import *

# ============================================================
# MIGRATOR TEST
# ============================================================

class MigratorTest(unittest.TestCase):

    # Prepare isolated fixtures for each regression test.
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.sovol=self.root/"SovolSlicer"
        self.src=self.sovol/"user/default/filament"
        self.src.mkdir(parents=True)
        self.orca=self.root/"OrcaSlicer"
        self.account=self.orca/"user/default"
        self.bundle=self.account/"_local"/BUNDLE_ID
        self.machine=self.bundle/"machine"
        self.machine.mkdir(parents=True)
        self.process=self.bundle/"process"
        self.process.mkdir()
        self.printer="Sovol M1D 0.4 nozzle"
        self.canonical=f"_local/{BUNDLE_ID}/"+self.printer
        self.store(self.machine/(self.printer+".json"),{"name":self.printer,"printer_model":"Sovol M1D","printer_settings_id":self.printer,"nozzle_diameter":["0.4"]*7})
        for p in DATA["reference_bases"]["M1D PLA"]["compatible_prints"]:
            self.store(self.process/(p+".json"),{"name":p,"print_settings_id":p,"compatible_printers":[self.canonical]})
        self.out=self.root/"output"

    # Clean up the temporary regression fixtures.
    def tearDown(self):self.temp.cleanup()

    # Provide the store helper for the regression fixtures.
    def store(self,p,d):
        p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(d),encoding="utf-8")

    # Provide the user helper for the regression fixtures.
    def user(self,name,**kw):
        self.store(self.src/(name+".json"),{"name":name,"from":"User","version":"2.4.0.11","filament_settings_id":[name],**kw})

    # Provide the candidate helper for the regression fixtures.
    def candidate(self,name,source=None):
        cs,w=scan_candidates(source or self.sovol,[])
        return next(c for c in cs if c.record.name==name),cs,w

    # Return the currently selected destination printer.
    def target(self):return detect_targets(self.orca)[0]

    # Verify M1D pla fallback and export.
    def test_m1d_pla_fallback_and_export(self):
        self.user("Carson tuned PLA",inherits="M1D PLA",filament_flow_ratio=["0.91"],nozzle_temperature=["224"],pressure_advance=["0.052"],enable_pressure_advance=["1"])
        c,cs,w=self.candidate("Carson tuned PLA")
        self.assertEqual(c.status,"M1D")
        d,notes=convert(c,self.target(),set(),set())
        self.assertEqual(d["nozzle_temperature"],["224"]);self.assertEqual(d["pressure_advance"],["0.052"])
        self.assertEqual(d["filament_flow_ratio"],["0.91"]);self.assertEqual(d["inherits"],"")
        self.assertEqual(d["compatible_printers"],[])
        self.assertEqual(d["compatible_printers_condition"],FAMILY_CONDITION)
        self.assertEqual(d["compatible_prints"],[]);self.assertIn("Reference fallback used",str(notes))
        a,r,csvfile,summary=migrate(cs,{0},self.target(),self.out,w)
        with zipfile.ZipFile(a) as z:
            self.assertEqual(z.namelist(),["filament/Carson tuned PLA.json"]);self.assertIsNone(z.testzip())
            self.assertEqual(json.loads(z.read(z.namelist()[0]))["filament_flow_ratio"],["0.91"])
        self.assertIn("[CONVERTED] Carson tuned PLA",summary);self.assertTrue(r.exists() and csvfile.exists())

    # Verify installed system parent overrides reference.
    def test_installed_system_parent_overrides_reference(self):
        parent=DATA["reference_bases"]["M1D PLA"].copy();parent["nozzle_temperature"]=["229"]
        self.store(self.sovol/"system/Sovol/filament/M1D PLA.json",parent)
        self.user("Local calibrated PLA",inherits="M1D PLA",filament_flow_ratio=["0.95"])
        c,_,_=self.candidate("Local calibrated PLA")
        d,notes=convert(c,self.target(),set(),set())
        self.assertEqual(d["nozzle_temperature"],["229"]);self.assertFalse(any("Reference fallback used: M1D PLA " in x for x in notes))

    # Verify non M1D and missing parent.
    def test_non_m1d_and_missing_parent(self):
        self.user("Other PETG",inherits="Generic PETG @System",compatible_printers=["Sovol SV08 0.4 nozzle"])
        self.user("M1D missing",inherits="Does not exist")
        self.user("Generic PETG tuned",inherits="Generic PETG @System")
        cs,_=scan_candidates(self.sovol,[])
        self.assertEqual({c.record.name:c.status for c in cs},{"Generic PETG tuned":"REVIEW","M1D missing":"M1D","Other PETG":"OTHER"})
        c=next(c for c in cs if c.record.name=="M1D missing")
        with self.assertRaisesRegex(ValueError,"Missing parent"):convert(c,self.target(),set(),set())

    # Verify correct variant and old alias.
    def test_correct_variant_and_old_alias(self):
        self.user("M1D multi variant",inherits="M1D PLA",filament_extruder_variant=["Bowden Normal","Direct Drive Normal"],
                  nozzle_temperature=["200","239"],filament_flow_ratio=["1.03","0.92"],chamber_temperatures=["25"],filament_load_time=["8"])
        c,_,_=self.candidate("M1D multi variant")
        d,notes=convert(c,self.target(),set(),set())
        self.assertEqual(d["nozzle_temperature"],["239"]);self.assertEqual(d["filament_flow_ratio"],["0.92"])
        self.assertEqual(d["chamber_temperature"],["25"]);self.assertNotIn("filament_load_time",d)
        self.assertTrue(any("Legacy" in n for n in notes))

    # Verify ambiguous variant is rejected.
    def test_ambiguous_variant_is_rejected(self):
        self.user("M1D bad columns",inherits="M1D PLA",filament_extruder_variant=["Bowden Normal","Direct Drive High Flow"],
                  filament_flow_ratio=["1.03","0.92"])
        c,_,_=self.candidate("M1D bad columns")
        with self.assertRaisesRegex(ValueError,"standard-flow column"):convert(c,self.target(),set(),set())

    # Verify regular user printer inherits bundle.
    def test_regular_user_printer_inherits_bundle(self):
        self.store(self.account/"machine/M1D custom.json",{"name":"M1D custom","printer_settings_id":"M1D custom","inherits":self.canonical})
        targets=detect_targets(self.orca)
        t=next(t for t in targets if t.name=="M1D custom")
        self.user("M1D custom material",inherits="M1D PLA")
        c,_,_=self.candidate("M1D custom material")
        d,_=convert(c,t,set(),set())
        self.assertEqual(d["compatible_printers"],[])
        self.assertEqual(d["compatible_printers_condition"],FAMILY_CONDITION)
        self.assertEqual(d["compatible_prints"],[])

    # Verify conflict no overwrite and rename.
    def test_conflict_no_overwrite_and_rename(self):
        original=self.account/"filament/Calibrated.json"
        self.store(original,{"name":"Calibrated","filament_settings_id":["Calibrated"],"filament_id":"12345678"})
        before=original.read_bytes()
        self.user("Calibrated",inherits="M1D PETG")
        c,cs,w=self.candidate("Calibrated")
        a,_,_,summary=migrate(cs,{0},self.target(),self.out,w,install=True)
        self.assertIsNone(a);self.assertIn("already exists",summary);self.assertEqual(original.read_bytes(),before)
        a,_,_,summary=migrate(cs,{0},self.target(),self.out,w,rename=True,install=True)
        self.assertEqual(original.read_bytes(),before);self.assertIn("[INSTALLED] Calibrated",summary)
        self.assertTrue((self.account/"filament/base/Calibrated (Sovol).json").exists())

    # Verify process missing requires explicit relaxation.
    def test_process_missing_requires_explicit_relaxation(self):
        self.user("M1D constrained",inherits="M1D PLA",compatible_prints=["Sovol-only process"])
        c,_,_=self.candidate("M1D constrained")
        with self.assertRaisesRegex(ValueError,"No source-compatible"):convert(c,self.target(),set(),set(),all_processes=False)
        d,notes=convert(c,self.target(),set(),set(),all_processes=True)
        self.assertEqual(d["compatible_prints"],[])
        self.assertTrue(any("cleared" in x for x in notes))

    # Verify ZIP source and cycle.
    def test_zip_source_and_cycle(self):
        z=self.root/"source.orca_filaments"
        with zipfile.ZipFile(z,"w") as f:
            f.writestr("filament/Spool.json",json.dumps({"name":"Spool","from":"User","filament_settings_id":["Spool"],"inherits":"M1D PETG","filament_flow_ratio":["0.96"]}))
            f.writestr("bundle_structure.json",json.dumps({"bundle_id":"x"}))
        c,_,_=self.candidate("Spool",z)
        d,_=convert(c,self.target(),set(),set())
        self.assertEqual(d["filament_flow_ratio"],["0.96"])
        self.user("M1D cycle A",inherits="M1D cycle B");self.user("M1D cycle B",inherits="M1D cycle A")
        c,_,_=self.candidate("M1D cycle A")
        self.assertIn("cycle",c.chain_error)

    # Verify other nozzle and wrong target.
    def test_other_nozzle_and_wrong_target(self):
        self.user("M1D 0.6 stuff",inherits="M1D PLA",compatible_printers=["Sovol M1D 0.6 nozzle"])
        c,_,_=self.candidate("M1D 0.6 stuff")
        self.assertEqual(c.status,"OTHER")
        self.store(self.machine/"M1D 0.6 nozzle.json",{"name":"M1D 0.6 nozzle","printer_settings_id":"M1D 0.6 nozzle","nozzle_diameter":["0.6"]*7})
        self.assertEqual(len(detect_targets(self.orca)),1)

    # Verify native base paths and collisions.
    def test_native_base_paths_and_collisions(self):
        self.store(self.account/"machine/base/M1D Detached.json",{"name":"M1D Detached","printer_model":"Sovol M1D","printer_settings_id":"M1D Detached","nozzle_diameter":["0.4"]*7})
        old=self.account/"filament/base/Already calibrated.json"
        self.store(old,{"name":"Already calibrated","filament_settings_id":["Already calibrated"],"filament_id":"ABC12345","inherits":""})
        self.user("Already calibrated",inherits="M1D PETG")
        self.user("M1D brand new",inherits="M1D PETG")
        cs,w=scan_candidates(self.sovol,[])
        t=next(t for t in detect_targets(self.orca) if t.name=="M1D Detached")
        self.assertIn("already calibrated",t.existing_names)
        self.assertIn("ABC12345",t.existing_ids)
        original=old.read_bytes()
        z,r,table,summary=migrate(cs,set(range(len(cs))),t,self.out,w,install=True)
        self.assertEqual(old.read_bytes(),original)
        self.assertIn("[SKIPPED] Already calibrated",summary)
        self.assertIn("[INSTALLED] M1D brand new",summary)
        self.assertTrue((self.account/"filament/base/M1D brand new.json").exists())
        self.assertFalse((self.account/"filament/M1D brand new.json").exists())

    # Verify source user parent chain unique ids.
    def test_source_user_parent_chain_unique_ids(self):
        self.user("M1D base custom",inherits="M1D PLA",nozzle_temperature=["226"])
        self.user("M1D child",inherits="M1D base custom",filament_flow_ratio=["0.87"])
        cs,w=scan_candidates(self.sovol,[])
        a,_,_,summary=migrate(cs,{0,1},self.target(),self.out,w)
        with zipfile.ZipFile(a) as z:
            ds=[json.loads(z.read(x)) for x in z.namelist()]
        self.assertEqual(len({x["filament_id"] for x in ds}),2)
        child=next(d for d in ds if d["name"]=="M1D child")
        self.assertEqual(child["nozzle_temperature"],["226"]);self.assertEqual(child["filament_flow_ratio"],["0.87"])

    # Verify family condition and at names.
    def test_family_condition_and_at_names(self):
        self.user("Carson PLA @Sovol M1D",inherits="M1D PLA",filament_flow_ratio=["0.92"])
        c,_,_=self.candidate("Carson PLA @Sovol M1D")
        d,notes=convert(c,self.target(),set(),set())
        self.assertEqual(d["name"],"Carson PLA - Sovol M1D")
        self.assertNotIn("@",d["name"])
        self.assertEqual(d["compatible_printers"],[])
        self.assertIn('printer_model == "Sovol M1D"',FAMILY_CONDITION)
        self.assertIn("num_extruders == 7",FAMILY_CONDITION)
        for i in range(7):self.assertIn(f"nozzle_diameter[{i}] == 0.4",FAMILY_CONDITION)
        # Filter requires all seven nozzles; names do not affect model identity.
        self.store(self.account/"machine/base/Renamed printer.json",{"name":"Renamed printer","printer_model":"Sovol M1D","nozzle_diameter":["0.4"]*7})
        self.store(self.account/"machine/base/Incorrect mixed size.json",{"name":"Incorrect mixed size","printer_model":"Sovol M1D","nozzle_diameter":["0.4"]*6+["0.6"]})
        self.store(self.account/"machine/base/Fake M1D.json",{"name":"Fake M1D","printer_model":"Another printer","nozzle_diameter":["0.4"]*7})
        names=[t.name for t in detect_targets(self.orca)]
        self.assertIn("Renamed printer",names)
        self.assertNotIn("Incorrect mixed size",names)
        self.assertNotIn("Fake M1D",names)

    # Verify repair user and bundle preserves calibration and backups.
    def test_repair_user_and_bundle_preserves_calibration_and_backups(self):
        local=self.account/"filament/base/Calibrated.json"
        bundle=self.bundle/"filament/M1D PLA @0.20mm.json"
        unrelated=self.account/"filament/base/Other.json"
        mixed=self.account/"filament/base/M1D mixed.json"
        subscriber=self.account/"_subscribed/another/filament/Other M1D.json"
        parent=self.account/"filament/Child.json"
        cfg={"from":"User","inherits":"","filament_settings_id":["Calibrated"],"name":"Calibrated","filament_id":"PH123456","version":"2.5.4.0","compatible_printers":[self.canonical],"compatible_prints":["Old"],"filament_flow_ratio":["0.89"],"nozzle_temperature":["224"],"pressure_advance":["0.035"]}
        self.store(local,cfg);self.store(bundle,{**cfg,"from":"Bundle","name":bundle.stem});self.store(unrelated,{**cfg,"compatible_printers":["SV08"]})
        self.store(mixed,{**cfg,"compatible_printers":[self.canonical,"Other printer"]})
        self.store(subscriber,cfg)
        self.store(parent,{"from":"User","inherits":"Calibrated","filament_flow_ratio":["0.87"]})
        local.with_suffix(".info").write_bytes(b"sidecar")
        before=local.read_bytes();unrelated_before=unrelated.read_bytes();mixed_before=mixed.read_bytes();subscriber_before=subscriber.read_bytes()
        plan=plan_repairs(self.account,detect_targets(self.orca))
        self.assertEqual(local.read_bytes(),before)
        self.assertTrue(any(i.path==local and i.action=="UPDATE" for i in plan))
        self.assertTrue(any(i.path==bundle and i.action=="UPDATE" for i in plan))
        self.assertTrue(any(i.path==mixed and i.action=="SKIP" for i in plan))
        self.assertFalse(any(i.path==subscriber for i in plan))
        report,summary=apply_repairs(self.account,plan,self.out)
        repaired=json.loads(local.read_bytes())
        expected={**cfg,**family_fields()}
        self.assertEqual(repaired,expected)
        self.assertEqual(local.with_suffix(".info").read_bytes(),b"sidecar")
        backup=next(self.out.glob("M1D_Repair_Backup_*"))
        self.assertEqual((backup/local.relative_to(self.account)).read_bytes(),before)
        self.assertEqual((backup/local.relative_to(self.account)).with_suffix(".info").read_bytes(),b"sidecar")
        self.assertEqual(unrelated.read_bytes(),unrelated_before);self.assertEqual(mixed.read_bytes(),mixed_before)
        self.assertEqual(subscriber.read_bytes(),subscriber_before)
        self.assertEqual(json.loads(bundle.read_bytes())["compatible_printers_condition"],FAMILY_CONDITION)
        self.assertEqual(json.loads(parent.read_bytes())["filament_flow_ratio"],["0.87"])
        self.assertIn("[REPAIRED] process:",summary)
        self.assertTrue(report.exists())
        self.assertFalse(any(i.action in ("UPDATE","COPY") for i in plan_repairs(self.account,detect_targets(self.orca))))

    # Verify repair at root creates copy without changing original.
    def test_repair_at_root_creates_copy_without_changing_original(self):
        old=self.account/"filament/base/My PLA @Sovol M1D 0.4 nozzle.json"
        self.store(old,{"name":old.stem,"from":"User","inherits":"","filament_settings_id":[old.stem],"filament_id":"PHAAA111","compatible_printers":[self.canonical],"compatible_prints":["Old"],"filament_flow_ratio":["0.91"]})
        before=old.read_bytes()
        plan=plan_repairs(self.account,detect_targets(self.orca))
        r=next(i for i in plan if i.path==old)
        self.assertEqual(r.action,"COPY")
        self.assertNotIn("@",r.destination.stem)
        apply_repairs(self.account,plan,self.out)
        self.assertEqual(old.read_bytes(),before)
        new=json.loads(r.destination.read_bytes())
        self.assertEqual(new["filament_flow_ratio"],["0.91"])
        self.assertNotEqual(new["filament_id"],"PHAAA111")
        self.assertEqual(new["compatible_printers_condition"],FAMILY_CONDITION)
        self.assertFalse(any(i.action=="COPY" for i in plan_repairs(self.account,detect_targets(self.orca))))

    # Verify repair refuses changed file before any write.
    def test_repair_refuses_changed_file_before_any_write(self):
        path=self.account/"filament/base/M1D custom.json"
        self.store(path,{"name":"M1D custom","compatible_printers":[self.canonical]})
        plan=plan_repairs(self.account,detect_targets(self.orca))
        first_process=next(i for i in plan if i.category=="process")
        before=first_process.path.read_bytes()
        path.write_text('{"changed":true}')
        with self.assertRaisesRegex(ValueError,"changed since preview"):
            apply_repairs(self.account,plan,self.out)
        self.assertEqual(first_process.path.read_bytes(),before)
        self.assertEqual(path.read_text(),'{"changed":true}')

    # Verify repair resolves system parent and preserves inheritance.
    def test_repair_resolves_system_parent_and_preserves_inheritance(self):
        base=self.orca/"system/Sovol/filament/M1D PETG Base.json"
        child=self.account/"filament/M1D PETG FROM TIM.json"
        parent={"type":"filament","name":"M1D PETG Base","from":"system","compatible_printers":[self.canonical],"nozzle_temperature":["240"],"filament_flow_ratio":["1.0"]}
        custom={"name":"M1D PETG FROM TIM","from":"User","inherits":"M1D PETG Base","nozzle_temperature":["237"],"filament_flow_ratio":["0.91"],"pressure_advance":["0.045"],"version":"2.5.4.0"}
        self.store(base,parent);self.store(child,custom)
        old=base.read_bytes()
        plan=plan_repairs(self.account,detect_targets(self.orca))
        item=next(i for i in plan if i.path==child)
        self.assertEqual(item.action,"UPDATE");self.assertIn("M1D PETG Base",item.reason);self.assertFalse(item.manual_allowed)
        apply_repairs(self.account,plan,self.out)
        self.assertEqual(json.loads(child.read_bytes()),{**custom,**family_fields()})
        self.assertEqual(base.read_bytes(),old)
        self.assertFalse(any(i.path==base for i in plan))

    # Verify manual 3mf missing parent and generic preserves every other setting.
    def test_manual_3mf_missing_parent_and_generic_preserves_every_other_setting(self):
        path=self.account/"filament/M1D PETG FROM TIM.json"
        generic=self.account/"filament/Generic PETG tuned.json"
        system=self.orca/"system/OrcaFilamentLibrary/filament/Generic PETG @System.json"
        custom={"name":path.stem,"from":"User","inherits":"Sovol PETG old parent","filament_settings_id":[path.stem],
            "filament_flow_ratio":["0.89"],"pressure_advance":["0.043"],"nozzle_temperature":["234"],
            "filament_start_gcode":["; calibration"],"version":"2.5.4.0","filament_id":"PH123456"}
        self.store(path,custom)
        self.store(system,{"name":"Generic PETG @System","type":"filament","from":"system","compatible_printers":[],"compatible_printers_condition":""})
        self.store(generic,{**custom,"name":generic.stem,"inherits":"Generic PETG @System"})
        before=generic.read_bytes()
        ts=detect_targets(self.orca)
        plan=plan_repairs(self.account,ts)
        selected=next(i for i in plan if i.path==path);self.assertEqual(selected.action,"SKIP");self.assertTrue(selected.manual_allowed)
        cand=next(i for i in plan if i.path==generic);self.assertEqual(cand.action,"SKIP");self.assertTrue(cand.manual_allowed)
        self.assertIn("Generic PETG @System",cand.reason)
        self.assertIn("not found",selected.reason)
        plan=plan_repairs(self.account,ts,manual_paths=[path])
        selected=next(i for i in plan if i.path==path);self.assertEqual(selected.action,"UPDATE");self.assertTrue(selected.manual_selected)
        self.assertTrue(any(i.path==generic and i.action=="SKIP" for i in plan))
        _,summary=apply_repairs(self.account,plan,self.out)
        self.assertEqual(json.loads(path.read_bytes()),{**custom,**family_fields()})
        self.assertEqual(generic.read_bytes(),before)
        self.assertIn("MANUAL SELECTION; parent preserved",summary)
        self.assertEqual(json.loads(path.read_bytes())["inherits"],"Sovol PETG old parent")

    # Verify system parent generic fallback and explicit folder.
    def test_system_parent_generic_fallback_and_explicit_folder(self):
        extra=self.root/"OrcaInstall"/"resources"/"profiles"
        base=extra/"OrcaFilamentLibrary/filament/Generic PETG @System.json"
        self.store(base,{"name":"Generic PETG @System","type":"filament","from":"system","compatible_printers":[self.canonical]})
        child=self.account/"filament/Imported PETG.json"
        self.store(child,{"from":"User","name":child.stem,"inherits":"Sovol_Generic PETG @Old M1D","filament_flow_ratio":["0.94"]})
        plan=plan_repairs(self.account,detect_targets(self.orca),[extra])
        item=next(i for i in plan if i.path==child)
        self.assertEqual(item.action,"UPDATE")
        self.assertIn("Generic PETG @System",item.reason)
        self.assertEqual(item.updated["inherits"],"Sovol_Generic PETG @Old M1D")
        self.assertFalse(any(i.path==base for i in plan))

    # Verify repair ambiguous system parent not guessed.
    def test_repair_ambiguous_system_parent_not_guessed(self):
        for i in (1,2):
            self.store(self.orca/f"system/Vendor{i}/filament/Duplicate.json",{"name":"Duplicate","type":"filament","from":"system","compatible_printers":[self.canonical] if i==1 else ["Other"]})
        child=self.account/"filament/Ambiguous.json"
        self.store(child,{"name":child.stem,"from":"User","inherits":"Duplicate"})
        plan=plan_repairs(self.account,detect_targets(self.orca))
        item=next(i for i in plan if i.path==child)
        self.assertEqual(item.action,"SKIP");self.assertTrue(item.manual_allowed);self.assertIn("Ambiguous parent",item.reason)

    # Verify explicit unrestricted child is not automatically restricted.
    def test_explicit_unrestricted_child_is_not_automatically_restricted(self):
        base=self.account/"filament/base/M1D parent.json"
        child=self.account/"filament/Unrestricted child.json"
        self.store(base,{"name":base.stem,"inherits":"","compatible_printers":[self.canonical]})
        self.store(child,{"name":child.stem,"inherits":base.stem,"compatible_printers":[],"compatible_printers_condition":""})
        plan=plan_repairs(self.account,detect_targets(self.orca))
        item=next(i for i in plan if i.path==child)
        self.assertEqual(item.action,"SKIP");self.assertTrue(item.manual_allowed)

    # Verify manual repair cannot select system or subscribed profiles.
    def test_manual_repair_cannot_select_system_or_subscribed_profiles(self):
        system=self.orca/"system/Other/filament/Other.json"
        subscribed=self.account/"_subscribed/other/filament/Other.json"
        for path in (system,subscribed):
            self.store(path,{"name":"Other","type":"filament","from":"User","compatible_printers":["Other"]})
            with self.assertRaisesRegex(ValueError,"Manual selection is no longer eligible"):
                plan_repairs(self.account,detect_targets(self.orca),manual_paths=[path])

    # Verify gui auto selects account not just number of printer presets.
    def test_gui_auto_selects_account_not_just_number_of_printer_presets(self):
        self.store(self.account/"machine/base/My M1D.json",{"name":"My M1D","printer_model":"Sovol M1D","nozzle_diameter":["0.4"]*7})
        targets=detect_targets(self.orca)
        self.assertEqual(len(targets),2)
        idx=gui_default_target(targets)
        self.assertIsNotNone(idx)
        self.assertEqual(targets[idx].name,self.canonical)
        self.store(self.orca/"user/another/machine/M1D.json",{"name":"M1D","printer_model":"Sovol M1D","nozzle_diameter":["0.4"]*7})
        self.assertIsNone(gui_default_target(detect_targets(self.orca)))
        self.assertIsNone(gui_default_target([]))

    # Verify gui selection keeps unverified and invalid filaments separate.
    def test_gui_selection_keeps_unverified_and_invalid_filaments_separate(self):
        self.user("M1D PLA custom",inherits="M1D PLA")
        self.user("Unspecified PETG",inherits="Generic PETG @System")
        self.user("M1D orphan",inherits="No Such Material")
        self.user("Other printer",inherits="Generic PLA @System",compatible_printers=["Sovol SV08"])
        cs,_=scan_candidates(self.sovol,[])
        got={c.record.name:(gui_candidate_selectable(c),gui_candidate_status(c)) for c in cs}
        self.assertEqual(got["M1D PLA custom"],(True,"Ready"))
        self.assertEqual(got["Unspecified PETG"],(True,"Review"))
        self.assertEqual(got["M1D orphan"],(False,"Needs parent"))
        self.assertEqual(got["Other printer"],(False,"Other printer"))

if __name__=="__main__":unittest.main(verbosity=2)
