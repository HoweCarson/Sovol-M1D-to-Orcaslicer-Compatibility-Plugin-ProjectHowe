#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Sovol M1D -> OrcaSlicer 2.5.4: local, non-destructive filament migration."""
from __future__ import annotations
import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import os
import re
import subprocess
import struct
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

HERE = Path(__file__).resolve().parent
DATA = json.loads((HERE / "compatibility_254.json").read_text(encoding="utf-8"))
ALLOWED = set(DATA["allowed"])
VECTORS = set(DATA["vector"])
VARIANTS = set(DATA["variant"])
VERSION = DATA["target_version"]
STANDARD = "Direct Drive Standard"
APP_VERSION = "1.0.6"
BUNDLE_ID = "Project-Howe-Sovol-M1D-04-v1"
MODEL = "Sovol M1D"
FAMILY_CONDITION = ('printer_model == "Sovol M1D" and num_extruders == 7 and ' +
                    ' and '.join(f"nozzle_diameter[{i}] == 0.4" for i in range(7)))

# ============================================================
# PRESET COMPATIBILITY AND VALUE HELPERS
# ============================================================

# Build M1D-family compatibility fields for a migrated preset.
def family_fields(category="filament", all_processes=True):
    fields = {"compatible_printers": [], "compatible_printers_condition": FAMILY_CONDITION}
    if category == "filament" and all_processes:
        fields.update(compatible_prints=[], compatible_prints_condition="")
    return fields

MAX_JSON = 4 * 1024 * 1024
META = {"name", "type", "from", "version", "setting_id", "filament_id", "instantiation",
        "description", "renamed_from", "filament_settings_id", "inherits", "different_settings_to_system",
        "base_id", "user_id", "sync_info", "updated_time", "is_custom", "url"}
LEGACY = {"chamber_temperatures": "chamber_temperature", "cooling": "slow_down_for_layer_cooling",
          "bridge_fan_speed": "overhang_fan_speed", "filament_colour": "default_filament_colour"}
RETIRED = {"filament_load_time", "filament_unload_time", "filament_scarf_seam_type",
           "filament_scarf_height", "filament_scarf_length", "filament_scarf_gap"}
BAD_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1,10)), *(f"LPT{i}" for i in range(1,10))}
BUNDLE_MARKERS = {"_local", "_subscribed"}
ARCHIVE_EXT = {".zip", ".orca_filament", ".orca_filaments", ".orca_printer", ".orca_bundle"}

# Decode and validate a bounded JSON preset object.
def read_json(payload: bytes) -> dict:
    if len(payload) > MAX_JSON: raise ValueError("JSON larger than 4 MiB")
    d = json.loads(payload.decode("utf-8-sig"))
    if not isinstance(d, dict): raise ValueError("JSON isn't an object")
    return d

# Normalize a setting value to a list.
def as_list(v: Any) -> list:
    return v if isinstance(v, list) else ([v] if v not in (None, "") else [])

# Serialize a supported preset scalar value.
def s(v: Any) -> str:
    if isinstance(v, bool): return "1" if v else "0"
    if isinstance(v, (str, int, float)): return str(v)
    raise ValueError(f"Unsupported setting value type {type(v).__name__}")

# Return the first setting value or a fallback.
def first(v: Any, default=""):
    a = as_list(v)
    return a[0] if a else default

# Remove known bundle prefixes from a preset name.
def bare(name: str) -> str:
    bits = str(name).replace("\\", "/").split("/")
    if len(bits) >= 3 and bits[0] in BUNDLE_MARKERS:
        return "/".join(bits[2:])
    return str(name)

# Check for an explicit M1D identifier in a value.
def m1d(v: Any) -> bool:
    return bool(re.search(r"(?i)(?<![a-z0-9])m1d(?![a-z0-9])", str(v)))

# Extract an explicitly named nozzle size.
def explicit_nozzle(name: str) -> str:
    match = re.search(r"(?i)\b(0\.[2468])\s*(?:mm\s*)?nozzle\b", str(name))
    return match.group(1) if match else ""

# Resolve the display name from preset metadata.
def preset_name(d: dict, fallback: str) -> str:
    return str(d.get("name") or first(d.get("filament_settings_id")) or d.get("printer_settings_id")
               or d.get("print_settings_id") or fallback)

# Resolve a bundled preset's canonical identifier.
def canonical(name: str, path: Path, root: Path) -> str:
    # Orca 2.5.4 local/subscribed bundle canonical names retain the on-disk bundle ID.
    try: parts = path.relative_to(root).parts
    except ValueError: parts = path.parts
    for i, part in enumerate(parts[:-1]):
        if part in BUNDLE_MARKERS and i+1 < len(parts)-1:
            return f"{part}/{parts[i+1]}/{bare(name)}"
    return bare(name)

# Check whether a record represents a filament preset.
def is_filament(d: dict, parts: tuple[str, ...]) -> bool:
    kind = str(d.get("type", "")).casefold()
    if kind and kind != "filament": return False
    if "printer_settings_id" in d or "print_settings_id" in d: return False
    return kind == "filament" or "filament_settings_id" in d or (
        "filament" in [x.casefold() for x in parts] and bool(d.get("name")) and
        any(k in d for k in ("inherits", "filament_type", "nozzle_temperature", "filament_flow_ratio")))
    
# ============================================================
# PRESET AND DESTINATION RECORDS
# ============================================================

@dataclass
class Record:
    name: str
    data: dict
    location: str
    scope: str
    kind: str

    # Return the normalized lookup key for this preset.
    def key(self): return self.name.casefold()

@dataclass
class Candidate:
    record: Record
    status: str
    reason: str
    chain: list[Record] = field(default_factory=list)
    chain_error: str = ""

@dataclass
class Target:
    name: str
    account: Path
    file: Path
    data: dict
    parents: list[str]
    nozzle: str
    process_map: dict[str, list[str]]
    existing_names: set[str]
    existing_ids: set[str]
    native: bool = False

    # Format the destination printer and account label.
    def label(self):
        return f"{self.name}{' (native)' if self.native else ''}  —  account: {self.account.name}"

# ============================================================
# SOURCE PRESET DISCOVERY
# ============================================================

# Read JSON records from supported files and archives without extraction.
def records_from(path: Path, kind: str, warnings: list[str]) -> list[Record]:
    """Read JSON without extracting any archives; never follow directory symlinks."""
    ret=[]
    if path.is_file():
        if path.suffix.lower() in ARCHIVE_EXT or zipfile.is_zipfile(path):
            try:
                with zipfile.ZipFile(path) as z:
                    for zi in z.infolist():
                        q=PurePosixPath(zi.filename.replace("\\", "/"))
                        if zi.is_dir() or q.suffix.lower() != ".json": continue
                        if zi.file_size > MAX_JSON:
                            warnings.append(f"Skipped oversized archive member: {q}"); continue
                        try:
                            d=read_json(z.read(zi))
                            if is_filament(d,q.parts):
                                ret.append(Record(preset_name(d,q.stem),d,f"{path}!{q}",str(path),kind))
                        except (ValueError, OSError, UnicodeError, RuntimeError) as e:
                            warnings.append(f"Could not read {path.name}!{q}: {e}")
            except (OSError,zipfile.BadZipFile) as e:
                warnings.append(f"Cannot read archive {path}: {e}")
        elif path.suffix.lower()==".json":
            try:
                d=read_json(path.read_bytes())
                if is_filament(d,path.parts):
                    ret.append(Record(preset_name(d,path.stem),d,str(path),str(path.parent),kind))
            except (ValueError,OSError,UnicodeError) as e: warnings.append(f"Could not read {path}: {e}")
        else: warnings.append(f"Unsupported source file: {path}")
        return ret
    if not path.is_dir():
        warnings.append(f"Folder not found: {path}");return ret
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:]=sorted(x for x in dirs if x.casefold() not in {"cache","log","logs","temp","tmp","backup","backups","plugins"} and not (Path(root)/x).is_symlink())
        for f in sorted(files):
            if not f.lower().endswith(".json"):continue
            p=Path(root)/f
            if p.is_symlink(): continue
            # Scope different user accounts separately. Exact same directory is also an inheritance hint.
            if "user" in p.parts:
                idx=max(i for i,x in enumerate(p.parts) if x.casefold()=="user")
                scope=str(Path(*p.parts[:idx+2])) if idx+2<=len(p.parts) else str(p.parent)
            else:
                scope=str(p.parent)
            try:
                if p.stat().st_size > MAX_JSON:
                    warnings.append(f"Skipped oversized JSON: {p}");continue
                d=read_json(p.read_bytes())
                if is_filament(d,p.parts):
                    ret.append(Record(preset_name(d,p.stem),d,str(p),scope,kind))
            except (ValueError,OSError,UnicodeError) as e:
                # Avoid noisy errors from unrelated config JSONs.
                if "filament" in [x.casefold() for x in p.parts]:
                    warnings.append(f"Could not read {p}: {e}")
    return ret

# Locate the likely SovolSlicer configuration directory.
def source_auto() -> str:
    for env in ("APPDATA","LOCALAPPDATA"):
        base=Path(os.environ.get(env,"")) if os.environ.get(env) else None
        if not base or not base.is_dir():continue
        for name in ("SovolSlicer","Sovol Slicer","Sovol-OrcaSlicer","SovolOrcaSlicer"):
            p=base/name
            if (p/"user").is_dir():return str(p)
        try:
            for p in sorted(base.iterdir()):
                if p.is_dir() and "sovol" in p.name.casefold() and "slic" in p.name.casefold() and (p/"user").is_dir():
                    return str(p)
        except OSError:pass
    return ""

# Locate the likely OrcaSlicer configuration directory.
def orca_auto() -> str:
    if os.environ.get("APPDATA"):
        return str(Path(os.environ["APPDATA"])/"OrcaSlicer")
    return str(Path.home()/".config"/"OrcaSlicer")

# Collect user and system presets from the selected source.
def discover_source(source: Path, extra: list[Path]) -> tuple[list[Record],list[Record],list[str]]:
    warnings=[]
    base=source/"user" if source.is_dir() and (source/"user").is_dir() else source
    raw=records_from(base,"user",warnings)
    users=[r for r in raw if str(r.data.get("from","")).casefold() != "system" and str(r.data.get("instantiation","")).casefold()!="false" and not r.name.startswith("fdm_")]
    system=[Record(r.name,r.data,r.location,r.scope,"system") for r in raw if r not in users]
    roots=[]
    if source.is_dir():
        for ancestor in [source,*list(source.parents)[:3]]:
            for sub in ("system","resources/profiles"):
                p=ancestor/sub
                if p.is_dir() and p not in roots:roots.append(p)
    for p in extra:
        if p not in roots:roots.append(p)
    for p in roots:
        system.extend(records_from(p,"system",warnings))
    # Deduplicate scanned file locations, not profile names (names may be ambiguous).
    dedup=lambda rs:list({r.location:r for r in rs}.values())
    return dedup(users),dedup(system),warnings

# Load the included reference filament records.
def reference_records() -> list[Record]:
    return [Record(name,d,f"Included reference: {name}","reference","reference")
            for name,d in DATA["reference_bases"].items()]

# ============================================================
# PRESET PARENT RESOLUTION
# ============================================================

class Resolver:

    # Index available presets and aliases for parent resolution.
    def __init__(self,users,system):
        self.index={}
        for r in [*users,*system,*reference_records()]:
            self.index.setdefault(r.key(),[]).append(r)
        self.aliases={}
        for group in self.index.values():
            for r in group:
                for old in as_list(r.data.get("renamed_from")):
                    for token in str(old).split(";"):
                        if token:self.aliases.setdefault(token.casefold(),[]).append(r)

    # Resolve a parent preset without selecting an ambiguous match.
    def lookup(self,parent: str,child:Record) -> Record:
        key=bare(parent).casefold()
        choices=[r for r in self.index.get(key,[]) if r.location!=child.location]
        if not choices:choices=[r for r in self.aliases.get(key,[]) if r.location!=child.location]
        groups=[[r for r in choices if r.kind=="user" and r.scope==child.scope],
                [r for r in choices if r.kind=="user" and child.kind=="user"],
                [r for r in choices if r.kind=="system"],
                [r for r in choices if r.kind=="reference"]]
        # Never resolve a system base's parent to an unrelated user's same-named preset.
        if child.kind!="user": groups=groups[2:]
        for g in groups:
            if g:
                hashes={json.dumps(r.data,sort_keys=True,ensure_ascii=False) for r in g}
                if len(hashes)>1:
                    raise ValueError(f"Ambiguous parent '{parent}': {', '.join(r.location for r in g[:3])}")
                return g[0]
        raise ValueError(f"Missing parent '{parent}'; select the Sovol system profiles folder or export its parent too.")

    # Follow preset inheritance while guarding against cycles.
    def chain(self,record:Record):
        chain=[]
        visited=set()
        cur=record
        while True:
            if cur.location in visited: raise ValueError(f"Inheritance cycle at '{cur.name}'")
            if len(chain)>60: raise ValueError("Inheritance depth exceeds 60")
            visited.add(cur.location);chain.append(cur)
            if cur.data.get("includes"): raise ValueError(f"Preset '{cur.name}' uses unsupported includes; export a full preset.")
            parent=cur.data.get("inherits")
            if not parent:break
            if not isinstance(parent,str):raise ValueError(f"Invalid inherits in '{cur.name}'")
            cur=self.lookup(parent,cur)
        return chain[::-1]

# ============================================================
# FILAMENT CLASSIFICATION
# ============================================================

# Classify a filament candidate by its known M1D association.
def classify(r:Record,chain:list[Record],err:str) -> tuple[str,str]:
    for node in reversed(chain or [r]):
        prs=as_list(node.data.get("compatible_printers"))
        if prs:
            related=[str(x) for x in prs if m1d(x)]
            if not related:return "OTHER","Explicitly compatible with a non-M1D printer"
            if all(explicit_nozzle(x) and explicit_nozzle(x)!="0.4" for x in related):
                return "OTHER","M1D profiles explicitly limited to a different nozzle size"
            return "M1D","M1D listed in printer compatibility"
        condition=str(node.data.get("compatible_printers_condition",""))
        if m1d(condition) and "!=" not in condition and not re.search(r"(?i)\bnot\b",condition):
            return "M1D","M1D printer compatibility expression"
        if m1d(node.name) or m1d(node.data.get("inherits","")):
            if "nozzle" in node.name.casefold() and explicit_nozzle(node.name) not in ("","0.4"):
                return "OTHER","Preset name indicates a different M1D nozzle size"
            return "M1D","M1D preset name or parent"
    return "REVIEW","No explicit M1D association; manually select only if intended for this printer"

# Discover and classify filament presets for migration.
def scan_candidates(source,extra):
    users,system,warnings=discover_source(source,extra)
    resolver=Resolver(users,system)
    out=[]
    for r in sorted(users,key=lambda x:(x.name.casefold(),x.location)):
        try: chain=resolver.chain(r);error=""
        except ValueError as e: chain=[];error=str(e)
        status,reason=classify(r,chain,error)
        out.append(Candidate(r,status,reason,chain,error))
    return out,warnings

# ============================================================
# TARGET ACCOUNT AND PRINTER DISCOVERY
# ============================================================

# List the selectable OrcaSlicer account directories.
def account_folders(path:Path)->list[Path]:
    if (path/"user").is_dir():return sorted(p for p in (path/"user").iterdir() if p.is_dir() and not p.name.startswith("_"))
    if path.name.casefold()=="user":return sorted(p for p in path.iterdir() if p.is_dir() and not p.name.startswith("_"))
    # Accept a specific Orca user account folder.
    if path.is_dir() and path.parent.name.casefold()=="user":return [path]
    if path.is_dir() and ((path/"machine").is_dir() or (path/"printer").is_dir() or (path/"_local").is_dir()):
        return [path]
    return []

# Read account preset paths for the requested category.
def account_jsons(account:Path,category:str):
    accepted={"machine","printer"} if category=="machine" else {category}
    for p in sorted(account.rglob("*.json")):
        parent_name=p.parent.name.casefold()
        root_dir=(parent_name=="base" and p.parent.parent.name.casefold() in accepted)
        if p.is_symlink() or (parent_name not in accepted and not root_dir):continue
        if any(x.casefold() in {"cache","temp","backup","backups"} for x in p.relative_to(account).parts):continue
        try:
            if p.stat().st_size <= MAX_JSON:
                d=read_json(p.read_bytes())
                # The 2.5.4 user-preset loader uses the JSON filename's stem as its identity.
                yield p,d,canonical(p.stem,p,account)
        except (ValueError,OSError,UnicodeError):continue

# Read the installed Sovol vendor OPC for the selected account.
def native_system_cache(account:Path):
    """Read the *installed* Sovol vendor OPC, never the user preset/bundle directories."""
    cache=account.parent.parent/"system"/"Sovol.opc"
    if account.parent.name.casefold()!="user" or not cache.is_file() or cache.is_symlink():return None
    try:
        from opc_codec import Cache
        if cache.stat().st_size>32*1024*1024:return None
        data=Cache(cache.read_bytes())
        if data.name!="Sovol" or data.errors:return None
        if not any(m.id==MODEL and "0.4" in m.variants for v in data.vendors if v.key=="Sovol" for m in v.models):return None
        return cache,data
    except (ValueError,OSError,UnicodeError,ImportError,IndexError,AssertionError,struct.error):
        return None

# Convert a native OPC entry into preset metadata.
def opc_entry_data(e):
    return {**e.values,"name":e.name,"inherits":e.inherits,"from":"system","instantiation":e.instantiation,
            "filament_id":e.filament_id,"renamed_from":e.renamed_from}

# Discover compatible M1D printer targets and their process presets.
def detect_targets(orca:Path)->list[Target]:
    out=[]
    for account in account_folders(orca):
        machines=list(account_jsons(account,"machine"))
        processes=list(account_jsons(account,"process"))
        f=list(account_jsons(account,"filament"))
        native=native_system_cache(account)
        native_file=None
        if native:
            native_file,cache=native
            # Source-form entries in our native release are flattened, not inherited.
            # Other factory machines are not added as selectable M1D destinations.
            native_machines=[(native_file,opc_entry_data(e),e.name) for e in cache.groups["machine"]
                if e.instantiation=="true" and e.values.get("printer_model")==MODEL]
            if native_machines:
                local_names={n.casefold() for _,_,n in machines}
                machines.extend(x for x in native_machines if x[2].casefold() not in local_names)
                processes.extend((native_file,opc_entry_data(e),e.name) for e in cache.groups["process"] if e.instantiation=="true")
                f.extend((native_file,opc_entry_data(e),e.name) for e in cache.groups["filament"] if e.instantiation=="true")
        by_name={n.casefold():d for _,d,n in machines}
        names={n.casefold() for _,_,n in f if not n.startswith(("_local/","_subscribed/"))}
        ids={str(d.get("filament_id","")) for _,d,_ in f if d.get("filament_id")}
        for p,d,name in machines:
            chain=[name];curr=d;nozzles=as_list(d.get("nozzle_diameter"));model=d.get("printer_model","")
            for _ in range(30):
                parent=curr.get("inherits")
                if not parent or str(parent) in chain:break
                chain.append(str(parent));curr=by_name.get(str(parent).casefold(),{})
                if not curr:break
                if not nozzles:nozzles=as_list(curr.get("nozzle_diameter"))
                if not model:model=curr.get("printer_model","")
            # Conditions match the effective model identifier, not the display name.
            if model != MODEL:continue
            # The available, validated base profiles are for seven 0.4-mm tools.
            if len(nozzles)!=7: continue
            try:
                if any(abs(float(x)-0.4)>0.00001 for x in nozzles):continue
            except (TypeError,ValueError):continue
            allowed={n.casefold() for n in chain}
            pm={}
            for _,pd,pn in processes:
                ca=as_list(pd.get("compatible_printers"))
                if ca and not any(str(x).casefold() in allowed or bare(x).casefold()==bare(name).casefold() for x in ca):
                    continue
                pm.setdefault(bare(pn).casefold(),[]).append(pn)
            out.append(Target(name,account,p,d,chain[1:],"0.4",pm,names.copy(),ids.copy(),p==native_file))
    return sorted(out,key=lambda t:(t.account.name.casefold(),t.name.casefold()))

# ============================================================
# PRESET CONVERSION AND PROCESS MATCHING
# ============================================================

# Normalize a process variant name for comparison.
def variant_token(v:str)->str:
    return re.sub(r"[^a-z]","",v.casefold().replace("normal","standard"))

# Translate supported source layer overrides into compatible settings.
def normalize_layers(chain:list[Record])->tuple[dict,list[str]]:
    result={}; notes=[]; raw_variant=[]
    for r in chain:
        if r.kind=="reference":notes.append(f"Reference fallback used: {r.name} (included profile, not local Sovol installation)")
        layer=r.data
        if layer.get("filament_extruder_variant"):
            raw_variant=[str(x) for x in as_list(layer["filament_extruder_variant"])]
            if variant_token(STANDARD) not in [variant_token(x) for x in raw_variant]:
                raise ValueError(f"{r.name}: no Direct Drive Standard standard-flow column in source variants {raw_variant}")
        for old,val in layer.items():
            if old in META or old in ("compatible_printers","compatible_printers_condition"):continue
            if old in RETIRED:
                notes.append(f"Retired option omitted: {old} [{r.name}]");continue
            k=LEGACY.get(old,old)
            if old in LEGACY:
                if k in layer:continue
                notes.append(f"Legacy option mapped: {old} → {k} [{r.name}]")
            if k not in ALLOWED:
                notes.append(f"Unsupported option omitted: {old} [{r.name}]");continue
            if k=="filament_extruder_variant":continue
            try:
                if k in VECTORS:
                    vals=[s(x) for x in as_list(val)]
                    if k in VARIANTS and len(vals)>1:
                        # Preserve calibrated values for the Direct Drive Standard column; never
                        # silently select column zero of an unrelated Bowden/HF variant.
                        if len(set(vals))==1:vals=[vals[0]]
                        elif len(raw_variant)==len(vals) and variant_token(STANDARD) in [variant_token(x) for x in raw_variant]:
                            vals=[vals[[variant_token(x) for x in raw_variant].index(variant_token(STANDARD))]]
                        else:raise ValueError(f"Cannot resolve standard-flow column for {k}: {len(vals)} values; variant list {raw_variant}")
                    elif k in VARIANTS and len(vals)==0:
                        notes.append(f"Empty option ignored: {k} [{r.name}]");continue
                    result[k]=vals
                else:
                    result[k]=s(val)
            except ValueError as e:
                raise ValueError(f"{r.name}: {e}") from e
    result["filament_extruder_variant"]=[STANDARD]
    return result,notes

# Sanitize a preset name for safe file creation.
def valid_name(name:str)->str:
    # Orca 2.5.4's custom-root loader reconstructs a printer list from an @ suffix,
    # even if a printer condition is already present. Avoid that syntax in new roots.
    out=BAD_FILENAME.sub("_",bare(name)).replace("@"," - ").strip(" .")
    out=re.sub(r" +"," ",out)
    if not out:out="Imported M1D filament"
    if out.split(".")[0].upper() in DEVICE_NAMES:out="_"+out
    # Leave enough room for suffix, extension and the full Windows configuration path.
    return out[:120].rstrip(" .")

# Choose a nonconflicting destination preset name.
def unique_name(base:str,used:set[str],rename:bool)->tuple[str,str]:
    n=valid_name(base);note="" if n==base else f"Sanitized preset name: {base} → {n}"
    if n.casefold() not in used:return n,note
    if not rename:raise ValueError(f"User preset '{n}' already exists (not overwritten)")
    root=n+" (Sovol)"
    n=root;counter=2
    while n.casefold() in used:n=f"{root} {counter}";counter+=1
    return n,f"Name conflict: renamed to {n}"

# Resolve a source process reference against available target presets.
def choose_process(target:Target,source_name:str):
    found=target.process_map.get(bare(source_name).casefold(),[])
    if len(found)==1:return found[0]
    # Prefer target's own bundle or the parent bundle, then an unbundled process.
    for p in [target.name,*target.parents]:
        prefix=p.rsplit("/",1)[0]+"/" if "/" in p else ""
        match=[x for x in found if (x.startswith(prefix) if prefix else "/" not in x)]
        if len(match)==1:return match[0]
    return None

# Convert an eligible source filament into a target-compatible user preset.
def convert(c:Candidate,target:Target,used:set[str],ids:set[str],rename=False,all_processes=True):
    if c.chain_error:raise ValueError(c.chain_error)
    if not c.chain:raise ValueError("No resolved source chain")
    if c.status=="OTHER":raise ValueError(c.reason)
    cfg,notes=normalize_layers(c.chain)
    if c.status=="REVIEW":notes.append("Manually included preset with unconfirmed source M1D association.")
    if not cfg.get("filament_type") or not cfg.get("nozzle_temperature") or not cfg.get("nozzle_temperature_initial_layer"):
        raise ValueError("Missing material type or print temperature after resolving parents; refusing to guess.")
    if len(cfg["filament_type"])!=1:raise ValueError("Expected one material type per filament preset.")
    source_cp=as_list(cfg.get("compatible_prints"))
    if all_processes:
        if source_cp or cfg.get("compatible_prints_condition"):notes.append("Source process restrictions cleared by the 'all M1D processes' option.")
        cfg["compatible_prints"]=[];cfg["compatible_prints_condition"]=""
    else:
        mapped=[];unmapped=[]
        for sp in source_cp:
            v=choose_process(target,str(sp))
            if v:mapped.append(v)
            else:unmapped.append(str(sp))
        if source_cp and not mapped:
            raise ValueError("No source-compatible process presets matched the Orca target. Import those processes or explicitly enable 'all M1D processes'.")
        if unmapped:notes.append("Unmatched process restrictions not available in target: "+", ".join(unmapped))
        cfg["compatible_prints"]=list(dict.fromkeys(mapped))
        if source_cp:cfg["compatible_prints_condition"]=""
        elif cfg.get("compatible_prints_condition"):
            notes.append("Source process compatibility expression retained; check visibility in Orca.")
    name,note=unique_name(c.record.name,used,rename)
    if note:notes.append(note)
    # Unique deterministic IDs avoid stock GFL99 collisions and a wrong AMS material match.
    i=0
    while True:
        id_="PH"+hashlib.sha256((name.casefold()+f"|{i}").encode()).hexdigest()[:6].upper()
        if id_ not in ids:break
        i+=1
    notes.append(f"Assigned independent filament ID {id_}; legacy source ID {c.record.data.get('filament_id','(none)')}.")
    cfg.update({"name":name,"from":"User","version":VERSION,"inherits":"",
                "filament_settings_id":[name],"filament_id":id_,
                **family_fields("filament", all_processes)})
    for k in ("filament_start_gcode","filament_end_gcode","filament_change_extrusion_role_gcode"):
        if any(any(line.strip() and not line.lstrip().startswith(";") for line in str(x).splitlines()) for x in as_list(cfg.get(k))):
            notes.append(f"Custom {k} retained; review before printing.")
    # Source temperature values are preserved, not 'corrected' by the migration tool.
    for k in ("nozzle_temperature","nozzle_temperature_initial_layer"):
        try: temp=float(first(cfg[k]))
        except (ValueError,TypeError):raise ValueError(f"Invalid {k}: {cfg[k]}")
        if not 0<temp<=300:notes.append(f"Review {k}={temp:g}°C against your installed hotend/filament limits.")
    used.add(name.casefold());ids.add(id_)
    return cfg,list(dict.fromkeys(notes))

# ============================================================
# FILE OUTPUT AND TRANSFER
# ============================================================

# Serialize a preset into deterministic JSON bytes.
def dump(cfg):return (json.dumps(cfg,ensure_ascii=False,indent=2,sort_keys=True)+"\n").encode("utf-8")

# Check whether OrcaSlicer is running before modifying user presets.
def windows_orca_running():
    if os.name!="nt":return False
    try:
        p=subprocess.run(["tasklist","/FO","CSV","/NH"],capture_output=True,text=True,timeout=10,check=True,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        for row in csv.reader(io.StringIO(p.stdout)):
            if row and "orca" in row[0].casefold() and "slicer" in row[0].casefold():return True
        return False
    except (OSError,subprocess.SubprocessError):return None

# Create a new preset file without overwriting an existing one.
def write_exclusive(path:Path,payload:bytes):
    # Never clobber an existing file, even if Orca changes between scan and write.
    created=False
    try:
        with path.open("xb") as f:
            created=True
            f.write(payload)
    except Exception:
        if created:
            try:path.unlink()
            except OSError:pass
        raise

# Transfer selected filament presets and write the import package and report.
def migrate(candidates:list[Candidate],chosen:set[int],target:Target,output:Path,scan_warnings:list[str],rename=False,all_processes=True,install=False):
    if not target.file.is_file() or not target.account.is_dir():
        raise ValueError("The selected Orca printer/account no longer exists. Scan again.")
    if target.native:
        fresh=next((t for t in detect_targets(target.account) if t.native and t.name==target.name),None)
        if fresh is None:raise ValueError("Native M1D profile is no longer available. Enable it in Orca and refresh.")
        target=fresh
    output.mkdir(parents=True,exist_ok=True)
    now=dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    stem=f"M1D_Filament_Transfer_{now}"
    i=2
    while any(output.glob(stem+"*")):
        stem=f"M1D_Filament_Transfer_{now}-{i}";i+=1
    entries={};results=[];used=target.existing_names.copy();ids=target.existing_ids.copy()
    # Refresh installed identities in case something changed since Scan.
    for _,d,n in account_jsons(target.account,"filament"):
        if "/" not in n:used.add(n.casefold())
        if d.get("filament_id"):ids.add(str(d["filament_id"]))
    for idx,c in enumerate(candidates):
        row={"source_name":c.record.name,"source":c.record.location,"classification":c.status,
             "new_name":"","status":"","details":"","warnings":[]}
        if idx not in chosen:
            row.update(status="SKIPPED",details="Not selected: "+c.reason)
        else:
            try:
                cfg,notes=convert(c,target,used,ids,rename,all_processes)
                row.update(status="CONVERTED",new_name=cfg["name"],warnings=notes,
                           details=f"{first(cfg['filament_type'])}; nozzle {first(cfg['nozzle_temperature'])} C; flow {first(cfg.get('filament_flow_ratio'),'default')}")
                entries[cfg["name"]]=(cfg,row)
            except ValueError as e:
                row.update(status="SKIPPED",details=str(e))
        results.append(row)
    archive=None
    if entries:
        archive=output/(stem+".zip")
        # No manifest: Orca 2.5.4 imports these as regular user presets, not Bundle Presets.
        with archive.open("xb") as raw:
            with zipfile.ZipFile(raw,"w",zipfile.ZIP_DEFLATED,compresslevel=9) as z:
                for name,(cfg,_) in entries.items():z.writestr("filament/"+name+".json",dump(cfg))
        with zipfile.ZipFile(archive) as z:
            if z.testzip():raise RuntimeError("Generated ZIP failed CRC check")
    if install and entries:
        running=windows_orca_running()
        if running is not False:
            for _,row in entries.values():
                row["status"]="CONVERTED";row["warnings"].append("Direct installation not performed: OrcaSlicer running or process status unavailable. Import ZIP instead.")
        else:
            # Detached/root user filaments are saved under filament/base by Orca 2.5.4.
            # Place them there immediately, so edits use the native overwrite location.
            container=target.account/"filament"
            folder=container/"base"
            try:
                expected=target.account.resolve()/"filament"
                if container.exists() and (container.is_symlink() or container.resolve()!=expected):
                    raise OSError("Filament directory resolves outside the selected Orca account")
                if folder.exists() and (folder.is_symlink() or folder.resolve()!=expected/"base"):
                    raise OSError("Base directory resolves outside the selected Orca filament folder")
                folder.mkdir(parents=True,exist_ok=True)
                if folder.is_symlink() or folder.resolve()!=expected/"base":
                    raise OSError("Base directory resolves outside the selected Orca filament folder")
                for name,(cfg,row) in entries.items():
                    try:
                        write_exclusive(folder/(name+".json"),dump(cfg))
                        row["status"]="INSTALLED"
                    except OSError as e:
                        row["warnings"].append(f"Direct install failed: {e}. Import ZIP instead if appropriate.")
            except OSError as e:
                for _,row in entries.values():row["warnings"].append(f"Direct install unavailable: {e}. Import ZIP instead.")
    installed=sum(r["status"]=="INSTALLED" for r in results)
    skipped=sum(r["status"]=="SKIPPED" for r in results)
    header=[f"Sovol M1D Filament Transfer — v{APP_VERSION}",f"Generated: {dt.datetime.now().isoformat(timespec='seconds')}",
            f"Target: {target.name}",f"Orca account: {target.account}",f"Target config version: {VERSION}",
            f"Printer condition: {FAMILY_CONDITION}",
            f"Converted: {len(entries)} | Installed directly: {installed} | Skipped: {skipped} | Scanned: {len(results)}",
            f"Import ZIP: {archive if archive else '(none — no profiles converted)'}",
            "CONVERTED means ready for File > Import > Import Configs; INSTALLED means written into the selected account. Neither verifies Orca loaded the files; reopen Orca and check the original and saved M1D presets.",
            ""]
    lines=header[:]
    if scan_warnings:lines+=["SCAN WARNINGS",*scan_warnings,""]
    for row in results:
        lines += [f"[{row['status']}] {row['source_name']}"+(f" → {row['new_name']}" if row['new_name'] and row['new_name']!=row['source_name'] else ""),
                  f"  {row['details']}",f"  Source: {row['source']}"]
        lines += [f"  Note: {w}" for w in row["warnings"]]
    report=output/(stem+"_report.txt")
    write_exclusive(report,("\n".join(lines)+"\n").encode("utf-8-sig"))
    table=output/(stem+"_report.csv")
    with table.open("x",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=["status","source_name","new_name","classification","details","source","warnings"]);w.writeheader()
        for row in results:
            copy=dict(row);copy["warnings"]=" | ".join(row["warnings"])
            # Prevent spreadsheet formula evaluation on untrusted profile names/paths.
            for k,v in copy.items():
                v=str(v);copy[k]="'"+v if v.startswith(("=","+","-","@","\t","\r")) else v
            w.writerow(copy)
    return archive,report,table,"\n".join(lines)

# ============================================================
# EXISTING PRESET REPAIR
# ============================================================

@dataclass
class RepairItem:
    path: Path
    name: str
    category: str
    action: str
    reason: str
    original: bytes = b""
    updated: dict = field(default_factory=dict)
    destination: Path | None = None
    manual_allowed: bool = False
    manual_selected: bool = False

# Restrict writable repair paths to supported user preset locations.
def repair_scope(path:Path, account:Path, category:str):
    """Only normal user presets and our own installed local bundle are writable."""
    try:
        parts=path.relative_to(account).parts
        if path.resolve()!=account.resolve().joinpath(*parts):return ""
        if any((account.joinpath(*parts[:i])).is_symlink() for i in range(1,len(parts)+1)):return ""
    except (OSError,ValueError):return ""
    dirs=parts[:-1]
    if dirs in ((category,),(category,"base")):return "user"
    if dirs in (("_local",BUNDLE_ID,category),("_local",BUNDLE_ID,category,"base")):return "bundle"
    return ""

# Find readable system preset directories without modifying them.
def repair_system_roots(account:Path, extra=()):
    """Locate readable Orca system JSON trees. Never write into them."""
    roots=[]
    config=account.parent.parent if account.parent.name.casefold()=="user" else account.parent
    candidates=list(extra)+[config/"system",config/"resources"/"profiles"]
    if os.name=="nt":
        for key in ("ProgramFiles","ProgramFiles(x86)","LOCALAPPDATA"):
            if not os.environ.get(key):continue
            base=Path(os.environ[key])
            if key=="LOCALAPPDATA":base=base/"Programs"
            try:
                for child in base.iterdir():
                    if child.is_dir() and "orca" in child.name.casefold() and "slicer" in child.name.casefold():
                        candidates.append(child/"resources"/"profiles")
            except OSError:pass
    for p in candidates:
        p=Path(p).expanduser()
        if not p.is_dir() or p.is_symlink():continue
        try:p=p.resolve()
        except OSError:continue
        if p not in roots:roots.append(p)
    return roots

# Load available system presets and validated native cache entries.
def repair_system_records(roots, native=None):
    """Read system JSONs and validated native M1D cache entries, never write them."""
    records={"filament":[],"process":[]}
    seen=set()
    native_names=set()
    if native:
        cachefile,cache=native
        for category in records:
            for entry in cache.groups[category]:
                if entry.instantiation!="true" or not m1d(entry.name):continue
                # Synthetic identity under the cache, never written by repair.
                records[category].append((cachefile/entry.subpath,opc_entry_data(entry),entry.name))
                native_names.add((category,entry.name.casefold()))
    for root in roots:
        for folder,dirs,files in os.walk(root,followlinks=False):
            dirs[:]=sorted(d for d in dirs if not (Path(folder)/d).is_symlink() and d.casefold() not in
                           {"cache","logs","log","backup","backups","temp","tmp","machine","printer"})
            for f in sorted(files):
                if not f.lower().endswith(".json"):continue
                p=Path(folder)/f
                if p.is_symlink():continue
                try:
                    real=p.resolve()
                    if real in seen or p.stat().st_size>MAX_JSON:continue
                    seen.add(real)
                    d=read_json(p.read_bytes())
                except (OSError,ValueError,UnicodeError):continue
                kind=str(d.get("type","")).casefold()
                parts={x.casefold() for x in p.parts}
                if is_filament(d,p.parts):
                    category="filament"
                elif kind in ("process","print") or ("process" in parts and bool(d.get("name"))):
                    category="process"
                else:continue
                name=preset_name(d,p.stem)
                if (category,name.casefold()) in native_names:continue
                records[category].append((p,d,name))
    return records

# Collect historical aliases for a preset's parent lookup.
def repair_parent_aliases(d:dict):
    return {token.strip().casefold() for x in as_list(d.get("renamed_from"))
            for token in str(x).split(";") if token.strip()}

# ============================================================
# REPAIR PARENT RESOLUTION
# ============================================================

# Build a parent resolver that prioritizes exact local names.
def repair_parent_index(records, system_records):
    """Exact local names outrank system names; ambiguous matches are not guessed."""
    local={};system={};aliases={}
    for group,index in ((records,local),(system_records,system)):
        for p,d,n in group:
            index.setdefault(n.strip().casefold(),[]).append((p,d,n))
            # Only use explicit rename history on system profiles (as Orca does).
            if index is system:
                for a in repair_parent_aliases(d):aliases.setdefault(a,[]).append((p,d,n))
    system_paths={r[0] for r in system_records}

    # Resolve a parent from exact or explicitly known alias matches.
    def resolve(parent, child_path):
        key=parent.strip().casefold()
        pools=(local,system,aliases)
        # A system parent's ancestry should never resolve to a user preset of the same name.
        if child_path in system_paths:pools=(system,aliases)
        for pool in pools:
            candidates=[r for r in pool.get(key,[]) if r[0]!=child_path]
            if candidates:
                hashes={json.dumps(r[1],sort_keys=True,ensure_ascii=False) for r in candidates}
                if len(hashes)!=1:return None,f"Ambiguous parent '{parent}'"
                return candidates[0],""
        # Orca can fall back from older vendor Generic names to Generic <material> @System.
        # Do not rewrite the user's inherits field; this is classification only.
        match=re.fullmatch(r"(?:.*?\b(?:\w+_)?)Generic\b\s+([^@]+?)\s*(?:@.*)?",parent.strip(),flags=re.I)
        if match:
            alternate=f"generic {match.group(1).strip().casefold()} @system"
            candidates=[r for r in system.get(alternate,[]) if r[0]!=child_path]
            if candidates:
                hashes={json.dumps(r[1],sort_keys=True,ensure_ascii=False) for r in candidates}
                if len(hashes)==1:return candidates[0],""
                return None,f"Ambiguous generic library fallback for '{parent}'"
        return None,f"Parent '{parent}' not found in readable user/system profiles (it may be in an unscanned binary cache or missing)"
    return resolve


# ============================================================
# REPAIR PREVIEW AND APPLICATION
# ============================================================

# Preview compatible M1D preset repairs without writing files.
def plan_repairs(account:Path, targets:list[Target], system_roots=(), manual_paths=())->list[RepairItem]:
    """Read-only preview. Never infer M1D affiliation from a material name alone."""
    targets=[t for t in targets if t.account==account]
    if not targets:raise ValueError("No validated M1D printer found for the selected account.")
    # Include every detected M1D variant in this account, not just the selected display name.
    targets=[t for t in detect_targets(account) if t.account==account]
    allowed={t.name.strip().casefold() for t in targets}
    allowed.update(bare(t.name).strip().casefold() for t in targets)
    allowed.add("sovol m1d 0.4 nozzle")
    allowed.add(f"_local/{BUNDLE_ID}/Sovol M1D 0.4 nozzle".casefold())
    own_bundle=any(t.name.startswith(f"_local/{BUNDLE_ID}/") for t in targets)
    plan=[]
    extra=[Path(p).expanduser() for p in system_roots]
    if any(not p.is_dir() for p in extra):raise ValueError("Optional Orca system profile path must be an existing folder.")
    system=repair_system_records(repair_system_roots(account,extra),native_system_cache(account))
    selected={Path(p).resolve() for p in manual_paths}
    seen_selected=set()
    all_ids=set()
    ui_names=set()
    for _,d,n in account_jsons(account,"filament"):
        if d.get("filament_id"):all_ids.add(str(d["filament_id"]))
        if "/" not in n:ui_names.add(n.casefold())
    for category in ("process","filament"):
        records=list(account_jsons(account,category))
        resolve_parent=repair_parent_index(records,system[category])

        # Follow parent references to establish a preset's M1D association.
        def affiliation(p,d,n,seen,cp=None,cond=None):
            if p in seen:return False,"Inheritance cycle"
            if len(seen)>60:return False,"Inheritance depth exceeds 60"
            seen=seen|{p}
            # A child override applies to each field separately. An explicitly empty
            # list/condition can intentionally remove a parent's dependency.
            if cp is None and "compatible_printers" in d:cp=as_list(d["compatible_printers"])
            if cond is None and "compatible_printers_condition" in d:cond=str(d["compatible_printers_condition"]).strip()
            if cp:
                if all(str(x).strip().casefold() in allowed for x in cp):return True,"All listed printers are validated M1D presets"
                return False,"Printer list includes an unrelated, unknown, or different-nozzle printer"
            if cp is not None and cond is not None:
                if cond==FAMILY_CONDITION:return True,"Existing M1D family condition"
                if cond:return False,"Custom printer condition retained; review manually"
                if own_bundle and repair_scope(p,account,category)=="bundle":return True,"Project Howe M1D bundle profile"
                return False,"Explicitly unrestricted printer compatibility; review manually"
            parent=str(d.get("inherits","")).strip()
            if parent:
                parent_rec,error=resolve_parent(parent,p)
                if parent_rec is None:return False,error
                parent_ok,parent_reason=affiliation(*parent_rec,seen,cp,cond)
                return parent_ok,f"Parent '{parent_rec[2]}' ({parent_rec[0]}): {parent_reason}"
            if cond:
                if cond==FAMILY_CONDITION:return True,"Existing M1D family condition"
                return False,"Custom printer condition retained; review manually"
            if own_bundle and repair_scope(p,account,category)=="bundle":
                return True,"Project Howe M1D bundle profile"
            return False,"No explicit M1D-only association"
        for p,d,n in records:
            scope=repair_scope(p,account,category)
            if not scope:continue
            if str(d.get("from","")).casefold()=="system":continue
            # Do not rewrite a bundled preset from an unknown machine just because it has an M1D-like name.
            if scope=="bundle" and not own_bundle:continue
            ok,why=affiliation(p,d,n,set())
            manual_allowed=(not ok and scope=="user" and category=="filament")
            manual_selected=manual_allowed and p.resolve() in selected
            if manual_selected:
                seen_selected.add(p.resolve())
                why="MANUALLY SELECTED for M1D; original parent kept. Automatic classification: "+why
            if not ok and not manual_selected:
                if manual_allowed or m1d(n) or any(m1d(x) for x in as_list(d.get("compatible_printers"))) or m1d(d.get("inherits","")):
                    plan.append(RepairItem(p,n,category,"SKIP",why,manual_allowed=manual_allowed))
                continue
            try:
                original=p.read_bytes()
                # Ensure bytes to back up match the parsed record; reject changed files.
                if read_json(original)!=d:raise ValueError("File changed during preview")
            except (OSError,ValueError) as e:
                plan.append(RepairItem(p,n,category,"SKIP",str(e)));continue
            new=dict(d);new.update(family_fields(category))
            if category=="filament" and scope=="user" and not d.get("inherits") and "@" in p.stem:
                # Root filaments with @ re-acquire a hard-coded printer list on startup.
                # Never rename/delete a referenced user preset or its cloud metadata.
                name=valid_name(p.stem)
                dest=account/"filament"/"base"/(name+".json")
                if name.casefold() in ui_names:
                    plan.append(RepairItem(p,n,category,"SKIP",f"Name for repaired copy already exists: {name}; original left untouched",manual_allowed=manual_allowed,manual_selected=manual_selected));continue
                i=0
                while True:
                    new_id="PH"+hashlib.sha256((name.casefold()+f"|{i}").encode()).hexdigest()[:6].upper()
                    if new_id not in all_ids:break
                    i+=1
                for k in ("setting_id","base_id","user_id","sync_info","updated_time"):
                    new.pop(k,None)
                new.update(name=name,filament_settings_id=[name],filament_id=new_id)
                new["from"]="User"
                ui_names.add(name.casefold());all_ids.add(new_id)
                plan.append(RepairItem(p,n,category,"COPY",why+"; @ root requires a new name; original retained",original,new,dest))
            elif new==d:
                plan.append(RepairItem(p,n,category,"UNCHANGED","Already uses family compatibility"))
            else:
                plan.append(RepairItem(p,n,category,"UPDATE",why,original,new,p))
            if manual_selected:
                plan[-1].manual_allowed=True
                plan[-1].manual_selected=True
    if selected-seen_selected:
        raise ValueError("Manual selection is no longer eligible or no longer present: "+", ".join(str(p) for p in sorted(selected-seen_selected)))
    return plan

# Format the proposed repair actions and summary.
def repair_preview(account:Path,plan:list[RepairItem]):
    counts={a:sum(r.action==a for r in plan) for a in ("UPDATE","COPY","UNCHANGED","SKIP")}
    lines=[f"M1D compatibility repair — v{APP_VERSION}",f"Account: {account}",
           f"Printer condition: {FAMILY_CONDITION}",
           f"Preview: {counts['UPDATE']} update | {counts['COPY']} new copy | {counts['UNCHANGED']} unchanged | {counts['SKIP']} skipped",
           "PREVIEW ONLY — no files changed. All M1D processes allowed for repaired filaments.",
           f"Additional user filaments available for manual review: {sum(r.manual_allowed and not r.manual_selected for r in plan)}",
           "In-place repairs change only compatibility keys. @ root copies retain calibration; their name/ID changes.",
           ""]
    for r in plan:
        lines.append(f"[{r.action}] {r.category}: {r.name}"+(f" → {r.destination.stem}" if r.action=="COPY" else ""))
        lines.append(f"  {r.reason}"+(" [AVAILABLE FOR MANUAL REVIEW]" if r.manual_allowed and not r.manual_selected else "")+f" | {r.path}")
    return "\n".join(lines)

# Apply approved repairs with backups and a report.
def apply_repairs(account:Path,plan:list[RepairItem],output:Path):
    if windows_orca_running() is not False:
        raise ValueError("OrcaSlicer is running or its status could not be checked. Close it completely.")
    changes=[r for r in plan if r.action in ("UPDATE","COPY")]
    output=output.resolve()
    if output==account.resolve() or account.resolve() in output.parents:
        raise ValueError("Choose a backup/output folder outside the Orca user account.")
    output.mkdir(parents=True,exist_ok=True)
    ts=dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup=output/f"M1D_Repair_Backup_{ts}"
    backup.mkdir()
    report=output/f"M1D_Repair_{ts}_report.txt"
    # All backups are made before ANY preset writes. Preserve original bytes and sidecars.
    try:
        for r in changes:
            if not repair_scope(r.path,account,r.category) or r.path.read_bytes()!=r.original:
                raise ValueError(f"Preset changed since preview: {r.path}. Scan again.")
            dest=r.destination
            if dest is None or not repair_scope(dest,account,r.category):
                raise ValueError(f"Unsafe repair destination: {dest}")
            if r.action=="COPY" and dest.exists():raise ValueError(f"Copy destination exists: {dest}")
            saved=backup/r.path.relative_to(account)
            saved.parent.mkdir(parents=True,exist_ok=True)
            write_exclusive(saved,r.original)
            side=r.path.with_suffix(".info")
            if side.is_file() and not side.is_symlink():
                write_exclusive(saved.with_suffix(".info"),side.read_bytes())
    except Exception as e:
        write_exclusive(report,(repair_preview(account,plan)+f"\n\nBACKUP STOPPED: {e}\nNo preset writes attempted.\n").encode("utf-8-sig"))
        raise
    results=[f"M1D repair results — v{APP_VERSION}",f"Account: {account}",f"Backup: {backup}",
             "Keep these backups. Reopen Orca to verify the presets; file writes alone do not prove visibility.", ""]
    completed=0;failed=0
    for r in plan:
        if r.action not in ("UPDATE","COPY"):
            results.append(f"[{r.action}] {r.category}: {r.name} — {r.reason}");continue
        dest=r.destination;temp=None
        try:
            if windows_orca_running() is not False:raise ValueError("Orca opened during repair; close it and rescan")
            if not repair_scope(r.path,account,r.category) or r.path.read_bytes()!=r.original:raise ValueError("Original changed after backup")
            if not repair_scope(dest,account,r.category):raise ValueError("Unsafe destination")
            payload=dump(r.updated)
            if r.action=="COPY":
                dest.parent.mkdir(parents=True,exist_ok=True)
                if not repair_scope(dest,account,r.category):raise ValueError("Unsafe copy destination")
                write_exclusive(dest,payload)
            else:
                # Atomically replace existing JSON only after verifying its unchanged original.
                with tempfile.NamedTemporaryFile(dir=dest.parent,prefix=".m1d-repair-",suffix=".tmp",delete=False) as f:
                    temp=Path(f.name);f.write(payload);f.flush();os.fsync(f.fileno())
                if dest.read_bytes()!=r.original:raise ValueError("Original changed before replacement")
                os.replace(temp,dest);temp=None
            if dest.read_bytes()!=payload:raise ValueError("Written bytes did not verify")
            completed+=1
            results.append(f"[{'COPIED' if r.action=='COPY' else 'REPAIRED'}] {r.category}: {r.name}"+(f" → {dest.stem} (original retained)" if r.action=="COPY" else "")+(" [MANUAL SELECTION; parent preserved]" if r.manual_selected else "")+f" | {dest}")
        except Exception as e:
            failed+=1;results.append(f"[FAILED] {r.category}: {r.name} — {e}")
        finally:
            if temp is not None:
                try:temp.unlink()
                except OSError:pass
    results.insert(3,f"Completed: {completed} | Failed: {failed} | Unchanged/skipped: {len(plan)-len(changes)}")
    summary="\n".join(results)+"\n"
    write_exclusive(report,summary.encode("utf-8-sig"))
    return report,summary


# ============================================================
# COMMAND-LINE INTERFACE
# ============================================================

# Run the filament transfer or repair command-line workflow.
def cli(argv):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",help="SovolSlicer config folder, filament folder, exported ZIP or JSON")
    parser.add_argument("--orca",default=orca_auto(),help="OrcaSlicer configuration or account directory")
    parser.add_argument("--system",action="append",default=[],help="Optional Sovol system profile folder/ZIP (repeatable)")
    parser.add_argument("--target",help="Exact target printer name or canonical _local/bundle/name; required when multiple")
    parser.add_argument("--account",help="Target Orca account directory name, if multiple")
    parser.add_argument("--output",default=str(Path.home()/"Desktop"/"M1D Filament Transfers"))
    parser.add_argument("--list",action="store_true",help="Scan and list, without creating any files")
    parser.add_argument("--name",action="append",default=[],help="Transfer only these exact source profile names (repeatable)")
    parser.add_argument("--include-unconfirmed",action="store_true",help="Allow REVIEW profiles if explicitly selected by --name")
    process_group=parser.add_mutually_exclusive_group()
    process_group.add_argument("--all-processes",dest="all_processes",action="store_true",default=True,help="Allow every M1D process (default)")
    process_group.add_argument("--preserve-process-restrictions",dest="all_processes",action="store_false",help="Keep the old exact-name process restrictions")
    parser.add_argument("--repair",action="store_true",help="Preview repairs of existing M1D user and Project Howe bundle presets")
    parser.add_argument("--orca-system",action="append",default=[],help="Optional Orca system/resources/profiles JSON directory (read-only, repeatable)")
    parser.add_argument("--repair-filament",action="append",default=[],help="Explicitly select an otherwise unrecognized user filament by exact name (repeatable; changes compatibility, not inheritance)")
    parser.add_argument("--apply-repair",action="store_true",help="Apply the repair preview with backups (requires --repair --orca-closed)")
    parser.add_argument("--rename-conflicts",action="store_true",help="Rename rather than skip name conflicts")
    parser.add_argument("--install",action="store_true",help="Also write regular presets directly into the selected Orca account")
    parser.add_argument("--orca-closed",action="store_true",help="Confirm Orca is closed for direct installation")
    a=parser.parse_args(argv)
    if a.repair:
        targets=detect_targets(Path(a.orca).expanduser())
        if a.account:targets=[t for t in targets if t.account.name.casefold()==a.account.casefold()]
        if a.target:targets=[t for t in targets if t.name.casefold()==a.target.casefold()]
        accounts={t.account for t in targets}
        if len(accounts)!=1:parser.error("Repair needs exactly one account with a compatible M1D printer. Use --account (or --target).")
        account=next(iter(accounts))
        plan=plan_repairs(account,targets,a.orca_system)
        if a.repair_filament:
            manual=[]
            for name in a.repair_filament:
                matches=[r for r in plan if r.manual_allowed and r.name.casefold()==name.casefold()]
                if len(matches)!=1:parser.error(f"Manual filament '{name}' must match exactly one SKIP entry available for manual review.")
                manual.append(matches[0].path)
            plan=plan_repairs(account,targets,a.orca_system,manual)
        print(repair_preview(account,plan))
        if a.apply_repair:
            if not a.orca_closed:parser.error("Close OrcaSlicer and add --orca-closed before applying repairs.")
            report,summary=apply_repairs(account,plan,Path(a.output).expanduser())
            print(summary);print("Report:",report)
        return 0
    if a.apply_repair or a.repair_filament:parser.error("--apply-repair and --repair-filament require --repair")
    if not a.source:parser.error("--source is required for filament migration (not for --repair)")
    source=Path(a.source).expanduser()
    if not source.exists():parser.error(f"Source not found: {source}")
    cs,w=scan_candidates(source,[Path(x).expanduser() for x in a.system])
    targets=detect_targets(Path(a.orca).expanduser())
    if a.account:targets=[t for t in targets if t.account.name.casefold()==a.account.casefold()]
    if a.target:targets=[t for t in targets if t.name.casefold()==a.target.casefold()]
    if a.list:
        print("Detected 7×0.4-mm Orca M1D printers:")
        for t in targets:print(" ",t.label())
        print("Source filaments:")
        for c in cs:print(f" [{c.status}] {c.record.name} — {c.reason}"+(f" | {c.chain_error}" if c.chain_error else ""))
        for x in w:print("Warning:",x)
        return 0
    if len(targets)!=1:parser.error("Select exactly one detected 7×0.4-mm M1D printer with --target/--account; use --list first.")
    if a.install and not a.orca_closed:parser.error("Close OrcaSlicer and add --orca-closed, or omit --install.")
    chosen={i for i,c in enumerate(cs) if (not a.name or c.record.name in a.name) and
            (c.status=="M1D" or (a.include_unconfirmed and a.name and c.status=="REVIEW"))}
    _,_,_,summary=migrate(cs,chosen,targets[0],Path(a.output).expanduser(),w,a.rename_conflicts,a.all_processes,a.install)
    print(summary)
    return 0

# ============================================================
# GUI SELECTION HELPERS
# ============================================================

# Select a representative destination only when the account is unambiguous.
def gui_default_target(targets:list[Target])->int|None:
    """Automatically choose a representative when all detected printers share one account."""
    if not targets or len({t.account for t in targets})!=1:return None
    return next((i for i,t in enumerate(targets) if t.native),next((i for i,t in enumerate(targets) if t.name.startswith(f"_local/{BUNDLE_ID}/")),0))

# Determine whether a candidate can be selected for transfer.
def gui_candidate_selectable(c:Candidate)->bool:
    return not c.chain_error and c.status in ("M1D","REVIEW")

# Format a candidate's migration status for the interface.
def gui_candidate_status(c:Candidate)->str:
    if c.chain_error:return "Needs parent"
    return {"M1D":"Ready","REVIEW":"Review","OTHER":"Other printer"}.get(c.status,c.status)

# ============================================================
# FILAMENT MIGRATION AND REPAIR INTERFACE
# ============================================================

# Build the filament migration and repair interface.
def gui(parent=None, palette=None, button_factory=None):
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    button = button_factory or ttk.Button
    root=ttk.Frame(parent) if parent is not None else tk.Tk()
    if parent is None:
        root.title(f"Project Howe — M1D Filament Migrator {APP_VERSION}")
        root.geometry("860x650");root.minsize(730,550)
    root.columnconfigure(0,weight=1);root.rowconfigure(2,weight=1)
    style=ttk.Style(root)
    style.configure("Heading.TLabel",font=("Segoe UI",20,"bold"))
    style.configure("Section.TLabel",font=("Segoe UI",12,"bold"))
    style.configure("Subtle.TLabel",foreground=palette["muted"] if palette else "#586475")
    style.configure("Treeview",rowheight=26)
    style.configure("TNotebook.Tab",padding=(17,9))
    style.configure("Primary.TButton",font=("Segoe UI",10,"bold"),padding=(12,7))
    style.configure("TButton",padding=(8,5))
    trees=[]
    source=tk.StringVar(value=source_auto());orca=tk.StringVar(value=orca_auto())
    system=tk.StringVar();orca_system=tk.StringVar()
    output=tk.StringVar(value=str(Path.home()/"Desktop"/"M1D Filament Transfers"))
    target_var=tk.StringVar()
    install=tk.BooleanVar(value=True);rename=tk.BooleanVar(value=False);allproc=tk.BooleanVar(value=True)
    transfer_status=tk.StringVar(value="Find your SovolSlicer filaments to get started.")
    repair_status=tk.StringVar(value="Check your installed M1D profiles before making any changes.")
    destination_status=tk.StringVar(value="Looking for OrcaSlicer…")
    selected_count=tk.StringVar(value="0 selected")
    state={"targets":[],"candidates":[],"warnings":[],"selected":set(),"source_signature":None,
           "repair_preview":None,"repair_rows":{},"reports":{},"busy":False}

    header=ttk.Frame(root,padding=(18,14,18,9));header.grid(row=0,column=0,sticky="ew")
    header.columnconfigure(0,weight=1)
    ttk.Label(header,text="M1D Filament Migrator",style="Heading.TLabel").grid(row=0,column=0,sticky="w")
    button(header,text="Settings…",command=lambda:settings()).grid(row=0,column=1,sticky="e",padx=(12,0))
    ttk.Label(header,text="SovolSlicer → OrcaSlicer  •  M1D 0.4 mm",style="Subtle.TLabel").grid(row=1,column=0,sticky="w")

    dest=ttk.Frame(root,padding=(18,0,18,11));dest.grid(row=1,column=0,sticky="ew");dest.columnconfigure(1,weight=1)
    ttk.Label(dest,text="Orca destination").grid(row=0,column=0,sticky="w",padx=(0,10))
    target_combo=ttk.Combobox(dest,textvariable=target_var,state="readonly")
    target_combo.grid(row=0,column=1,sticky="ew")
    refresh_btn=button(dest,text="Refresh",command=lambda:refresh_targets());refresh_btn.grid(row=0,column=2,padx=(8,0))
    ttk.Label(dest,textvariable=destination_status,style="Subtle.TLabel").grid(row=1,column=1,columnspan=2,sticky="w",pady=(4,0))
    tabs=ttk.Notebook(root);tabs.grid(row=2,column=0,sticky="nsew",padx=18,pady=(0,16))
    transfer_tab=ttk.Frame(tabs,padding=14);repair_tab=ttk.Frame(tabs,padding=14)
    tabs.add(transfer_tab,text="Transfer filaments");tabs.add(repair_tab,text="Repair presets")
    for tab in (transfer_tab,repair_tab):tab.columnconfigure(0,weight=1);tab.rowconfigure(2,weight=1)

    # Choose a source or output path using a file dialog.
    def browse_value(var,kind,parent=None):
        if kind=="file":
            result=filedialog.askopenfilename(parent=parent or root,title="Choose a SovolSlicer preset export",filetypes=[("Preset exports","*.zip *.orca_filament *.orca_filaments *.orca_printer *.orca_bundle *.json"),("All files","*.*")])
        else:
            path=Path(var.get()).expanduser() if var.get().strip() else Path.home()
            result=filedialog.askdirectory(parent=parent or root,title="Choose a folder",initialdir=str(path if path.is_dir() else Path.home()))
        if result:var.set(result)

    # Build a selectable results table for the migration interface.
    def create_table(parent,columns,widths,selectmode="browse"):
        frame=ttk.Frame(parent);frame.columnconfigure(0,weight=1);frame.rowconfigure(0,weight=1)
        tree=ttk.Treeview(frame,columns=[c for c,_ in columns],show="headings",selectmode=selectmode)
        for (col,label),width in zip(columns,widths):
            tree.heading(col,text=label)
            tree.column(col,width=width,minwidth=45 if col=="use" else 80,stretch=col in ("name","detail"),anchor="center" if col=="use" else "w")
        tree.grid(row=0,column=0,sticky="nsew")
        y=ttk.Scrollbar(frame,orient="vertical",command=tree.yview);y.grid(row=0,column=1,sticky="ns");tree.configure(yscrollcommand=y.set)
        x=ttk.Scrollbar(frame,orient="horizontal",command=tree.xview);x.grid(row=1,column=0,sticky="ew");tree.configure(xscrollcommand=x.set)
        trees.append(tree)
        tree.tag_configure("ready",foreground=palette["fg"] if palette else "#166534")
        tree.tag_configure("review",foreground=palette["warning"] if palette else "#9A5800")
        tree.tag_configure("muted",foreground=palette["muted"] if palette else "#777777")
        tree.tag_configure("error",foreground=palette["warning"] if palette else "#B42318")
        return frame,tree

    # TRANSFER: choose source, scan, check filaments, transfer.
    source_area=ttk.Frame(transfer_tab);source_area.grid(row=0,column=0,sticky="ew",pady=(0,10))
    source_area.columnconfigure(0,weight=1)
    ttk.Label(source_area,text="SovolSlicer source",style="Section.TLabel").grid(row=0,column=0,columnspan=4,sticky="w",pady=(0,5))
    ttk.Entry(source_area,textvariable=source).grid(row=1,column=0,sticky="ew")
    button(source_area,text="Folder…",command=lambda:browse_value(source,"dir")).grid(row=1,column=1,padx=(6,0))
    button(source_area,text="File…",command=lambda:browse_value(source,"file")).grid(row=1,column=2,padx=(6,0))
    scan_btn=button(source_area,text="Scan",style="Primary.TButton",command=lambda:scan_source());scan_btn.grid(row=1,column=3,padx=(8,0))
    pickbar=ttk.Frame(transfer_tab);pickbar.grid(row=1,column=0,sticky="ew",pady=(0,5));pickbar.columnconfigure(0,weight=1)
    ttk.Label(pickbar,textvariable=selected_count,style="Section.TLabel").grid(row=0,column=0,sticky="w")
    button(pickbar,text="Select M1D",command=lambda:choose_ready()).grid(row=0,column=1,padx=(4,0))
    button(pickbar,text="Clear selection",command=lambda:clear_selection()).grid(row=0,column=2,padx=(4,0))
    tf,tree=create_table(transfer_tab,[("use","Use"),("name","Filament"),("status","Status"),("detail","Details")],[48,275,105,230])
    tf.grid(row=2,column=0,sticky="nsew")
    transfer_bottom=ttk.Frame(transfer_tab);transfer_bottom.grid(row=3,column=0,sticky="ew",pady=(11,0));transfer_bottom.columnconfigure(0,weight=1)
    ttk.Checkbutton(transfer_bottom,text="Install directly in OrcaSlicer (close it first)",variable=install).grid(row=0,column=0,columnspan=3,sticky="w")
    ttk.Label(transfer_bottom,text="An import ZIP and a transfer report are always created for converted filaments.",style="Subtle.TLabel",wraplength=650).grid(row=1,column=0,columnspan=3,sticky="w",pady=(2,8))
    ttk.Label(transfer_bottom,textvariable=transfer_status,wraplength=680).grid(row=2,column=0,columnspan=3,sticky="w",pady=(0,9))
    transfer_report=button(transfer_bottom,text="View report",state="disabled",command=lambda:show_report("transfer"));transfer_report.grid(row=3,column=0,sticky="w")
    button(transfer_bottom,text="Open output folder",command=lambda:open_output()).grid(row=3,column=1,sticky="e",padx=(6,7))
    transfer_btn=button(transfer_bottom,text="Transfer selected",style="Primary.TButton",state="disabled",command=lambda:run_transfer());transfer_btn.grid(row=3,column=2,sticky="e")

    # REPAIR: separate preview and apply; additional filaments are opt-in.
    repair_intro=ttk.Frame(repair_tab);repair_intro.grid(row=0,column=0,sticky="ew",pady=(0,10));repair_intro.columnconfigure(0,weight=1)
    ttk.Label(repair_intro,text="Repair installed M1D presets",style="Section.TLabel").grid(row=0,column=0,sticky="w")
    ttk.Label(repair_intro,text="Restore compatibility with saved M1D printers. Calibration, parent links and backups are preserved.",wraplength=575).grid(row=1,column=0,sticky="w",pady=(4,0))
    preview_btn=button(repair_intro,text="Preview repair",style="Primary.TButton",command=lambda:preview_repair());preview_btn.grid(row=0,column=1,rowspan=2,padx=(10,0))
    repair_mid=ttk.Frame(repair_tab);repair_mid.grid(row=1,column=0,sticky="ew",pady=(0,5));repair_mid.columnconfigure(0,weight=1)
    repair_count=tk.StringVar(value="No preview yet.")
    ttk.Label(repair_mid,textvariable=repair_count,style="Section.TLabel").grid(row=0,column=0,sticky="w")
    ttk.Label(repair_mid,text="Check Needs review filaments to include them.",style="Subtle.TLabel").grid(row=1,column=0,sticky="w",pady=(3,0))
    rf,rtree=create_table(repair_tab,[("use","Include"),("name","Preset"),("category","Kind"),("action","Action")],[64,325,85,145])
    rf.grid(row=2,column=0,sticky="nsew")
    repair_bottom=ttk.Frame(repair_tab);repair_bottom.grid(row=3,column=0,sticky="ew",pady=(11,0));repair_bottom.columnconfigure(0,weight=1)
    ttk.Label(repair_bottom,textvariable=repair_status,wraplength=680).grid(row=0,column=0,columnspan=3,sticky="w",pady=(0,9))
    repair_report=button(repair_bottom,text="View details",state="disabled",command=lambda:show_report("repair"));repair_report.grid(row=1,column=0,sticky="w")
    button(repair_bottom,text="Open output folder",command=lambda:open_output()).grid(row=1,column=1,sticky="e",padx=(6,7))
    apply_btn=button(repair_bottom,text="Apply repair",style="Primary.TButton",state="disabled",command=lambda:run_repair());apply_btn.grid(row=1,column=2,sticky="e")

    # Return the currently selected destination printer.
    def target():
        idx=target_combo.current()
        return state["targets"][idx] if 0<=idx<len(state["targets"]) else None

    # Refresh migration and repair button availability.
    def update_buttons():
        t=target();busy=state["busy"];preview=state.get("repair_preview")
        scan_btn.configure(state="disabled" if busy else "normal")
        refresh_btn.configure(state="disabled" if busy else "normal")
        transfer_btn.configure(text=f"Transfer {len(state['selected'])} selected" if state["selected"] else "Transfer selected",
                               state="normal" if t and state["selected"] and not busy and state["source_signature"]==source_signature() else "disabled")
        preview_btn.configure(state="normal" if t and not busy else "disabled")
        changes=sum(r.action in ("UPDATE","COPY") for r in preview[1]) if preview else 0
        apply_btn.configure(text=f"Apply {changes} change{'s' if changes!=1 else ''}" if changes else "Apply repair",
                            state="normal" if changes and t and preview[0]==t.account and not busy else "disabled")
        transfer_report.configure(state="normal" if "transfer" in state["reports"] else "disabled")
        repair_report.configure(state="normal" if "repair" in state["reports"] else "disabled")

    # Enable or disable controls while work is running.
    def set_busy(value):
        state["busy"]=value
        update_buttons()
        root.configure(cursor="watch" if value else "")
        root.update_idletasks()

    # Clear the previous repair preview.
    def reset_repair(message="Preview repair to check the selected Orca account."):
        state["repair_preview"]=None
        state["repair_rows"]={}
        state["reports"].pop("repair",None)
        rtree.delete(*rtree.get_children());repair_count.set("No preview yet.")
        repair_status.set(message);update_buttons()

    # Identify the source used for the current scan.
    def source_signature():return (source.get().strip(),system.get().strip())

    # Discard scan results after the source selection changes.
    def invalidate_source(*_):
        state.update(candidates=[],warnings=[],selected=set(),source_signature=None)
        tree.delete(*tree.get_children());selected_count.set("0 selected")
        state["reports"].pop("transfer",None)
        transfer_status.set("Source changed. Click Scan to find filaments.")
        update_buttons()

    # Refresh dependent state when the destination printer changes.
    def target_changed(*_):
        t=target()
        if t:destination_status.set(f"Ready • account: {t.account.name}")
        elif state["targets"]:destination_status.set("Select the Orca account you want to use.")
        else:destination_status.set("No M1D printer found. Import the M1D printer or check Settings.")
        reset_repair();update_buttons()

    # Discover available destination printers and accounts.
    def refresh_targets():
        previous=target()
        reset_repair()
        try:
            ts=detect_targets(Path(orca.get().strip()).expanduser()) if orca.get().strip() else []
            state["targets"]=ts;target_combo["values"]=[t.label() for t in ts]
            idx=next((i for i,t in enumerate(ts) if previous and t.name==previous.name and t.account==previous.account),None)
            if idx is None:idx=gui_default_target(ts)
            if idx is not None:target_combo.current(idx)
            else:target_combo.set("")
            target_changed()
        except Exception as e:
            state["targets"]=[];target_combo["values"]=[];target_combo.set("")
            destination_status.set("Could not scan Orca configuration.");update_buttons()
            messagebox.showerror("Orca configuration",str(e),parent=root)

    # Refresh selected candidate counts and action availability.
    def update_selection():
        selected_count.set(f"{len(state['selected'])} selected · {len(state['candidates'])} found")
        for i,c in enumerate(state["candidates"]):
            tree.set(str(i),"use","✓" if i in state["selected"] else ("□" if gui_candidate_selectable(c) else "—"))
        update_buttons()

    # Select all migration candidates marked ready.
    def choose_ready():
        state["selected"]={i for i,c in enumerate(state["candidates"]) if c.status=="M1D" and gui_candidate_selectable(c)}
        update_selection()

    # Clear the selected migration candidates.
    def clear_selection():
        state["selected"]=set();update_selection()

    # Toggle the selected eligible filament candidate.
    def toggle_candidate(iid):
        if state["busy"] or not iid:return
        i=int(iid)
        if not gui_candidate_selectable(state["candidates"][i]):return
        if i in state["selected"]:state["selected"].remove(i)
        else:state["selected"].add(i)
        update_selection()

    # Handle mouse selection in the candidate table.
    def candidate_click(event):
        if tree.identify_region(event.x,event.y)=="cell" and tree.identify_column(event.x)=="#1":
            toggle_candidate(tree.identify_row(event.y));return "break"

    tree.bind("<Button-1>",candidate_click)

    # Toggle the focused candidate from the keyboard.
    def candidate_space(event):
        toggle_candidate(tree.focus());return "break"
    tree.bind("<space>",candidate_space)

    # Scan the selected source and populate the candidate table.
    def scan_source(quiet=False):
        if not source.get().strip() or not Path(source.get().strip()).expanduser().exists():
            transfer_status.set("Choose your SovolSlicer configuration folder or exported presets.")
            if not quiet:messagebox.showinfo("Source needed","Choose your SovolSlicer folder or exported presets first.",parent=root)
            return
        invalidate_source();transfer_status.set("Scanning SovolSlicer presets…");set_busy(True)
        try:
            extra=[Path(system.get().strip()).expanduser()] if system.get().strip() else []
            cs,w=scan_candidates(Path(source.get().strip()).expanduser(),extra)
            state.update(candidates=cs,warnings=w,source_signature=source_signature())
            for i,c in enumerate(cs):
                tag="error" if c.chain_error else {"M1D":"ready","REVIEW":"review","OTHER":"muted"}.get(c.status,"muted")
                tree.insert("","end",iid=str(i),values=("□",c.record.name,gui_candidate_status(c),c.chain_error or c.reason),tags=(tag,))
            choose_ready()
            transfer_status.set("Click the Use column to select filaments, then click Transfer." if cs else "No user filament presets found in that source.")
            if w:
                transfer_status.set(transfer_status.get()+f" ({len(w)} scan warnings; see View report.)")
                state["reports"]["transfer"]=("Scan warnings — no presets modified.\n\n"+"\n".join(w),None)
        except Exception as e:
            transfer_status.set("Scan failed.");messagebox.showerror("Scan failed",str(e),parent=root)
        finally:set_busy(False)

    # Open the selected report or output folder.
    def open_output(path=None):
        if path is None and not output.get().strip():
            messagebox.showinfo("Output folder","Choose an output folder in Settings.",parent=root);return
        p=Path(path or output.get()).expanduser()
        if not p.is_dir():messagebox.showinfo("Output folder","The folder will be created when you transfer or repair presets.",parent=root);return
        try:
            if os.name=="nt":os.startfile(str(p))
            elif sys.platform=="darwin":subprocess.Popen(["open",str(p)])
            else:subprocess.Popen(["xdg-open",str(p)])
        except OSError as e:messagebox.showerror("Open folder",str(e),parent=root)

    # Display the generated migration or repair report.
    def show_report(which):
        record=state["reports"].get(which)
        if not record:return
        text,path=record
        dialog=tk.Toplevel(root);dialog.title("Transfer report" if which=="transfer" else "Repair details");dialog.geometry("820x530")
        dialog.minsize(580,330);dialog.transient(root);dialog.columnconfigure(0,weight=1);dialog.rowconfigure(0,weight=1)
        report=tk.Text(dialog,wrap="word",font=("Consolas",10),padx=10,pady=10,**({"background":palette["bg"],"foreground":palette["fg"],"insertbackground":palette["fg"],"selectbackground":palette["accent"]} if palette else {}))
        report.grid(row=0,column=0,sticky="nsew")
        scrollbar=ttk.Scrollbar(dialog,orient="vertical",command=report.yview);scrollbar.grid(row=0,column=1,sticky="ns");report.configure(yscrollcommand=scrollbar.set)
        report.insert("1.0",text);report.configure(state="disabled")
        buttons=ttk.Frame(dialog,padding=10);buttons.grid(row=1,column=0,columnspan=2,sticky="ew")
        if path:button(buttons,text="Open report folder",command=lambda:open_output(path.parent)).pack(side="left")
        button(buttons,text="Close",command=dialog.destroy).pack(side="right")

    # Transfer the selected filament candidates after confirmation.
    def run_transfer():
        t=target();chosen=set(state["selected"])
        if not t or not chosen or state["source_signature"]!=source_signature():return
        if not output.get().strip():messagebox.showwarning("Output folder","Choose an output folder in Settings.",parent=root);return
        direct=install.get()
        if direct and windows_orca_running() is not False:
            if not messagebox.askyesno("OrcaSlicer is open or unavailable",
                "Direct installation requires OrcaSlicer to be closed. Export an import ZIP instead? Choose No to close Orca and try again.",parent=root):return
            direct=False
        manual=any(state["candidates"][i].status=="REVIEW" for i in chosen)
        if direct or manual:
            details=f"Transfer {len(chosen)} filaments to account '{t.account.name}'? "
            if direct:details+="OrcaSlicer must stay closed. Existing user presets will not be overwritten. "
            if manual:details+="Your selection includes unconfirmed filaments; select only materials intended for this M1D. "
            if not messagebox.askyesno("Transfer selected filaments",details,parent=root):return
        transfer_status.set("Transferring selected filaments…");set_busy(True)
        try:
            a,r,csv_path,summary=migrate(state["candidates"],chosen,t,Path(output.get().strip()).expanduser(),state["warnings"],rename.get(),allproc.get(),direct)
            state["reports"]["transfer"]=(summary,r)
            with csv_path.open(encoding="utf-8-sig",newline="") as f:rows=list(csv.DictReader(f))
            # Status and names from actual converter output; skip unselected rows.
            installed=sum(x["status"]=="INSTALLED" for x in rows)
            exported=sum(x["status"]=="CONVERTED" for x in rows)
            skipped=len(chosen)-installed-exported
            transfer_status.set(f"{installed} installed · {exported} ready to import · {skipped} selected presets skipped. "+
                                ("Open Orca and verify the presets." if installed and not exported else "Import the ZIP using File → Import → Import Configs." if exported else "View the report for details."))
            show_report("transfer")
            # Existing target names are refreshed by migrate; no need for another conversion scan.
        except Exception as e:
            transfer_status.set("Transfer stopped. Check the output folder.");messagebox.showerror("Transfer failed",str(e),parent=root)
        finally:
            reset_repair("Preview again after the transfer.");set_busy(False)

    # Collect the configured system preset search locations.
    def system_paths():
        return [Path(orca_system.get().strip()).expanduser()] if orca_system.get().strip() else []

    # Populate the repair preview with proposed actions.
    def present_repair(account,plan,keep_position=False):
        state["repair_preview"]=(account,plan)
        state["reports"]["repair"]=(repair_preview(account,plan),None)
        scroll=rtree.yview() if keep_position else None
        focus=rtree.focus() if keep_position else ""
        rtree.delete(*rtree.get_children())
        state["repair_rows"]={}
        # Keep optional rows at the top, in stable order as their selection changes.
        order={"UPDATE":0,"COPY":1,"SKIP":2,"UNCHANGED":3}

        # Choose the ordering used to display repair items.
        def sort_key(r):
            return (0 if r.manual_allowed else 1,
                    0 if r.manual_allowed else order.get(r.action,4),
                    not m1d(r.name),r.name.casefold(),str(r.path))
        for i,r in enumerate(sorted(plan,key=sort_key)):
            iid=str(i)
            state["repair_rows"][iid]=r
            action={"UPDATE":"Will update","COPY":"Will copy","SKIP":"Cannot repair" if r.manual_selected else "Needs review" if r.manual_allowed else "Skipped","UNCHANGED":"Already compatible"}[r.action]
            use=("✓" if r.manual_selected else "□") if r.manual_allowed else ("Auto" if r.action in ("UPDATE","COPY") else "—")
            rtree.insert("","end",iid=iid,values=(use,bare(r.name),r.category.capitalize(),action),
                         tags=("ready" if r.action in ("UPDATE","COPY") else "review" if r.manual_allowed else "muted",))
        if scroll:rtree.yview_moveto(scroll[0])
        if focus in state["repair_rows"]:
            rtree.focus(focus);rtree.selection_set(focus)
        changes=sum(r.action in ("UPDATE","COPY") for r in plan)
        reviews=sum(r.manual_allowed and not r.manual_selected for r in plan)
        unchanged=sum(r.action=="UNCHANGED" for r in plan)
        repair_count.set(f"{changes} proposed · {reviews} optional · {unchanged} unchanged")
        repair_status.set("Preview only — select only M1D filaments. Checked and automatic repairs will be applied." if changes else
                          "No automatic changes needed. Check any M1D filaments marked Needs review." if reviews else "No automatic changes found. View details for any skipped presets.")
        update_buttons()

    # Build and display a read-only repair preview.
    def preview_repair():
        t=target()
        if not t:return
        reset_repair();repair_status.set("Checking installed OrcaSlicer presets…");set_busy(True)
        try:
            plan=plan_repairs(t.account,state["targets"],system_paths())
            present_repair(t.account,plan)
        except Exception as e:
            repair_status.set("Preview failed; no presets changed.");messagebox.showerror("Preview failed",str(e),parent=root)
        finally:set_busy(False)

    # Toggle the selected repair row where eligible.
    def toggle_repair(iid):
        cached=state.get("repair_preview")
        row=state["repair_rows"].get(iid)
        if state["busy"] or not cached or row is None or not row.manual_allowed:return
        account,plan=cached
        selected={r.path for r in plan if r.manual_allowed and r.manual_selected}
        if row.path in selected:selected.remove(row.path)
        else:selected.add(row.path)
        set_busy(True)
        try:
            # Rebuild the read-only plan and update the exact changes/count before Apply.
            new_plan=plan_repairs(account,state["targets"],system_paths(),selected)
            present_repair(account,new_plan,keep_position=True)
        except Exception as e:
            # Do not leave a stale plan available to apply after an unsuccessful refresh.
            reset_repair("Preview changed or could not be refreshed. Click Preview repair again.")
            messagebox.showerror("Review failed",str(e),parent=root)
        finally:set_busy(False)

    # Handle mouse selection in the repair table.
    def repair_click(event):
        if rtree.identify_region(event.x,event.y)=="cell" and rtree.identify_column(event.x)=="#1":
            iid=rtree.identify_row(event.y)
            if iid:rtree.focus(iid);rtree.selection_set(iid)
            toggle_repair(iid);return "break"
    rtree.bind("<Button-1>",repair_click)

    # Toggle the focused repair item from the keyboard.
    def repair_space(event):
        toggle_repair(rtree.focus());return "break"
    rtree.bind("<space>",repair_space)

    # Apply the selected repairs after user confirmation.
    def run_repair():
        cached=state.get("repair_preview");t=target()
        if not cached or not t or cached[0]!=t.account:return
        account,plan=cached
        changes=[r for r in plan if r.action in ("UPDATE","COPY")]
        if not changes:return
        if not output.get().strip():messagebox.showwarning("Output folder","Choose an output folder in Settings.",parent=root);return
        if windows_orca_running() is not False:
            messagebox.showwarning("Close OrcaSlicer","Completely close OrcaSlicer before applying the repair, then try again.",parent=root);return
        manual=sum(r.manual_selected for r in changes)
        if not messagebox.askyesno("Apply repair",f"Apply {len(changes)} reviewed changes in '{account.name}'? Backups will be created. "
                                +("Manually selected filaments may no longer appear on other printers. " if manual else "")+
                                "Keep OrcaSlicer closed until the repair finishes.",parent=root):return
        repair_status.set("Backing up and repairing presets…");set_busy(True)
        state["repair_preview"]=None
        state["repair_rows"]={}
        try:
            path,summary=apply_repairs(account,plan,Path(output.get().strip()).expanduser())
            state["reports"]["repair"]=(summary,path)
            match=re.search(r"Completed: (\d+) \| Failed: (\d+)",summary)
            done,failed=(int(match.group(1)),int(match.group(2))) if match else (0,0)
            repair_count.set(f"{done} repaired/copied · {failed} failed")
            repair_status.set("Repair finished. Reopen OrcaSlicer and verify your saved M1D printer." if not failed else "Some repairs failed. Read the details before trying again.")
            rtree.delete(*rtree.get_children())
            for line in summary.splitlines():
                m=re.match(r"\[(REPAIRED|COPIED|FAILED|UNCHANGED|SKIP)\] (filament|process): (.*)",line)
                if not m:continue
                action,category,name=m.groups();name=name.split(" | ",1)[0].split(" — ",1)[0]
                rtree.insert("","end",values=("—",bare(name),category.capitalize(),action.capitalize()),tags=("ready" if action in ("REPAIRED","COPIED") else "error" if action=="FAILED" else "muted",))
            show_report("repair")
        except Exception as e:
            repair_status.set("Repair stopped. Preview again; check the backup/report folder.");messagebox.showerror("Repair stopped",str(e),parent=root)
        finally:set_busy(False)

    # Open the migration preferences dialog.
    def settings():
        dialog=tk.Toplevel(root);dialog.title("Settings");dialog.geometry("760x435");dialog.minsize(620,400);dialog.transient(root.winfo_toplevel() if parent is not None else root);dialog.grab_set()
        dialog.columnconfigure(1,weight=1)
        variables=[(orca,tk.StringVar(value=orca.get())),(output,tk.StringVar(value=output.get())),
                   (system,tk.StringVar(value=system.get())),(orca_system,tk.StringVar(value=orca_system.get()))]
        ttk.Label(dialog,text="Folders",style="Section.TLabel",padding=(14,12,0,8)).grid(row=0,column=0,columnspan=3,sticky="w")
        for i,((orig,tmp),label) in enumerate(zip(variables,["Orca configuration","Reports and exports","Sovol system profiles (optional)","Orca system profiles (optional)"]),1):
            ttk.Label(dialog,text=label).grid(row=i,column=0,sticky="w",padx=(14,6),pady=6)
            ttk.Entry(dialog,textvariable=tmp).grid(row=i,column=1,sticky="ew",pady=6)
            b=ttk.Frame(dialog);b.grid(row=i,column=2,sticky="w",padx=(6,14))
            button(b,text="Folder…",command=lambda var=tmp:browse_value(var,"dir",dialog)).pack(side="left")
            if orig is system:button(b,text="File…",command=lambda var=tmp:browse_value(var,"file",dialog)).pack(side="left",padx=(3,0))
        ttk.Separator(dialog).grid(row=5,column=0,columnspan=3,sticky="ew",padx=14,pady=10)
        ttk.Label(dialog,text="Advanced transfer options",style="Section.TLabel").grid(row=6,column=0,columnspan=3,sticky="w",padx=14)
        rename_tmp=tk.BooleanVar(value=rename.get());restrict_tmp=tk.BooleanVar(value=not allproc.get())
        ttk.Checkbutton(dialog,text="Rename conflicting names instead of skipping",variable=rename_tmp).grid(row=7,column=0,columnspan=3,sticky="w",padx=14,pady=(6,3))
        ttk.Checkbutton(dialog,text="Preserve old exact-name process restrictions (may hide filaments)",variable=restrict_tmp).grid(row=8,column=0,columnspan=3,sticky="w",padx=14,pady=3)
        ttk.Label(dialog,text="Leave optional folders empty unless a required parent preset cannot be found.",style="Subtle.TLabel",wraplength=680).grid(row=9,column=0,columnspan=3,sticky="w",padx=14,pady=6)
        bar=ttk.Frame(dialog,padding=14);bar.grid(row=10,column=0,columnspan=3,sticky="ew")
        button(bar,text="Cancel",command=dialog.destroy).pack(side="right")

        # Save the selected migration preferences.
        def save_settings():
            old_orca=orca.get();old_source=system.get();old_orsys=orca_system.get()
            for orig,tmp in variables:orig.set(tmp.get().strip())
            rename.set(rename_tmp.get());allproc.set(not restrict_tmp.get())
            dialog.destroy()
            if orca.get()!=old_orca:refresh_targets()
            elif orca_system.get()!=old_orsys:reset_repair("System profile folder changed. Preview again.")
            if system.get()!=old_source:invalidate_source()
            update_buttons()
        button(bar,text="Save settings",style="Primary.TButton",command=save_settings).pack(side="right",padx=(0,8))

    source.trace_add("write",invalidate_source)
    target_combo.bind("<<ComboboxSelected>>",target_changed)

    # Initialize the default migration selections and interface state.
    def initialize():
        refresh_targets()
        if source.get().strip():scan_source(quiet=True)

    # Refresh migration widget colors using the current theme.
    def recolor(new_palette):
        if palette is not None:palette.update(new_palette)
        for tree in trees:
            for tag,color in (("ready",new_palette["fg"]),("review",new_palette["warning"]),("muted",new_palette["muted"]),("error",new_palette["warning"])):tree.tag_configure(tag,foreground=color)
    if parent is not None:
        # The host owns the single event loop and navigation. Re-scan each time the page is entered.
        return root, initialize, lambda:state["busy"], recolor
    root.after(80,initialize)
    root.mainloop()
    return 0

if __name__=="__main__":
    try:
        sys.exit(cli(sys.argv[1:]) if len(sys.argv)>1 else gui())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:
        print(f"Migration failed: {e}",file=sys.stderr)
        sys.exit(1)
