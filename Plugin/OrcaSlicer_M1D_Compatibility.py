# /// script
# requires-python = ">=3.10"
# dependencies = []
# [tool.orcaslicer.plugin]
# name = "OrcaSlicer-M1D Compatibility Plugin"
# description = "Sovol M1D compatibility for OrcaSlicer; native network export; supervised beta testing."
# version = "0.2.0-beta.5"
# ///
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe
"""Independent candidate-rendering core plus documented OrcaSlicer host adapter."""
from __future__ import annotations
import argparse
from array import array
import itertools
import bisect
import collections
import csv
import dataclasses
import datetime
import json
import math
import hashlib
import tempfile
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback

VERSION = "0.2.0-beta.5"
TARGETS = ("2.5.4", "2.5.5")
TARGET = " / ".join(TARGETS)
TESTER_BUILD = True
STANDBY = 130
LEAD = 20
KEEP_HOT = 60
MODE_FOOTER = {"Multi":"MULTI_NOZZLE_PRINT", "Single":"SINGLE_NOZZLE_PRINT",
               "Copy":"COPY_PRINT", "Mirror":"MIRROR_PRINT"}
WIDTH = {"Single":360, "Copy":178, "Mirror":138}
MAX_LOG = 10 * 1024 * 1024
LOG_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "OrcaSlicer-M1D" / "logs"
PREF_PATH = LOG_DIR.parent / "preferences.json"
FILAMENT_WARNING = "All printed objects must use Filament 1 (marked as 1 in the filament list). Filament painting is not permitted. THERE IS NO TOOL VALIDATION"

# ============================================================
# USER PREFERENCES
# ============================================================

# Load saved preferences or return defaults if unavailable.
def load_preferences(path):
    try:
        data=json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data,dict) else {}
    except (OSError,ValueError):
        return {}

# Determine whether print mode reminders are enabled.
def load_reminders(path):
    return load_preferences(path).get("mode_reminders",True) is not False

# Save preference updates atomically without dropping existing settings.
def save_preferences(path,**changes):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    data=load_preferences(path);data.update(changes)
    temp=None
    try:
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False) as f:
            temp=Path(f.name);json.dump(data,f);f.flush();os.fsync(f.fileno())
        os.replace(temp,path)
    finally:
        if temp is not None and temp.exists():temp.unlink()

# Persist the user's print mode reminder preference.
def save_reminders(path,enabled):
    save_preferences(path,mode_reminders=bool(enabled))


# ============================================================
# VALIDATION AND THERMAL SETTINGS
# ============================================================

class ReviewError(ValueError):
    pass

@dataclasses.dataclass(frozen=True)
class ThermalSettings:
    lead: float = LEAD
    keep_hot: float = KEEP_HOT
    standby: float = STANDBY

    # Validate the configured heating and timing values.
    def __post_init__(self):
        for name in ("lead","keep_hot","standby"):
            value=getattr(self,name)
            if type(value) not in (int,float) or not math.isfinite(value) or value<0:
                raise ReviewError("Thermal settings must be finite nonnegative numbers")
        if self.standby<=0:
            raise ReviewError("Standby temperature must be positive; zero is reserved for shutdown")

    # Identify thermal settings that may produce unexpected timing.
    def warnings(self):
        return ["Preheat lead exceeds keep-hot threshold; actual lead may be shorter."] if self.lead>self.keep_hot else []

# Load saved heating settings using safe defaults when needed.
def load_thermal(path):
    try: return ThermalSettings(**load_preferences(path).get("thermal",{}))
    except (TypeError,ValueError): return ThermalSettings()

# ============================================================
# PRINT MODE STATE
# ============================================================

@dataclasses.dataclass(frozen=True)
class Selection:
    mode: str = "Multi"
    tool: int = 0

    # Validate the selected print mode and physical tool.
    def __post_init__(self):
        if self.mode not in MODE_FOOTER or type(self.tool) is not int or not 0 <= self.tool <= 6:
            raise ReviewError("Invalid mode or tool")
        if self.mode == "Multi" and self.tool != 0:
            raise ReviewError("Multi has no manual tool")
        if self.mode in ("Copy", "Mirror") and self.tool == 0:
            raise ReviewError("Select a right-side tool")

    # Choose a valid default tool for the requested print mode.
    @classmethod
    def default(cls, mode):
        return cls(mode, 1 if mode in ("Mirror", "Copy") else 0)

@dataclasses.dataclass
class ModeState:
    profile: str = ""
    selection: Selection = dataclasses.field(default_factory=Selection)
    enabled: bool = True
    revision: int = 0
    slice_revision: int = -1
    count: int | None = None
    version: str = "Not detected until export"
    thermal: ThermalSettings = dataclasses.field(default_factory=ThermalSettings)
    progress: dict | None = None
    show_statistics: bool = False
    last_statistics: dict | None = None
    export_token: object | None = None
    revision_experiment: dict | None = None
    revision_busy: bool = False
    geometry_experiment: dict | None = None
    geometry_busy: bool = False
    process_busy: bool = False
    nozzle_busy: bool = False
    nozzle_controls: bool = False
    pipeline_status: str = ""
    pipeline_warning: str = ""
    pipeline_can_repair: bool = False
    pipeline_busy: bool = False
    auto_pipeline: bool = False
    pipeline_auto_attempt: tuple | None = None
    pipeline_notices: list = dataclasses.field(default_factory=list)
    pipeline_result: str = ""
    pipeline_identity: tuple | None = None
    pipeline_reported: set = dataclasses.field(default_factory=set)
    nozzle_sessions: dict = dataclasses.field(default_factory=dict)
    nozzle_errors: dict = dataclasses.field(default_factory=dict)
    nozzle_verified: dict = dataclasses.field(default_factory=dict)
    nozzle_feedback: dict = dataclasses.field(default_factory=dict)
    nozzle_view: dict = dataclasses.field(default_factory=dict)
    nozzle_status: str = ""
    exploratory_process_status: str = ""
    exploratory_process_busy: bool = False
    assignment_result: str = ""
    filename_recovery_status: str = ""
    filename_failed: tuple | None = None
    auto_geometry: dict | None = None
    managed_geometry: bool = True
    managed_sessions: dict = dataclasses.field(default_factory=dict)
    managed_errors: dict = dataclasses.field(default_factory=dict)
    control_revision: int = 0
    diagnostic_notifications: bool = True
    slicing_notifications: bool = True
    notices: list = dataclasses.field(default_factory=list)
    notice_seen: set = dataclasses.field(default_factory=set)

    # Mark the current slice or managed state as needing a refresh.
    def invalidate(self):
        self.progress=None
        self.last_statistics=None
        self.revision += 1
        self.slice_revision = -1

    # Reset mode state when the active printer profile changes.
    def set_profile(self, name, count=None):
        if name != self.profile:
            self.profile = name
            self.pipeline_status="";self.pipeline_warning="";self.pipeline_can_repair=False;self.pipeline_result="";self.pipeline_identity=None;self.pipeline_auto_attempt=None
            self.nozzle_view={};self.nozzle_status="";self.exploratory_process_status=""
            self.selection = Selection()
            self.control_revision += 1
            self.invalidate()
        self.count = count

    # Change the print mode and reset dependent selections.
    def set_mode(self, mode):
        if mode != self.selection.mode:
            self.selection = Selection.default(mode)
            self.control_revision += 1
            self.invalidate()

    # Update the selected physical tool for the active mode.
    def set_tool(self, tool):
        choice = Selection(self.selection.mode, tool)
        if choice != self.selection:
            self.selection = choice
            self.control_revision += 1
            self.invalidate()

# Experimental active-preset edits: only the known M1D geometry, no model mutations.
REVISION_PREFIX="; M1D_SLICE_REVISION: "
CYCLE_PREFIX="; M1D_SLICE_CYCLE: "
BED_KEYS=("printable_area","extruder_printable_area","bed_exclude_area","machine_start_gcode")

# ============================================================
# PRINTABLE AREA AND SLICE REVISION
# ============================================================

# Format a rectangular bed boundary for the requested X range.
def rect(x0,x1):
    return f"{x0}x0,{x1}x0,{x1}x300,{x0}x300"

FULL_BED=rect(0,360)
MULTI_TOOLS="#".join([rect(0,300)]+[rect(60,360)]*6)
SINGLE_TOOLS="#".join([FULL_BED]*7)
UNKNOWN_GEOMETRY="Unknown M1D geometry; automatic edits refused"

# Remove known revision markers without changing other start G-code.
def strip_revision_markers(value):
    """Remove only complete known plugin comment lines, preserving other bytes."""
    canonical_start(value)
    if "\n" in value or "\r" in value:
        parts=re.split(r"(\r\n|\r|\n)",value)
    else:
        # Serialized newlines consume the final slash of an odd run only.
        parts=[];pos=0
        for match in re.finditer(r"(\\+)[nr]",value):
            if match.start()<pos: continue
            if len(match[1])%2:
                start=match.end()-2;end=match.end()
                if value[start:end]==r"\r" and value[end:end+2]==r"\n":end+=2
                parts.extend([value[pos:start],value[start:end]])
                pos=end
        parts.append(value[pos:])
    keep=[];removed=[]
    for i in range(0,len(parts),2):
        line=parts[i]; ending=parts[i+1] if i+1<len(parts) else ""
        if re.fullmatch(r"; M1D_SLICE_REVISION: (?:[1-9][0-9]*|[0-9a-fA-F]{32})",line) or re.fullmatch(r"; M1D_SLICE_CYCLE: [1-9][0-9]*",line):
            removed.append(line)
        else: keep.extend([line,ending])
    clean="".join(keep)
    if any(p.strip() in clean for p in (REVISION_PREFIX,CYCLE_PREFIX)):
        raise ReviewError("Unrecognized revision comment; discard old preset edits manually")
    return clean,removed

# Recover original stock geometry from verified managed values.
def recover_geometry_baseline(current,*,manual=False):
    own,full=current
    if any(own[k]!=full[k] for k in BED_KEYS[:3]):
        raise ReviewError("Preset and effective geometry differ")
    clean,markers=strip_revision_markers(own["machine_start_gcode"])
    excluded=own["bed_exclude_area"]
    no_exclusion=excluded in ("","0x0")
    known_exclusions={v for x in (178,138,140) for v in (rect(x,360),rect(x,360)+f",{x}x0")}
    nozzle=own["extruder_printable_area"]
    known=(own["printable_area"]==FULL_BED and
           ((nozzle==MULTI_TOOLS and (no_exclusion or excluded in known_exclusions))
            or (nozzle in (SINGLE_TOOLS,"") and (no_exclusion or (markers and excluded in known_exclusions)))))
    if not known and not manual: raise ReviewError(UNKNOWN_GEOMETRY)
    target=dict(own,printable_area=FULL_BED,extruder_printable_area=MULTI_TOOLS,
                bed_exclude_area=excluded if no_exclusion else "0x0",machine_start_gcode=clean)
    return (target,{k:target[k] for k in BED_KEYS[:3]}),markers


# Normalize a native bed point representation into a preset string.
def point_string(value):
    if isinstance(value,str): return value
    if isinstance(value,(list,tuple)):
        if not value: return ""
        if all(isinstance(pt,(list,tuple)) and len(pt)==2 and all(type(v) in (int,float) and math.isfinite(v) for v in pt) for pt in value):
            return ",".join(f"{num(x)}x{num(y)}" for x,y in value)
        if all(isinstance(pt,str) for pt in value):
            return ("," if all(re.fullmatch(r"-?[0-9.]+x-?[0-9.]+",pt) for pt in value) else "#").join(value)
        if all(isinstance(pt,(list,tuple)) for pt in value): return "#".join(point_string(pt) for pt in value)
    raise ReviewError("Unsupported bed geometry representation; no preset changes made")

# Read the geometry fields needed for comparison.
def read_bed_values(preset):
    result={key:point_string(preset.config_value(key)) for key in BED_KEYS[:3]}
    start=preset.config_value("machine_start_gcode")
    if not isinstance(start,str): raise ReviewError("Cannot read existing start G-code")
    result["machine_start_gcode"]=start
    return result

# Normalize line endings in the original start G-code.
def canonical_start(value):
    if not isinstance(value,str): raise ReviewError("Cannot read existing machine start G-code")
    # Only normalize line endings. Do not trim or ignore non-marker content.
    return value.replace("\r\n","\n").replace("\r","\n")

# Add a validated revision marker to the original start G-code.
def revision_start(base,token,cycle="1"):
    if REVISION_PREFIX.strip() in base or CYCLE_PREFIX.strip() in base:
        raise ReviewError("Existing revision marker: discard old experimental preset edits first")
    if not re.fullmatch(r"[1-9][0-9]*",str(token)) or not 1<=int(token)<=20 or not re.fullmatch(r"[1-9][0-9]*",str(cycle)):
        raise ReviewError("Invalid slice revision counter")
    # Orca 2.5.4 config_value returns a *serialized* string, not raw text:
    # e.g. G28\nSTART_PRINT\n (literal backslash+n). Its preset transaction
    # returns the same representation. Preserve it byte for byte.
    # Keep raw newline support for a host that exposes genuinely raw strings.
    if "\r" in base or "\n" in base:
        newline="\r\n" if "\r\n" in base else "\n"
        ends_line=base.endswith(("\n","\r"))
    else:
        newline=r"\n"
        # Odd number of consecutive backslashes before the final n means
        # an encoded newline, not a literal escaped backslash followed by n.
        trailing=re.search(r"(\\+)[nr]$",base)
        ends_line=bool(trailing and len(trailing[1])%2==1)
    return base+("" if ends_line else newline)+REVISION_PREFIX+str(token)+newline+CYCLE_PREFIX+str(cycle)+newline

# Choose the next revision token and cycle.
def next_revision(path):
    data=load_preferences(path)
    val=data.get("slice_revision_counter",0)
    cycle=data.get("slice_revision_cycle")
    if type(val) is not int or val<0: raise ReviewError("Invalid saved revision counter")
    if cycle is None:
        # Migrate older monotonically increasing counters.
        cycle=val//20+1;val=val%20
    if type(cycle) is not int or cycle<1 or val>20: raise ReviewError("Invalid saved revision cycle")
    if val==20: val=1;cycle+=1
    else: val+=1
    save_preferences(path,slice_revision_counter=val,slice_revision_cycle=cycle)
    return str(val),str(cycle)


# Capture the mode and revision state used to detect stale exports.
def revision_signature(state):
    return (state.selection,state.thermal,state.control_revision)

# Check that sliced revision metadata matches the expected state.
def require_slice_revision(text,experiment,profile,signature):
    if not experiment and REVISION_PREFIX.strip() not in text and CYCLE_PREFIX.strip() not in text: return
    lines=text.splitlines()
    markers=[l.strip() for l in lines if l.strip().startswith((REVISION_PREFIX.strip(),CYCLE_PREFIX.strip()))]
    if experiment and experiment["profile"]==profile:
        if experiment.get("pending") or experiment.get("error") or experiment.get("signature")!=signature:
            raise ReviewError("Experimental slice revision is stale; restore or verify the preset before export")
        start=next((i for i,l in enumerate(lines) if l.strip()=="; EXECUTABLE_BLOCK_START"),-1)
        end=next((i for i,l in enumerate(lines) if l.strip()=="; EXECUTABLE_BLOCK_END"),-1)
        expected=[REVISION_PREFIX+experiment["token"],CYCLE_PREFIX+experiment["cycle"]]
        found=[l.strip() for l in lines[start+1:end] if l.strip().startswith((REVISION_PREFIX.strip(),CYCLE_PREFIX.strip()))]
        if markers!=expected or not 0<=start<end or found!=expected:
            raise ReviewError("Experimental revision marker missing or stale; reslice all plates")
    elif markers or any(prefix.strip() in config_from(lines).get("machine_start_gcode","") for prefix in (REVISION_PREFIX,CYCLE_PREFIX)):
        raise ReviewError("Unowned experimental revision marker; discard printer preset edits and reslice")

# Compare embedded slice geometry with the expected managed values.
def require_managed_geometry(config, experiment, profile, signature):
    # Compare the actual slice's embedded config rather than a live worker UI read.
    if (not experiment or not experiment.get("managed") or experiment["profile"]!=profile
            or experiment.get("error") or experiment.get("signature")!=signature):
        raise ReviewError("Automatic geometry not verified for this slice; wait for controls and reslice")
    for key,expected in experiment["applied"][1].items():
        if config.get(key)!=expected:
            raise ReviewError("Sliced geometry differs from verified preset: "+key+"; reslice")

# Generate warnings from the actual exported slice rather than UI events.
def file_export_advisories(text,config,auto,profile,signature,managed,observed,geometry_busy=False):
    """Diagnose the submitted file; UI selection/slice events are never plate IDs."""
    warnings=[]
    # A global SliceStarted event does not establish the exported plate.
    # Do not warn solely because an unrelated plate was edited/selected.
    if not observed and not managed:
        warnings.append("Slice freshness not observed; check that the exported plate is current.")
    if managed:
        try:
            if geometry_busy: raise ReviewError("Automatic geometry update pending")
            require_managed_geometry(config,auto,profile,signature)
        except ReviewError as e:
            warnings.append(str(e)+" (geometry unverified; inspect the exported plate)")
    elif signature[0].mode!="Multi":
        warnings.append("Automatic geometry disabled; verify the selected mode's printable area.")
    try:
        require_slice_revision(text,auto if managed else None,profile,signature)
    except ReviewError as e:
        warnings.append(str(e)+" (revision advisory; reslicing recommended)")
    return warnings

# ============================================================
# PRINTER AND FILAMENT ASSIGNMENTS
# ============================================================

# Identify a printer profile by its M1D name.
def is_m1d(name):
    return "m1d" in str(name).casefold()

PROCESS_FILAMENT_KEYS={
    "support_filament":"Support / raft base",
    "support_interface_filament":"Support interface",
    "outer_wall_filament_id":"Outer walls",
    "inner_wall_filament_id":"Inner walls",
    "sparse_infill_filament_id":"Sparse infill",
    "internal_solid_filament_id":"Internal solid infill",
    "top_surface_filament_id":"Top surface",
    "bottom_surface_filament_id":"Bottom surface",
}

# Convert a native filament assignment to a nonnegative integer.
def filament_number(value):
    # Native APIs may return numbers or serialized scalar strings. Default (0)
    # inherits the object/current filament; it need not be overridden.
    if type(value) is int and value>=0:return value
    if isinstance(value,str) and re.fullmatch(r"[0-9]+",value.strip()):return int(value)
    return None

# Find process features assigned to incompatible logical filaments.
def process_filament_issues(config):
    return {key:n for key in PROCESS_FILAMENT_KEYS
            if (n:=filament_number(config.get(key))) is not None and n>1}

ASSIGNMENT_RULE = "In Single, Mirror, or Copy Mode you must only use the first filament in your filament list."

# Format incompatible feature assignments for display.
def assignment_description(issues):
    return "; ".join(f"{PROCESS_FILAMENT_KEYS[k]}: Filament {v}" for k,v in issues.items())

# ============================================================
# LEGACY FILENAME RECOVERY
# ============================================================

# Return the legacy filename suffix for a selection.
def mode_filename_suffix(selection):
    if selection.mode=="Multi":return "_Multi"
    if selection.mode=="Single":return f"_Single_T{selection.tool}"
    return f"_{selection.mode}_T0-T{selection.tool}"

# Separate the filename template from its extension.
def split_filename_template(value):
    if not isinstance(value,str) or not value.strip() or any(c in value for c in ("\n","\r","\0")):
        raise ReviewError("Filename template is unavailable or not a single line")
    m=re.search(r"\.gcode(?:\.3mf)?$",value,re.I)
    return (value[:m.start()],value[m.start():]) if m else (value,"")

# Reconstruct an old plugin-managed filename for recovery only.
def filename_with_suffix(base,selection):
    """Reconstruct legacy journal values for recovery only; not used for new names."""
    stem,ext=split_filename_template(base)
    suffix=mode_filename_suffix(selection)
    if stem.endswith(suffix):return base
    if re.search(r"_(?:Multi|Single_T[0-6]|(?:Copy|Mirror)_T0-T[1-6])$",stem,re.I):
        raise ReviewError("Existing mode suffix is not owned by this plugin; edit the filename template manually")
    # A suffix after a closing template delimiter is literal, as in Orca's documented templates.
    if re.search(r"\.[A-Za-z0-9]+$",stem) and not ext:
        raise ReviewError("Unrecognized filename extension; append mode manually")
    return stem+suffix+ext

# ============================================================
# SLICER CONFIGURATION AND NOZZLE SETTINGS
# ============================================================

# Extract embedded slicer settings from the G-code.
def config_from(lines):
    config = {}
    inside = False
    for line in lines:
        if line.strip() == "; CONFIG_BLOCK_START":
            inside = True
        elif line.strip() == "; CONFIG_BLOCK_END":
            inside = False
        elif inside and line.startswith("; ") and " = " in line:
            key, value = line[2:].split(" = ", 1)
            config[key] = value.strip()
    return config

# Parse and validate a numeric setting vector.
def numeric_array(config, key):
    try:
        values = [float(x) for x in config[key].split(",")]
    except (KeyError, ValueError):
        raise ReviewError("Missing or invalid " + key)
    if not values or not all(math.isfinite(x) and 0 < x for x in values):
        raise ReviewError("Invalid nozzle targets in " + key)
    return values

# Exploratory physical configuration remains distinct from logical slicing slots.
NOZZLE_KEYS = ("nozzle_diameter", "min_layer_height", "max_layer_height")
WIDTH_KEYS = ("line_width", "initial_layer_line_width", "outer_wall_line_width",
              "inner_wall_line_width", "sparse_infill_line_width",
              "internal_solid_infill_line_width", "top_surface_line_width", "support_line_width",
              "bridge_line_width", "skeleton_infill_line_width", "skin_infill_line_width")
FEATURE_KEYS = tuple(k for k in PROCESS_FILAMENT_KEYS if k.endswith("_filament_id"))
EX_PROCESS_KEYS = WIDTH_KEYS + FEATURE_KEYS + ("infill_combination", "infill_combination_max_layer_height",
    "layer_height", "initial_layer_print_height")

# Read the seven native nozzle values or reject an invalid vector.
def nozzle_vector(value, key="nozzle_diameter"):
    if isinstance(value,str): value=value.split(",")
    if not isinstance(value,(list,tuple)) or len(value)!=7:
        raise ReviewError(key+" must contain seven values")
    try:
        if any(isinstance(v,bool) for v in value): raise ValueError()
        result=tuple(float(v) for v in value)
    except (ValueError,TypeError,OverflowError):
        raise ReviewError("Invalid "+key)
    if any(not math.isfinite(v) or v<0 or (key=="nozzle_diameter" and v==0) for v in result):
        raise ReviewError("Invalid "+key)
    return result

# Validate physical nozzle diameters and layer-height limits.
def physical_nozzle_config(data):
    if not isinstance(data,dict) or "nozzle_diameter" not in data or any(k not in NOZZLE_KEYS for k in data):
        raise ReviewError("Invalid nozzle configuration")
    result={k:nozzle_vector(v,k) for k,v in data.items()}
    if "min_layer_height" in result and "max_layer_height" in result:
        if any(a>b and b>0 for a,b in zip(result["min_layer_height"],result["max_layer_height"])):
            raise ReviewError("Minimum layer height exceeds maximum")
    return result

# Calculate general layer-height recommendations for a nozzle diameter.
def standard_layer_limits(diameters):
    d=nozzle_vector(diameters)
    # Orca's documented general 20–80% range; defaults, not a calibration.
    return {"min_layer_height":tuple(round(v*.2,8) for v in d),
            "max_layer_height":tuple(round(v*.8,8) for v in d)}

# Identify incompatible physical nozzle diameters in paired modes.
def paired_mismatch(physical, choice):
    if not physical or choice.mode not in ("Copy","Mirror"):return None
    sizes=physical["nozzle_diameter"]
    if sizes[0]==sizes[choice.tool]:return None
    return {"left":sizes[0],"right":sizes[choice.tool],"tool":choice.tool}

# Map physical nozzle configuration to logical slicing slots.
def effective_nozzle_config(physical, selection):
    result=physical_nozzle_config(physical)
    if selection.mode=="Single":
        # Orca still slices Filament 1 / logical T0; firmware tool is selected after slicing.
        result={k:(v[selection.tool],)+v[1:] for k,v in result.items()}
    return result

# Check the sliced nozzle configuration against the selected mode.
def nozzle_export_check(config, choice, physical=None):
    # Only enforce actual incompatible nozzle mappings, not paint/model validation.
    if "nozzle_diameter" not in config:
        if physical: raise ReviewError("Missing embedded nozzle sizes; reslice before exploratory export")
        return []
    embedded=nozzle_vector(config["nozzle_diameter"])
    if physical:
        expected=effective_nozzle_config(physical,choice)
        for k,values in expected.items():
            if (k=="nozzle_diameter" or k in config) and (k not in config or nozzle_vector(config[k],k)!=values):
                raise ReviewError("Embedded "+k+" differs from intended nozzle configuration; reslice all plates")
        sizes=physical["nozzle_diameter"]
    else:
        sizes=embedded
    if choice.mode in ("Copy","Mirror") and sizes[0]!=sizes[choice.tool]:
        raise ReviewError("Selected paired nozzles have different diameters; preview is available, but use matching nozzles for printable export")
    if choice.mode=="Single" and embedded[0]!=sizes[choice.tool]:
        raise ReviewError("Logical Filament 1 nozzle differs from selected physical nozzle; apply physical tool configuration and reslice")
    notes=["Mixed nozzle slicing configuration: "+",".join(f"{v:g}" for v in embedded)] if len(set(embedded))>1 else []
    if physical:
        notes.extend("Embedded "+k+" absent; only native preset readback available" for k in physical if k not in config)
    return notes

PIPELINE_NAME = "M1D G-code Processing"
OBSOLETE_PIPELINES = ("M1D G-code Review", "M1D G-code Review (development)")

# ============================================================
# SLICING PIPELINE AND PROCESS SETTINGS
# ============================================================

# Parse supported native pipeline value formats without guessing.
def pipeline_names(value):
    """Accept native list or unambiguous serialized string vector; never guess."""
    if isinstance(value,str):
        if not value.strip():return ()
        # Escaped or malformed values are deliberately not writable.
        if any(c in value for c in ('\\','\r','\n','\x00')):return None
        try:
            names=next(csv.reader([value],delimiter=";",quotechar='"',strict=True))
        except (csv.Error,StopIteration):return None
    elif isinstance(value,(list,tuple)):names=list(value)
    else:return None
    if any(not isinstance(n,str) or not n or n.strip()!=n or
           any(ord(c)<32 or c in ('"','\\') for c in n) for n in names):return None
    return tuple(names)

# Classify the presence of the required M1D pipeline entry.
def pipeline_selection_status(value):
    names=pipeline_names(value)
    if names is None:return "unknown"
    if names.count(PIPELINE_NAME)==1 and not any(n in OBSOLETE_PIPELINES for n in names):return "selected"
    if PIPELINE_NAME in names or any(n in OBSOLETE_PIPELINES for n in names):return "duplicate/obsolete"
    return "missing"

# Replace obsolete or duplicate M1D entries while preserving unrelated plugins.
def corrected_pipeline(names):
    if names is None:raise ReviewError("Pipeline list unavailable")
    corrected=[]
    for name in names:
        if name==PIPELINE_NAME or name in OBSOLETE_PIPELINES:
            if PIPELINE_NAME not in corrected:corrected.append(PIPELINE_NAME)
        else:corrected.append(name)
    if PIPELINE_NAME not in corrected:corrected.append(PIPELINE_NAME)
    return tuple(corrected)

# Serialize the corrected pipeline in its native representation.
def serialize_pipeline(names):
    if pipeline_names(names)!=tuple(names):raise ReviewError("Unsupported pipeline names")
    return ";".join('"'+name+'"' for name in names)

# Accept only supported scalar process setting values.
def process_scalar(value):
    if isinstance(value,bool):return "1" if value else "0"
    if isinstance(value,(int,float,str)):return str(value).strip()
    return None

# Build proposed process changes for optional mixed-nozzle controls.
def process_edit_plan(values, options, reference):
    if not isinstance(options,dict):raise ReviewError("Invalid process options")
    changes={}
    if options.get("convert") is True:
        reference=float(reference)
        if not math.isfinite(reference) or reference<=0:raise ReviewError("Enter original reference nozzle diameter")
        for key in WIDTH_KEYS:
            val=process_scalar(values.get(key))
            if val is None or val.endswith("%"):continue
            try: width=float(val)
            except ValueError:continue
            if math.isfinite(width) and width>0:changes[key]=f"{width/reference*100:.8g}%"
    for key in FEATURE_KEYS:
        if key in options and options[key] is not None:
            val=filament_number(options[key])
            if val is None or val>7:raise ReviewError("Choose Default or Filament 1–7")
            changes[key]=str(val)
    if options.get("combination") in ("0","1"):
        changes["infill_combination"]=options["combination"]
    maximum=options.get("combination_max")
    if maximum not in (None,""):
        maximum=str(maximum).strip()
        if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)%?",maximum):
            raise ReviewError("Combined infill maximum must be mm or percentage")
        changes["infill_combination_max_layer_height"]=maximum
    for key in changes:
        if values.get(key) is None:raise ReviewError(key+" is unavailable in the active process")
    return {k:v for k,v in changes.items() if not scalar_equal(values[k],v)}

# Compare native scalar values using their supported representations.
def scalar_equal(a,b):
    a,b=process_scalar(a),process_scalar(b)
    if a==b:return True
    if a is None or b is None or a.endswith("%")!=b.endswith("%"):return False
    try:return math.isclose(float(a.rstrip("%")),float(b.rstrip("%")),rel_tol=1e-7,abs_tol=1e-9)
    except ValueError:return False

# ============================================================
# G-CODE COMMAND HELPERS
# ============================================================

# Strip comments and whitespace from one G-code line.
def cmd(line):
    return line.split(";",1)[0].strip()

# Format a number compactly for G-code output.
def num(value):
    return format(value, "g")

# Build a tool-specific heating command with an optional wait.
def heater(t, temp, wait=False):
    return f"M{'109' if wait else '104'} S{num(temp)} T{t}"

# Build part-cooling fan routing for the selected tool.
def fan(t):
    return ["SET_FAN_SPEED FAN=fan1 SPEED=" + ("0" if t == 0 else "1"),
            "SET_FAN_SPEED FAN=fan0 SPEED=" + ("1" if t == 0 else "0")]

# Motion estimate used only for offline review, not validated printer control.
WORD = re.compile(r"([XYZEFSP])\s*(-?(?:\d+(?:\.\d*)?|\.\d+))", re.I)
TOOL = re.compile(r"T([0-6])")
TEMP = re.compile(r"M10[49]\b")
PREHEAT = re.compile(r"M104\s+S[\d.]+\s+T\d+\s*;\s*preheat T\d+ time:",re.I)
COOLDOWN = re.compile(r"M104\s+S[\d.]+\s+T\d+\s*;.*cooldown",re.I)
UNTARGETED = re.compile(r"M104\s+S([\d.]+)$")
NATIVE_LAYER_TEMP = re.compile(r"M104\s+S([0-9]+(?:\.[0-9]+)?)\s+T([0-6])\s*;\s*set nozzle temperature")

# ============================================================
# NATIVE TEMPERATURE TRANSITIONS
# ============================================================

# Recognize the observed native second-layer temperature transition.
def native_layer_tool(line, layer, inside, later):
    """Recognize the observed Orca second-layer target change, not arbitrary overrides."""
    m=NATIVE_LAYER_TEMP.fullmatch(line.strip())
    if m is not None and layer==2 and not inside and float(m[1])==later[int(m[2])]:
        return int(m[2])
    return None

# Recognize an implicit tool temperature change in a known native format.
def native_implicit_layer_command(line,layer,active,inside,later):
    """Observed Orca single-used-tool format in Multi: no T parameter.
    Resolve only the known layer-two profile transition, outside toolchanges."""
    if active is None or layer!=2 or inside: return None
    m=re.fullmatch(r"M104\s+S([0-9]+(?:\.[0-9]+)?)\s*;\s*set nozzle temperature",line.strip())
    if m and float(m[1])==later[active]:
        return heater(active,float(m[1]))+" ; set nozzle temperature"
    return None

# Read the configured normal-layer target for the requested tool.
def native_layer_temperature(line,layer,active,inside,later):
    return active is not None and native_layer_tool(line,layer,inside,later)==active

# Check whether an active heater command matches a known profile temperature.
def profile_matched_active_heater(line,layer,active,inside,initial,later):
    if inside or active is None or layer<1 or PREHEAT.match(line) or COOLDOWN.match(line):
        return False
    m=re.fullmatch(r"M104 S([0-9]+(?:\.[0-9]+)?) T([0-6])",cmd(line))
    return bool(m and int(m[2])==active and float(m[1])==(initial if layer==1 else later)[active])

# Record original layer-temperature transitions for independent validation.
def native_layer_temperature_anchors(lines,later,*,include_inactive=False,initial=None):
    # Record the original command, layer and relative unmanaged-command position.
    # Inserted heater/fan/synchronization commands cannot move an original transition.
    inside_block=False; inside=False; active=None; layer=0; ordinal=0; result=[]
    for line in lines:
        l=line.strip()
        if l=="; EXECUTABLE_BLOCK_START":
            inside_block=True
            continue
        if l=="; EXECUTABLE_BLOCK_END":break
        if not inside_block:continue
        if l==";LAYER_CHANGE":layer+=1
        if "CP TOOLCHANGE START" in l:inside=True
        if "CP TOOLCHANGE END" in l:inside=False
        if not l or l.startswith(";"):continue
        c=cmd(l)
        if TOOL.fullmatch(c):active=int(c[1])
        if l.startswith("M104"):
            target=native_layer_tool(l,layer,inside,later)
            if target is not None and (target==active or include_inactive):
                result.append((ordinal,layer,target,l))
            elif (resolved:=native_implicit_layer_command(l,layer,active,inside,later)) is not None:
                # Canonical explicit-target anchor allows only this intentional
                # normalization; the layer, tool, target and ordinal must match.
                result.append((ordinal,layer,active,resolved))
            elif initial is not None and profile_matched_active_heater(l,layer,active,inside,initial,later):
                result.append((ordinal,layer,active,l))
        if not TEMP.match(c) and not c.startswith("SET_FAN_SPEED ") and c!="M400":
            ordinal+=1
    return result

# ============================================================
# MOVEMENT TIMING AND SOURCE ANALYSIS
# ============================================================

# Read a numeric setting with a fallback value.
def setting_number(cfg,key,default):
    try:
        n=float(cfg.get(key,str(default)).split(",")[0])
        return n if n>0 and math.isfinite(n) else default
    except (ValueError,AttributeError): return default

# Parse the print-time estimate stored in the slicer header.
def estimate_from_header(lines):
    for line in lines:
        m=re.match(r"; estimated printing time \(normal mode\) = (.*)$",line)
        if m:
            parts=re.findall(r"(\d+(?:\.\d+)?)\s*([dhms])",m[1])
            if parts: return round(sum(float(x)*{"d":86400,"h":3600,"m":60,"s":1}[u] for x,u in parts),2)
    return None

class _PackedMoves:
    """Store motion samples as nine doubles instead of Python tuples/float objects."""

    # Initialize compact storage for movement samples.
    def __init__(self):
        self.data=array("d")

    # Pack a movement sample into the numeric array.
    def append(self,move):
        i,length,speed,acc,direction,scv=move
        self.data.extend((i,length,speed,acc,*direction,scv))

    # Return the number of stored movement samples.
    def __len__(self):
        return len(self.data)//9

    # Reconstruct the movement sample at the requested index.
    def __getitem__(self,j):
        if not 0<=j<len(self):raise IndexError(j)
        i,length,speed,acc,x,y,z,e,scv=self.data[j*9:j*9+9]
        return int(i),length,speed,acc,(x,y,z,e),scv

    # Iterate over stored movement samples.
    def __iter__(self):
        return (self[j] for j in range(len(self)))

class _PackedSegments:
    """Keep restricted-mode geometry evidence without millions of Python tuples."""

    # Initialize compact storage for printed geometry segments.
    def __init__(self):
        self.data=array("d")

    # Pack a geometry segment while preserving missing line-width information.
    def append(self,segment):
        i,x0,y0,x1,y1,w=segment
        self.data.extend((i,x0,y0,x1,y1,0.0 if w is None else w,w is None))

    # Return the number of stored geometry segments.
    def __len__(self):
        return len(self.data)//7

    # Reconstruct geometry segments in their original order.
    def __iter__(self):
        for j in range(0,len(self.data),7):
            i,x0,y0,x1,y1,w,missing=self.data[j:j+7]
            yield int(i),x0,y0,x1,y1,None if missing else w

# Estimate movement durations using acceleration and corner-speed constraints.
def motion_timing(moves,breaks,*,line_count=None):
    """Forward/backward acceleration constraints; approximate corner speed."""
    if not moves: return {} if line_count is None else array("d",[0.0])*line_count
    n=len(moves); v=array("d",[0.0])*(n+1); boundaries=sorted(breaks)
    for j in range(1,n):
        l,_,s,a,d,sc=moves[j-1]; r,_,s2,a2,d2,sc2=moves[j]
        k=bisect.bisect_right(boundaries,l)
        if k<len(boundaries) and boundaries[k]<=r: continue
        dot=max(-1.,min(1.,sum(x*y for x,y in zip(d,d2))))
        if dot>=0.999999: cap=min(s,s2)
        elif dot<=-0.999999: cap=0.
        else:
            sine=math.sqrt((1+dot)/2)
            cap=min(sc,sc2)*math.sqrt((math.sqrt(2)-1)*sine/(1-sine))
        v[j]=min(s,s2,cap)
    for j,(_,length,s,a,_,_) in enumerate(moves):
        v[j+1]=min(v[j+1],math.sqrt(v[j]**2+2*a*length))
    for j in range(n-1,-1,-1):
        _,length,s,a,_,_=moves[j]
        v[j]=min(v[j],math.sqrt(v[j+1]**2+2*a*length))
    result={} if line_count is None else array("d",[0.0])*line_count
    for j,(i,length,s,a,_,_) in enumerate(moves):
        u,w=v[j],v[j+1]
        peak=min(s,math.sqrt(max(0.,a*length+(u*u+w*w)/2)))
        da=max(0.,(peak*peak-u*u)/(2*a)); dd=max(0.,(peak*peak-w*w)/(2*a))
        result[i]=(max(0.,peak-u)+max(0.,peak-w))/a+max(0.,length-da-dd)/max(peak,0.001)
    return result

@dataclasses.dataclass
class Scan:
    times: list
    layers: list
    uses: list
    extrusion_segments: list
    first: int
    last: int
    start: int
    end: int
    wipe: bool
    warnings: list
    timing: dict

# Analyze source commands for tool use, timing, geometry, and layer changes.
def scan(lines, *, collect_segments=True, progress=None, paired_width=None, multi_stock_bounds=False):

    # Find the unique required marker or reject ambiguous source G-code.
    def unique(marker):
        hits = [i for i,l in enumerate(lines) if l.strip()==marker]
        if len(hits)!=1: raise ReviewError("Expected exactly one " + marker)
        return hits[0]
    first,last=unique("; EXECUTABLE_BLOCK_START"),unique("; EXECUTABLE_BLOCK_END")
    if first>=last: raise ReviewError("Invalid executable block ordering")
    starts=[i for i in range(first,last) if cmd(lines[i])=="START_PRINT"]
    ends=[i for i in range(first,last) if cmd(lines[i])=="END_PRINT"]
    if len(starts)!=1 or len(ends)!=1 or starts[0]>=ends[0]:
        raise ReviewError("Missing or ambiguous START_PRINT / END_PRINT")
    start,end=starts[0],ends[0]
    if any(re.search(r";\s*(?:PRINT_MODE:|SELECTED_EXTRUDER:|Selected extruder:|print_mode\s*=|M1D_PLUGIN_)",l,re.I) for l in lines):
        raise ReviewError("Existing mode or plugin metadata; will not process twice")
    uses=[]; times=array("d",[0.0])*len(lines); layers=array("I",[0])*len(lines); segments=_PackedSegments(); warnings=[]
    pos={a:None for a in "XYZ"}; ep=0.; absolute=True; eabs=True; f=0.; mult=1.; clock=0.; layer=0
    width=None; wipe=False
    motion=_PackedMoves(); pauses={}; breaks=set(); cfg=config_from(lines)
    acc=setting_number(cfg,"default_acceleration",3000); scv=5.0
    # Embedded machine limits are invariant throughout this source. Parse once
    # rather than splitting the same setting strings for every motion axis.
    speed_caps=tuple(setting_number(cfg,"machine_max_speed_"+axis,10000) for axis in "xyze")
    accel_caps=tuple(setting_number(cfg,"machine_max_acceleration_"+axis,10000) for axis in "xyze")
    for i in range(start+1,end):
        if progress and i % 4096==0: progress("Analyzing motion",i,len(lines))
        l=lines[i].strip(); c=cmd(l); times[i]=clock
        if l==";LAYER_CHANGE": layer+=1
        layers[i]=layer
        if l.startswith(";WIDTH:"):
            try: width=float(l.split(":",1)[1])
            except ValueError: width=None
        if "CP TOOLCHANGE START" in l or "WIPE_TOWER_START" in l or l==";TYPE:Prime tower": wipe=True
        if TOOL.fullmatch(c):
            breaks.add(i)
            t=int(c[1])
            if not uses or uses[-1][1]!=t: uses.append((i,t,layer,clock))
        elif re.fullmatch(r"T\d+",c): raise ReviewError(f"Unsupported tool at line {i+1}: {c}")
        if not c: continue
        op=c.split()[0]; v={a.upper():float(b) for a,b in WORD.findall(c)}
        if op=="G90": absolute=True
        elif op=="G91": absolute=False
        elif op=="M82": eabs=True
        elif op=="M83": eabs=False
        elif op=="G92":
            if any(a in v for a in "XYZ"):
                raise ReviewError(f"XYZ coordinate reset at line {i+1}; unsupported")
            if "E" in v: ep=v["E"]
        elif op=="M220":
            mult=v.get("S",100)/100
            if mult<=0: raise ReviewError("Invalid feedrate multiplier")
        elif op=="G4":
            dt=v.get("P",0)/1000+v.get("S",0)
            if dt<0: raise ReviewError("Negative dwell")
            clock+=dt; pauses[i]=dt; breaks.add(i)
        elif op=="SET_VELOCITY_LIMIT":
            a=re.search(r"\bACCEL=([\d.]+)",c)
            sc=re.search(r"\bSQUARE_CORNER_VELOCITY=([\d.]+)",c)
            if a: acc=float(a[1])
            if sc: scv=float(sc[1])
        elif op=="M204":
            acc=v.get("S",v.get("P",acc))
        elif op in ("M400","M109","TIMELAPSE_TAKE_FRAME"):
            breaks.add(i)
        elif op in ("G2","G3"):
            raise ReviewError("Arc motion not yet supported by diagnostic estimator/validator")
        elif op=="G20": raise ReviewError("Inch units unsupported")
        elif op in ("G0","G1"):
            old=pos.copy(); olde=ep
            if "F" in v: f=v["F"]
            for axis in "XYZ":
                if axis in v:
                    pos[axis]=v[axis] if absolute else (pos[axis]+v[axis] if pos[axis] is not None else None)
            if paired_width is not None:
                for axis,limit in (("X",paired_width),("Y",300)):
                    if axis in v and (pos[axis] is None or not math.isfinite(pos[axis]) or not -1e-6<=pos[axis]<=limit+1e-6):
                        raise ReviewError(f"Paired {axis} movement outside printable envelope at line {i+1}")
            de=0.
            if "E" in v:
                de=v["E"]-ep if eabs else v["E"]
                ep=v["E"] if eabs else ep+v["E"]
            dist=math.sqrt(sum((pos[a]-old[a])**2 for a in "XYZ" if pos[a] is not None and old[a] is not None))
            if f>0:
                length=dist or abs(de)
                clock+=length*60/(f*mult)
                if length>0:
                    direction=tuple((pos[a]-old[a])/length if pos[a] is not None and old[a] is not None else 0.0 for a in "XYZ")+(0.0 if dist else math.copysign(1.0,de),)
                    speed=f*mult/60
                    a_limit=max(1.0,acc)
                    for ratio,speed_cap,accel_cap in zip(direction,speed_caps,accel_caps):
                        if abs(ratio)>1e-9:
                            speed=min(speed,speed_cap/abs(ratio))
                            a_limit=min(a_limit,accel_cap/abs(ratio))
                    motion.append((i,length,max(0.001,speed),a_limit,direction,scv))
            if de>0 and any(a in v for a in "XY"):
                if not uses: raise ReviewError("Extrusion before first explicit tool selection")
                if any(old[a] is None or pos[a] is None for a in "XY"):
                    raise ReviewError(f"Unknown XY during extrusion at line {i+1}")
                if multi_stock_bounds:
                    lo,hi=(0,300) if uses[-1][1]==0 else (60,360)
                    if not all(math.isfinite(z) for z in (old["X"],pos["X"],old["Y"],pos["Y"])) or min(old["X"],pos["X"])<lo-1e-6 or max(old["X"],pos["X"])>hi+1e-6 or min(old["Y"],pos["Y"])< -1e-6 or max(old["Y"],pos["Y"])>300+1e-6:
                        raise ReviewError(f"Stale Single geometry: Multi T{uses[-1][1]} extrusion outside stock nozzle range at line {i+1}")
                if collect_segments:
                    segments.append((i,old["X"],old["Y"],pos["X"],pos["Y"],width))
        elif op in ("G28","G53","G54","G55","G56","G57","G58","G59","SET_GCODE_OFFSET"):
            raise ReviewError(f"Unresolved coordinate change at line {i+1}: {op}")
    times[end]=clock
    if not uses: raise ReviewError("No executable T0–T6 selection")
    linear=clock
    if progress: progress("Estimating movement timing")
    model=motion_timing(motion,breaks,line_count=len(lines))
    del motion,breaks
    elapsed=0.0
    for i in range(start+1,end):
        times[i]=elapsed
        elapsed+=model[i]+pauses.get(i,0)
    times[end]=elapsed
    # Orca's whole-job estimate includes details we cannot reconstruct. Normalize
    # the motion schedule only when the ratio is plausible; it is not measured time.
    slicer=estimate_from_header(lines)
    scale=slicer/elapsed if slicer and elapsed>0 and 0.65<=slicer/elapsed<=1.75 else 1.0
    if scale!=1.0:
        for i in range(start+1,end+1): times[i]*=scale
    uses=[(i,t,l,times[i]) for i,t,l,_ in uses]
    timing={"linear_seconds":round(linear,2),"acceleration_model_seconds":round(elapsed,2),
            "slicer_estimate_seconds":slicer,"normalization_factor":round(scale,4),
            "scheduled_seconds":round(times[end],2)}
    warnings.append("Acceleration/junction estimate uses approximate lookahead and optional whole-job Orca time normalization; macro durations and temperature waits are not individually modeled. Do not assume exact lead time.")
    return Scan(times,layers,uses,segments,first,last,start,end,wipe,warnings,timing)

# ============================================================
# G-CODE PROCESSING PLAN
# ============================================================

@dataclasses.dataclass
class Plan:
    selection: Selection
    profile: str
    source_lines: int
    estimated_seconds: float
    uses: list
    warnings: list
    timing: dict
    thermal: ThermalSettings = dataclasses.field(default_factory=ThermalSettings)
    edits: dict = dataclasses.field(default_factory=dict)
    advisories: list = dataclasses.field(default_factory=list)
    information: list = dataclasses.field(default_factory=list)

    # Record a processing advisory in the change plan.
    def advise(self,message):
        self.advisories.append(message)
        self.warnings.append(message)

    # Record a planned change at a source line.
    def edit(self, i, kind, new, reason):
        self.edits.setdefault(i,[]).append({"kind":kind,"commands":list(new),"reason":reason})

    # Convert the change plan and its evidence into a report.
    def report(self, lines):
        ordered=[]
        for i, ops in sorted(self.edits.items()):
            ordered.append({"line":i+1,"original":lines[i].strip(),"operations":ops})
        return {"plugin_version":VERSION,"status":"REVIEW_ONLY_NOT_PRINTABLE","profile":self.profile,
                "mode":self.selection.mode,"selected_tool":self.selection.tool,
                "source_lines":self.source_lines,"linear_estimate_seconds":self.timing["linear_seconds"],"timing":self.timing,
                "tool_uses":[{"line":i+1,"tool":t,"layer":layer,"estimated_seconds":round(sec,2)}
                             for i,t,layer,sec in self.uses],
                "warnings":self.warnings,"advisories":self.advisories,"information":self.information,"thermal":dataclasses.asdict(self.thermal),"edits":ordered}

@dataclasses.dataclass(frozen=True)
class _SourceAnalysis:
    """Trusted in-process evidence from the original immutable source, not the editable report."""
    source: str
    tool_uses: tuple
    thermal: ThermalSettings

# Analyze the original source and prepare a mode-specific processing plan.
def prepare_gcode(text, selection=Selection(), thermal=ThermalSettings(), *, progress=None):
    lines=text.splitlines()
    config=config_from(lines)
    profile=config.get("printer_settings_id","")
    if not is_m1d(profile): raise ReviewError("Embedded printer profile is not an M1D")
    if config.get("gcode_flavor")!="klipper": raise ReviewError("Expected Klipper profile")
    nozzle_export_check(config,selection)
    initial=numeric_array(config,"nozzle_temperature_initial_layer")
    later=numeric_array(config,"nozzle_temperature")
    if len(initial)!=7 or len(later)!=7:
        raise ReviewError("Expected seven temperature slots for this development profile")
    if config.get("physical_extruder_map","1,2,3,4,5,6,7")!="1,2,3,4,5,6,7":
        raise ReviewError("Nonidentity physical extruder map not supported")
    stale_single=(selection.mode=="Multi" and config.get("printable_area")==FULL_BED
                  and config.get("extruder_printable_area") in (SINGLE_TOOLS,""))
    s=scan(lines,collect_segments=selection.mode!="Multi",progress=progress,
           paired_width=WIDTH[selection.mode] if selection.mode in ("Copy","Mirror") else None,
           multi_stock_bounds=stale_single)
    if progress: progress("Planning tool and heater changes")
    p=Plan(selection,profile,len(lines),s.times[s.end],s.uses,s.warnings[:],s.timing,thermal)
    if "nozzle_diameter" in config:
        diameters=nozzle_vector(config["nozzle_diameter"])
        if len(set(diameters))>1:
            active=sorted({t for _,t,_,_ in s.uses})
            p.information.append("Mixed nozzle source: "+", ".join(f"T{t}={diameters[t]:g}mm" for t in active))
            fixed=[]
            for k in WIDTH_KEYS:
                v=config.get(k,"")
                if v and not v.endswith("%"):
                    try:
                        if float(v)>0:fixed.append(k)
                    except ValueError:pass
            if fixed:p.advise("Mixed nozzle source has fixed extrusion widths: "+", ".join(fixed)+". Review widths or convert process explicitly.")
            try:
                height=float(config["layer_height"])
                minimum=nozzle_vector(config["min_layer_height"],"min_layer_height")
                maximum=nozzle_vector(config["max_layer_height"],"max_layer_height")
                for t in active:
                    if (minimum[t] and height<minimum[t]) or (maximum[t] and height>maximum[t]):
                        p.advise(f"Configured nominal layer height {height:g}mm outside T{t} limits {minimum[t]:g}–{maximum[t]:g}mm; review preview (adaptive/combined infill may differ).")
            except (KeyError,ValueError):pass
    if selection.mode=="Multi":
        for warning in thermal.warnings(): p.advise(warning)
        if thermal.standby>=min(initial+later):
            p.advise("Standby target is at or above a filament printing temperature.")
    mode=selection.mode
    tool=selection.tool
    p.edit(s.start,"after",["M400",f"; PRINT_MODE: {mode.upper()}",f"; SELECTED_EXTRUDER: {tool}"]+([] if mode in ("Copy","Mirror") else ["M400"]),"M1D startup")
    p.edit(s.end,"after",[f"; Selected extruder: T{tool}",f"; print_mode = {MODE_FOOTER[mode]}",
                         f"; M1D_PLUGIN_VERSION: {VERSION}","; M1D_PROCESSING_STATUS: REVIEW_ONLY"],"M1D footer; not a print approval")
    if mode=="Multi":
        plan_multi(lines,s,p,initial,later,progress=progress)
    else:
        plan_restricted(lines,s,p,initial,later)
    analysis=_SourceAnalysis(text,tuple(s.uses),thermal) if mode=="Multi" else None
    return p.report(lines),analysis

# Return a report-only G-code processing plan.
def plan_gcode(text, selection=Selection(), thermal=ThermalSettings()):
    # Retain existing report-only API. Native export and CLI reuse trusted analysis.
    return prepare_gcode(text,selection,thermal)[0]

# ============================================================
# MULTI TOOL TEMPERATURE MANAGEMENT
# ============================================================

# Plan tool-change heating and fan handling for Multi mode.
def plan_multi(lines,s,p,initial,later,*,progress=None):
    thermal=p.thermal
    uses=s.uses
    future_by_tool=collections.defaultdict(list)
    for i,t,l,tm in uses: future_by_tool[t].append(i)
    # Only alter commands that can be attributed to the generated output.
    inside=False; active=None; native_preheats=0
    for i in range(s.start+1,s.end):
        if progress and i % 8192==0: progress("Planning tool and heater changes",i,len(lines))
        line=lines[i].strip(); c=cmd(line)
        if "CP TOOLCHANGE START" in line: inside=True
        if "CP TOOLCHANGE END" in line: inside=False
        if TOOL.fullmatch(c): active=int(c[1])
        if c.startswith("SET_FAN_SPEED") or c in ("COPY_PRINT","MIRROR_PRINT"):
            raise ReviewError(f"Unexpected existing M1D command at line {i+1}")
        if not c.startswith(("M104","M109")): continue
        if PREHEAT.match(line):
            p.edit(i,"remove",[],"Replace native predictive preheat; target numbering may be wrong")
            native_preheats+=1
        elif COOLDOWN.match(line):
            if not inside or active is None or not re.search(r"\bT"+str(active)+r"\b",c):
                raise ReviewError(f"Unrecognized cooldown at line {i+1}")
            p.edit(i,"remove",[],"Replace native cooldown with reuse-aware policy")
        elif inside and UNTARGETED.fullmatch(c):
            # Known native wipe-end temperature reset. Preserve intended target explicitly.
            if active is None: raise ReviewError("No active tool for wipe-end target")
            p.edit(i,"replace",[heater(active,float(UNTARGETED.fullmatch(c)[1]))],"Make native wipe-end temperature target explicit")
        elif (resolved:=native_implicit_layer_command(line,s.layers[i],active,inside,later)) is not None:
            p.edit(i,"replace",[resolved],"Resolve native second-layer temperature to active tool")
            p.information.append(f"Line {i+1}: native second-layer temperature without tool resolved to T{active}: {c}")
        elif c.startswith("M104") and native_layer_temperature(line,s.layers[i],active,inside,later):
            # The slicer explicitly changes the active nozzle to its normal-layer profile
            # temperature at layer two. Keep its original command and exact location.
            p.edit(i,"note",[],"Preserve native second-layer active-tool temperature transition")
        elif (layer_tool:=native_layer_tool(line,s.layers[i],inside,later)) is not None and layer_tool in future_by_tool and active is not None:
            p.edit(i,"remove",[],"Defer inactive second-layer target to predictive heating")
        elif profile_matched_active_heater(line,s.layers[i],active,inside,initial,later):
            # Format/comment differs, but active tool and layer-specific profile
            # target are independently established. Preserve at exact position.
            p.edit(i,"note",[],"Profile-matched active heater command (advisory)")
            p.advise(f"Line {i+1}: retained nonstandard active-tool temperature command matching filament profile: {c}")
        elif TEMP.match(c):
            # Retain the one known startup wait; do not guess about custom heater commands.
            if not (c.startswith("M109") and i< (uses[1][0] if len(uses)>1 else s.end)
                    and re.search(r"\bT"+str(uses[0][1])+r"\b",c)):
                raise ReviewError(f"Unclassified heater command at line {i+1}: {c}")
    seen=set(); parked_line={}; last_layer={}
    first_i,first_t,_,_=uses[0]
    startup_waits=[i for i in range(first_i+1,uses[1][0] if len(uses)>1 else s.end) if cmd(lines[i]).startswith("M109")]
    if len(startup_waits)==1:
        if s.layers[startup_waits[0]]!=0: raise ReviewError("Initial wait occurs after the first layer starts")
        p.edit(startup_waits[0],"replace",[heater(first_t,initial[first_t],True)],"Correct initial tool and first-layer target")
    elif not startup_waits and s.layers[first_i]==0:
        if any(TEMP.match(cmd(l)) for l in lines[s.first+1:first_i]):
            raise ReviewError("No initial wait and ambiguous existing startup nozzle commands")
        p.edit(first_i,"after",[heater(first_t,initial[first_t],True)],"Insert missing native initial wait before first layer")
    else:
        raise ReviewError("Expected at most one native startup temperature wait before first layer")
    for idx,(i,t,layer,tm) in enumerate(uses):
        target=(initial if layer<=1 else later)[t]
        first_use=t not in seen
        seen.add(t)
        if idx:
            p.edit(i,"after",fan(t),"Route fan by carriage after each tool change")
            outgoing=uses[idx-1][1]
            parked_line[outgoing]=i
            future=future_by_tool[outgoing]; pos=bisect.bisect_right(future,i)
            upcoming=future[pos] if pos<len(future) else None
            # Time tool is no longer active until next selection.
            delay=None if upcoming is None else max(0,s.times[upcoming]-tm)
            if upcoming is None:
                p.edit(i,"after",[heater(outgoing,0)],f"Final use of T{outgoing}: propose shutdown after selection; firmware macro must be verified")
            elif delay>thermal.keep_hot:
                p.edit(i,"after",[heater(outgoing,thermal.standby)],f"T{outgoing} reused in estimated {delay:.1f}s")
            else:
                p.edit(i,"note",[],f"T{outgoing} reuse in estimated {delay:.1f}s; omit cooldown")
            # Most recent departure for this tool; adjacent entries in uses are distinct.
            park_i=parked_line.get(t)
            kept_hot=park_i is not None and tm-s.times[park_i]<=thermal.keep_hot
            if not kept_hot:
                lo=(park_i+1 if park_i is not None else first_i+1)
                at=bisect.bisect_right(s.times,tm-thermal.lead,lo,i)-1 if i>lo else lo
                at=max(lo,min(i,at))
                # Insert at a valid previous line, after cooldown if applicable.
                p.edit(at,"before",[heater(t,target)],f"Predictive preheat T{t}, estimated lead {max(0,tm-s.times[at]):.1f}s")
            else:
                prev_layer=last_layer[t]
                prev_target=(initial if prev_layer<=1 else later)[t]
                if target!=prev_target:
                    p.edit(i,"before",[heater(t,target)],"Kept-hot tool needs updated layer target")
            if first_use or not kept_hot:
                reason="First-use temperature wait" if first_use else "Standby-return temperature wait"
                p.edit(i,"before",[heater(t,target,True)],reason+" before selection macro")
        last_layer[t]=layer

    p.warnings.extend([f"Replaced {native_preheats} original preheat commands in this review plan.",
       "First-use and standby-return M109 waits target the selected material temperature; short reuse retains heat without an extra wait.",
       "Final active tool remains under END_PRINT.",
       "Heating lead time is estimated; physical thermal readiness remains unverified. Review only."])

# ============================================================
# SINGLE, COPY AND MIRROR PROCESSING
# ============================================================

# Recognize native Single startup that needs a generated heater wait.
def check_single_no_wait_startup(lines,s):
    """Observed Orca Single format: select logical T0 before layer one,
    with no explicit startup nozzle heating. The plugin supplies the wait."""
    first=s.uses[0][0]
    layer_start=next((i for i in range(s.start+1,s.end) if lines[i].strip()==";LAYER_CHANGE"),None)
    if layer_start is None or first>=layer_start:
        raise ReviewError("Single without a native M109 requires T0 before the first layer")
    if any(TEMP.match(cmd(lines[i])) for i in range(s.first+1,layer_start)):
        raise ReviewError("Single without a native M109 has ambiguous startup nozzle heating")
    if any(i<first for i,*_ in s.extrusion_segments):
        raise ReviewError("Single contains extrusion before the initial tool selection")

# Plan physical tool remapping and commands for Single, Copy, or Mirror.
def plan_restricted(lines,s,p,initial,later):
    mode,t=p.selection.mode,p.selection.tool
    if len(s.uses)!=1 or s.uses[0][1]!=0:
        raise ReviewError("Restrictive modes require only logical T0, no tool changes")
    if s.wipe: raise ReviewError("Unexpected wipe/prime tower in restrictive mode")
    for i,x0,y0,x1,y1,w in s.extrusion_segments:
        # Centerline plus known bead width; if width not available mark unverified.
        r=max(0,w/2) if w is not None else 0
        if min(x0,x1)-r < -1e-6 or max(x0,x1)+r > WIDTH[mode]+1e-6 or min(y0,y1)-r< -1e-6 or max(y0,y1)+r>300+1e-6:
            raise ReviewError(f"Extrusion outside {WIDTH[mode]} x 300 area at line {i+1}")
    if any(x[-1] is None for x in s.extrusion_segments):
        p.warnings.append("Some extrusion widths not known; centerline only for those segments.")
    p.warnings.append("G-code cannot prove no paint or all model/support settings; native checks pending.")
    first=s.uses[0][0]; waits=[]
    paired=mode in ("Copy","Mirror")
    if paired and [cmd(l) for l in lines[s.first:s.last] if TOOL.fullmatch(cmd(l))]!=["T0"]:
        raise ReviewError("Paired mode requires exactly one executable logical T0 selection")
    for i in range(s.start+1,s.end):
        c=cmd(lines[i])
        if c.startswith("M109"): waits.append(i)
        if c.startswith("SET_FAN_SPEED") or c in ("COPY_PRINT","MIRROR_PRINT"):
            raise ReviewError("Unexpected existing mode/fan commands")
        if paired and c and c.split(None,1)[0] in ("SET_HEATER_TEMPERATURE","TEMPERATURE_WAIT","ACTIVATE_EXTRUDER","SELECT_TOOL","SYNC_EXTRUDER_MOTION","SET_DUAL_CARRIAGE","BIND_EXTRUDER_HEATER","PRIMARY_PRINT"):
            raise ReviewError("Unexpected direct heater/carriage command in paired source")
    if not waits:
        check_single_no_wait_startup(lines,s)
        p.warnings.append("Native startup has no nozzle temperature wait; explicit first-filament heat and wait supplied before physical tool selection.")
    elif len(waits)!=1 or waits[0]<first:
        raise ReviewError("Expected one initial M109 after T0")
    initial_wait=waits[0] if waits else None
    if mode=="Single":
        if sum(TOOL.fullmatch(cmd(line)) is not None for line in lines[s.first:s.last])!=1:
            raise ReviewError("Single requires exactly one executable T0 selection")
        if initial_wait is not None and not re.fullmatch(r"M109\s+S[0-9.]+(?:\s+T0)?",cmd(lines[initial_wait])):
            raise ReviewError("Single requires native initial wait for logical T0")
        # Heat before selecting, matching the observed Sovol Single startup.
        p.edit(first,"replace",[heater(t,initial[0]),heater(t,initial[0],True),f"T{t}"],"Heat and wait for selected physical tool before selection")
        if initial_wait is not None:
            p.edit(initial_wait,"remove",[],"Initial wait moved before physical selection")
        p.edit(first,"after",fan(t),"Single fan routing retained for proof of concept")
    else:
        seq=["T0",heater(0,initial[0]),heater(t,initial[0]),heater(t,initial[0],True),
             heater(0,initial[0],True),f"T{t}",mode.upper()+"_PRINT","M400"]
        p.edit(s.start,"after",seq,"Paired startup activation following metadata")
        p.edit(first,"replace",[";T0"],"Suppress conflicting normal T0 selection")
        if initial_wait is not None:
            if s.layers[initial_wait]!=0 or not re.fullmatch(r"M109\s+S[0-9.]+(?:\s+T0)?",cmd(lines[initial_wait])):
                raise ReviewError("Paired mode requires native initial wait for logical T0 before first layer")
            p.edit(initial_wait,"remove",[],"Paired startup already waits for both nozzles")
    for i in range(s.start+1,s.end):
        c=cmd(lines[i])
        if i==initial_wait: continue
        if TEMP.match(c):
            m=re.fullmatch(r"M104\s+S([\d.]+)(?:\s+T0)?",c)
            if not m: raise ReviewError(f"Unknown heating command at line {i+1}")
            temp=float(m[1])
            if paired and (i<first or s.layers[i]<1 or temp!=(initial[0] if s.layers[i]==1 else later[0])):
                raise ReviewError(f"Unclassified paired heater target at line {i+1}; expected first-filament layer temperature")
            p.edit(i,"replace",[heater(t,temp)] if mode=="Single" else [heater(t,temp),heater(0,temp)],"Route temperature update using first material")
        elif mode in ("Copy","Mirror") and (c.startswith("M106") or c.startswith("M107")):
            p.edit(i,"after",[paired_fan(c)],"Reference-matched proportional right carriage fan")
    p.warnings.append("Single tool mapping, temperature and physical geometry remain hardware-unverified." if mode=="Single" else "Pair activation, later-layer heat, physical geometry, and fan semantics not validated on the M1D.")

# Generate the additional fan routing used by paired print modes.
def paired_fan(c):
    m=re.fullmatch(r"M106\s+S(\d+(?:\.\d+)?)",c)
    if c!="M107" and not m: raise ReviewError("Unrecognized paired model fan command")
    speed=0 if c=="M107" else float(m[1])
    if not 0<=speed<=255:raise ReviewError("Paired fan speed outside PWM range")
    # Native Sovol S127 is emitted as 0.5 (percent-rounded), not binary 1.
    normalized=round(speed/255,2)
    if speed and not normalized:normalized=speed/255
    return f"SET_FAN_SPEED FAN=fan1 SPEED={num(normalized)}"

# ============================================================
# CANDIDATE RENDERING AND VALIDATION
# ============================================================

# Apply the edit plan and validate the processed G-code before stamping success.
def render_candidate(source,report,supervised=False,*,source_analysis=None,progress=None):
    """Apply immutable edit plan; verify untouched motion and managed heater routing."""
    mode=report.get("mode")
    if mode not in MODE_FOOTER or report.get("plugin_version")!=VERSION:
        raise ReviewError("Only current-version M1D plans may be rendered")
    if report.get("status")!="REVIEW_ONLY_NOT_PRINTABLE":
        raise ReviewError("Unexpected plan status")
    if source_analysis is not None:
        if mode!="Multi" or not isinstance(source_analysis,_SourceAnalysis) or source_analysis.source!=source:
            raise ReviewError("Cached source analysis does not match original source")
    thermal=ThermalSettings(**report.get("thermal",{}))
    if source_analysis is not None and source_analysis.thermal!=thermal:
        raise ReviewError("Thermal settings changed since source analysis")
    lines=source.splitlines()
    if len(lines)!=report.get("source_lines"): raise ReviewError("Source changed since plan")
    edits={}
    for e in report["edits"]:
        i=e["line"]-1
        if i in edits or not 0<=i<len(lines) or lines[i].strip()!=e["original"]:
            raise ReviewError("Source/edit anchor mismatch")
        edits[i]=e["operations"]
    output=[]
    for i,line in enumerate(lines):
        if progress and i % 8192==0: progress("Rendering G-code",i,len(lines))
        ops=edits.get(i)
        if not ops:
            output.append(line)
            continue
        rep=[o for o in ops if o["kind"] in ("remove","replace")]
        if len(rep)>1: raise ReviewError(f"Conflicting edits at line {i+1}")
        for o in ops:
            if o["kind"] not in ("before","after","replace","remove","note"):raise ReviewError("Unknown edit operation")
            if any("\n" in x or "\r" in x for x in o["commands"]):raise ReviewError("Invalid inserted line")
        output.extend(c for o in ops if o["kind"]=="before" for c in o["commands"])
        if not rep: output.append(line)
        else: output.extend(rep[0]["commands"])
        output.extend(c for o in ops if o["kind"]=="after" for c in o["commands"])
    header=["; M1D EXPERIMENTAL SUPERVISED TEST - DO NOT RUN UNATTENDED" if supervised else "; M1D OFFLINE REVIEW CANDIDATE — DO NOT PRINT",
            "; M1D_HARDWARE_STATUS: UNVERIFIED",
            "; M1D_ESTIMATED_HEATING: NOT HARDWARE VALIDATED"]
    # Insert within header to retain normal Orca header block ordering.
    header_start=next((i for i,l in enumerate(output) if l.strip()=="; HEADER_BLOCK_START"),None)
    if header_start is None: raise ReviewError("Missing header block")
    output[header_start+1:header_start+1]=header
    success_marker="; M1D_PROCESSING_STATUS: REVIEW_ONLY"
    if output.count(success_marker)!=1:raise ReviewError("Missing review status marker")
    # Validate before stamping success.
    if progress: progress("Verifying output")
    validation=validate_multi_candidate(lines,output,report,thermal=thermal,
        source_uses=source_analysis.tool_uses if source_analysis is not None else None) if mode=="Multi" else (validate_single_candidate(lines,output,report) if mode=="Single" else validate_paired_candidate(lines,output,report))
    validation["export_purpose"]="SUPERVISED_TEST" if supervised else "OFFLINE_REVIEW"
    output[output.index(success_marker)]="; M1D_PROCESSING_STATUS: SUCCESS"
    result="\n".join(output)+("\n" if source.endswith(("\n","\r")) else "")
    validation["sha256"]=text_sha256(result)
    return result,validation

# Extract the executable commands from the G-code.
def executable(lines):
    starts=[i for i,l in enumerate(lines) if l.strip()=="; EXECUTABLE_BLOCK_START"]
    ends=[i for i,l in enumerate(lines) if l.strip()=="; EXECUTABLE_BLOCK_END"]
    if len(starts)!=1 or len(ends)!=1 or starts[0]>=ends[0]:
        raise ReviewError("Invalid executable block boundaries")
    return [c for l in lines[starts[0]+1:ends[0]] if (c:=cmd(l))]

# Verify Multi output against the original command and heating sequence.
def validate_multi_candidate(source,output,report,*,source_uses=None,thermal=None):
    thermal=thermal or ThermalSettings(**report.get("thermal",{}))
    original=executable(source); modified=executable(output)

    # Yield commands not owned by the thermal or fan processor.
    def unmanaged(seq):
        return (c for c in seq if not TEMP.match(c) and not c.startswith("SET_FAN_SPEED ") and c!="M400")
    if any(a!=b for a,b in itertools.zip_longest(unmanaged(original),unmanaged(modified))):
        raise ReviewError("Nonthermal motion/tool/macro command sequence changed")
    if modified.count("M400")!=original.count("M400")+2:
        raise ReviewError("Unexpected synchronization changes")
    if config_from(source)!=config_from(output):
        raise ReviewError("Embedded profile changed")
    tools=[int(c[1]) for c in original if TOOL.fullmatch(c)]
    if not tools or tools!=[int(c[1]) for c in modified if TOOL.fullmatch(c)]:
        raise ReviewError("Tool order changed")
    used=set(tools)
    waits=[]; shutdowns=set(); heater_count=0; changes=0
    active=None; targets={}
    cfg=config_from(source)
    temps=(numeric_array(cfg,"nozzle_temperature_initial_layer"),numeric_array(cfg,"nozzle_temperature"))
    transitions=native_layer_temperature_anchors(source,temps[1],initial=temps[0])
    if transitions!=native_layer_temperature_anchors(output,temps[1],include_inactive=True,initial=temps[0]):
        raise ReviewError("Native second-layer temperature transition changed or moved")
    # Derive expected wait positions independently from the original tool-use timeline.
    # A returned tool needs another wait if its most recent parking interval exceeded LEAD.
    # Reuse only immutable source-derived timing from the same source. Never trust
    # the report's tool_uses or edits to establish required heating/wait coverage.
    if source_uses is None:
        source_uses=scan(source,collect_segments=False).uses
    expected_waits=[]; wait_by_use={}; parked_at={}; seen=set()
    standby_waits=0
    for k,(_,tool,layer,tm) in enumerate(source_uses):
        if k: parked_at[source_uses[k-1][1]]=tm
        first_use=tool not in seen
        standby_return=not first_use and tm-parked_at[tool]>thermal.keep_hot
        if first_use or standby_return:
            target=(temps[0] if layer<=1 else temps[1])[tool]
            expected_waits.append((tool,target))
            wait_by_use[k]=heater(tool,target,True)
            standby_waits+=int(standby_return)
        seen.add(tool)
    last_tool_index={c:i for i,c in enumerate(modified) if TOOL.fullmatch(c)}
    wait_records=[]; use_index=-1; initial_wait_seen=False
    for i,c in enumerate(modified):
        if TEMP.match(c):
            m=re.fullmatch(r"M(104|109) S([0-9]+(?:\.[0-9]+)?) T([0-6])",c)
            if not m: raise ReviewError(f"Unmanaged or malformed heater command: {c}")
            t=int(m[3]); temp=float(m[2]); heater_count+=1
            if t not in used or temp not in (0,thermal.standby,temps[0][t],temps[1][t]):
                raise ReviewError(f"Unexpected heater target in candidate: {c}")
            if m[1]=="109":
                if temp<=0:raise ReviewError("Zero-temperature wait")
                waits.append(t)
                wait_records.append((t,temp))
                if use_index==0 and t==tools[0] and not initial_wait_seen:
                    initial_wait_seen=True
                elif i+1>=len(modified) or modified[i+1]!=f"T{t}":
                    raise ReviewError("Temperature wait not immediately before its tool selection")
            if temp==0:
                # No future use may follow explicit heater shutdown.
                if last_tool_index.get(f"T{t}",-1)>i:raise ReviewError("Heater shut down before final use")
                shutdowns.add(t)
            targets[t]=temp
        if TOOL.fullmatch(c):
            t=int(c[1])
            if active is None or t!=active:
                use_index+=1
            if active is not None and t!=active:
                if not initial_wait_seen:raise ReviewError("Missing initial temperature wait")
                changes+=1
                expected=wait_by_use.get(use_index)
                if expected and (i==0 or modified[i-1]!=expected):
                    raise ReviewError(f"Missing first-use or standby-return temperature wait before T{t}")
                if not expected and i>0 and modified[i-1].startswith("M109 "):
                    raise ReviewError(f"Unexpected wait before kept-hot T{t}")
                if modified[i+1:i+3]!=fan(t):raise ReviewError(f"Missing carriage fan route after T{t}")
                if targets.get(t,0)<min(temps[0][t],temps[1][t]):
                    raise ReviewError(f"No printing-temperature target set before T{t}")
                if t not in waits:raise ReviewError(f"No first-use wait before T{t}")
            active=t
    if not initial_wait_seen or wait_records!=expected_waits:
        raise ReviewError("First-use and standby-return wait coverage mismatch")
    if shutdowns!=used-{tools[-1]}:
        raise ReviewError("Final-use heater shutdown coverage mismatch")
    if any(PREHEAT.match(l) or COOLDOWN.match(l) for l in output):
        raise ReviewError("Native automatic preheat or cooldown survived")
    for marker in ("; PRINT_MODE: MULTI","; SELECTED_EXTRUDER: 0",
                   "; Selected extruder: T0","; print_mode = MULTI_NOZZLE_PRINT",
                   f"; M1D_PLUGIN_VERSION: {VERSION}","; M1D_PROCESSING_STATUS: REVIEW_ONLY"):
        if output.count(marker)!=1:raise ReviewError("Missing or duplicate metadata: "+marker)
    return {"motion_preserved":True,"original_executable_commands":len(original),
            "candidate_executable_commands":len(modified),"tool_changes":changes,
            "native_layer_temperature_transitions":sum(native_layer_tool(line,layer,False,temps[1]) is not None for _,layer,_,line in transitions),
            "advisory_temperature_transitions":sum(native_layer_tool(line,layer,False,temps[1]) is None for _,layer,_,line in transitions),
            "heater_commands":heater_count,"waited_tools":list(dict.fromkeys(waits)),
            "wait_sequence":waits,"standby_return_waits":standby_waits,"shutdown_tools":sorted(shutdowns),
            "final_tool_managed_by_end_print":tools[-1],"status":"STRUCTURAL_VALIDATION_PASSED",
            "hardware_status":"UNVERIFIED"}

# Independently verify the Single-mode physical tool mapping.
def validate_single_candidate(source,output,report):
    """Independent command-sequence check for mapping one logical filament to one physical tool."""
    t=Selection("Single",report["selected_tool"]).tool
    original=executable(source); modified=executable(output)
    cfg=config_from(source)
    initial=numeric_array(cfg,"nozzle_temperature_initial_layer")[0]
    source_scan=scan(source)
    if source_scan.wipe or [c for c in original if TOOL.fullmatch(c)]!=["T0"]:
        raise ReviewError("Single source contains tool changes or wipe tower")
    expected=[]; initial_waits=0
    for c in original:
        if c=="START_PRINT":
            expected.extend([c,"M400","M400"])
        elif c=="T0":
            expected.extend([heater(t,initial),heater(t,initial,True),f"T{t}",*fan(t)])
        elif c.startswith("M109"):
            if not re.fullmatch(r"M109\s+S[0-9.]+(?:\s+T0)?",c):raise ReviewError("Invalid Single startup wait")
            initial_waits+=1
        elif TEMP.match(c):
            m=re.fullmatch(r"M104\s+S([0-9.]+)(?:\s+T0)?",c)
            if not m:raise ReviewError("Unsupported Single temperature command")
            expected.append(heater(t,float(m[1])))
        else:
            expected.append(c)
    if initial_waits==0:
        check_single_no_wait_startup(source,source_scan)
    if initial_waits not in (0,1) or expected!=modified:
        raise ReviewError("Single command sequence, tool mapping or heater routing mismatch")
    if config_from(source)!=config_from(output):
        raise ReviewError("Embedded profile changed")
    for marker in ("; PRINT_MODE: SINGLE",f"; SELECTED_EXTRUDER: {t}",
                   f"; Selected extruder: T{t}","; print_mode = SINGLE_NOZZLE_PRINT",
                   f"; M1D_PLUGIN_VERSION: {VERSION}","; M1D_PROCESSING_STATUS: REVIEW_ONLY"):
        if output.count(marker)!=1:raise ReviewError("Missing or duplicate Single metadata: "+marker)
    return {"motion_preserved":True,"original_executable_commands":len(original),
            "candidate_executable_commands":len(modified),"tool_changes":0,"selected_tool":t,
            "native_initial_waits":initial_waits,"waited_tools":[t],"final_tool_managed_by_end_print":t,
            "status":"STRUCTURAL_VALIDATION_PASSED","hardware_status":"UNVERIFIED"}

# Independently verify the expected paired-mode command sequence.
def validate_paired_candidate(source,output,report):
    """Compare exact expected executable sequence independently of edit plan."""
    mode=report["mode"];t=Selection(mode,report["selected_tool"]).tool
    if mode not in ("Copy","Mirror"):raise ReviewError("Invalid paired mode")
    original=executable(source);modified=executable(output)
    cfg=config_from(source)
    initial=numeric_array(cfg,"nozzle_temperature_initial_layer")[0]
    later=numeric_array(cfg,"nozzle_temperature")[0]
    source_scan=scan(source,paired_width=WIDTH[mode])
    if source_scan.wipe or [c for c in original if TOOL.fullmatch(c)]!=["T0"]:
        raise ReviewError("Paired source contains tools or wipe tower beyond logical T0")
    for _,x0,y0,x1,y1,w in source_scan.extrusion_segments:
        r=max(0,w/2) if w is not None else 0
        if min(x0,x1)-r < -1e-6 or max(x0,x1)+r > WIDTH[mode]+1e-6 or min(y0,y1)-r < -1e-6 or max(y0,y1)+r > 300+1e-6:
            raise ReviewError("Paired source extrusion exceeds mode envelope")
    expected=[];waits=0;layer=0;first=source_scan.uses[0][0]
    for i,line in enumerate(source[source_scan.first+1:source_scan.last],source_scan.first+1):
        if line.strip()==";LAYER_CHANGE":layer+=1
        c=cmd(line)
        if not c:continue
        if c=="START_PRINT":
            expected.extend([c,"M400","T0",heater(0,initial),heater(t,initial),heater(t,initial,True),heater(0,initial,True),f"T{t}",mode.upper()+"_PRINT","M400"])
        elif c=="T0":continue
        elif c.startswith("M109"):
            if not re.fullmatch(r"M109\s+S[0-9.]+(?:\s+T0)?",c) or i<first or layer!=0:
                raise ReviewError("Invalid paired initial wait")
            waits+=1
        elif TEMP.match(c):
            m=re.fullmatch(r"M104\s+S([0-9.]+)(?:\s+T0)?",c)
            if not m or i<first or layer<1 or float(m[1])!=(initial if layer==1 else later):
                raise ReviewError("Invalid paired layer temperature")
            expected.extend([heater(t,float(m[1])),heater(0,float(m[1]))])
        elif c.startswith("M106") or c.startswith("M107"):
            expected.extend([c,paired_fan(c)])
        else:
            if c.split(None,1)[0] in ("SET_FAN_SPEED","COPY_PRINT","MIRROR_PRINT","SET_HEATER_TEMPERATURE","TEMPERATURE_WAIT","ACTIVATE_EXTRUDER","SELECT_TOOL","SYNC_EXTRUDER_MOTION","SET_DUAL_CARRIAGE","BIND_EXTRUDER_HEATER","PRIMARY_PRINT"):
                raise ReviewError("Unexpected existing paired mode/thermal/fan command")
            expected.append(c)
    if waits==0:check_single_no_wait_startup(source,source_scan)
    if waits not in (0,1) or expected!=modified:
        raise ReviewError("Paired command sequence, geometry, tool, heater or fan routing mismatch")
    if config_from(source)!=config_from(output):
        raise ReviewError("Embedded profile changed")
    for marker in (f"; PRINT_MODE: {mode.upper()}",f"; SELECTED_EXTRUDER: {t}",
                   f"; Selected extruder: T{t}",f"; print_mode = {MODE_FOOTER[mode]}",
                   f"; M1D_PLUGIN_VERSION: {VERSION}","; M1D_PROCESSING_STATUS: REVIEW_ONLY"):
        if output.count(marker)!=1:raise ReviewError("Missing or duplicate paired metadata: "+marker)
    return {"motion_preserved":True,"original_executable_commands":len(original),
            "candidate_executable_commands":len(modified),"selected_tool":t,
            "native_initial_waits":waits,"waited_tools":[t,0],"printable_width":WIDTH[mode],
            "status":"STRUCTURAL_VALIDATION_PASSED","hardware_status":"UNVERIFIED"}

# Chunk bounds apply to temporary I/O buffers, not the G-code file size.
_IO_CHUNK=1024*1024

# ============================================================
# FILE INTEGRITY AND ATOMIC EXPORT
# ============================================================

# Yield bounded UTF-8 chunks for writing and hashing.
def text_chunks(text):
    for start in range(0,len(text),_IO_CHUNK):
        yield text[start:start+_IO_CHUNK].encode("utf-8")

# Hash UTF-8 text without building one large encoded buffer.
def text_sha256(text):
    h=hashlib.sha256()
    for chunk in text_chunks(text):h.update(chunk)
    return h.hexdigest()

# Compare the on-disk source to the analyzed text in bounded chunks.
def source_matches(path,source):
    # Same BOM handling, universal newline handling and strict decoding as read_source.
    with Path(path).open("r",encoding="utf-8-sig",errors="strict") as f:
        for i in range(0,len(source),_IO_CHUNK):
            expected=source[i:i+_IO_CHUNK]
            if f.read(len(expected))!=expected:return False
        return f.read(1)==""

# Calculate the file hash using bounded reads.
def file_sha256(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda:f.read(_IO_CHUNK),b""):h.update(chunk)
    return h.hexdigest()

# Verify and atomically replace the source with the processed candidate.
def atomic_candidate_write(path,source,candidate,validation):
    path=Path(path)
    if not source_matches(path,source):raise ReviewError("Working G-code changed during processing")
    temp=None
    try:
        with tempfile.NamedTemporaryFile(mode="wb",dir=path.parent,prefix=".m1d-review-",suffix=".tmp",delete=False) as f:
            temp=Path(f.name)
            for chunk in text_chunks(candidate):f.write(chunk)
            f.flush();os.fsync(f.fileno())
        if file_sha256(temp)!=validation["sha256"]:
            raise ReviewError("Candidate write verification failed")
        if not source_matches(path,source):raise ReviewError("Working G-code changed before commit")
        os.replace(temp,path)
    finally:
        if temp is not None and temp.exists():temp.unlink()

# ============================================================
# EXPORT DESTINATION AND LOGGING
# ============================================================

# Check for a valid native Orca export destination label.
def allow_test_export(host,output_name=None):
    # Orca owns the transport and destination. Accept a nonempty host label,
    # not a fixed list of protocols, addresses or printer identities.
    return isinstance(host,str) and bool(host.strip())

# Classify the export host for diagnostics without logging private addresses.
def export_host_label(host):
    # Diagnostic only. Never log a URL, credentials or an arbitrary host object.
    if not allow_test_export(host):return "Unavailable"
    label=host.strip()
    if label.casefold()=="file":return "File"
    if label.casefold()=="octoprint":return "OctoPrint"
    if label.casefold()=="moonraker":return "Moonraker"
    return "Other native host (label omitted)"

class SessionLog:
    """One rotation in this Python module lifetime; exclusive lock rejects concurrent writers."""

    # Prepare the log directory and session lock state.
    def __init__(self, directory=LOG_DIR):
        self.directory=Path(directory)
        self.started=False
        self.lock=threading.RLock()
        self.file=None
        self.lockfile=None

    # Acquire the session lock and rotate previous debug logs.
    def start(self):
        with self.lock:
            if self.started: return
            self.directory.mkdir(parents=True,exist_ok=True)
            lockfile=self.directory/"session.lock"
            # Windows releases byte-range locks on process death, including crashes.
            fh=open(lockfile,"a+b")
            try:
                if os.name=="nt":
                    import msvcrt
                    fh.seek(0)
                    if not fh.read(1):
                        fh.write(b"0"); fh.flush()
                    fh.seek(0); msvcrt.locking(fh.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl
                    fcntl.flock(fh,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError:
                fh.close()
                raise ReviewError("Another M1D debug session holds the log lock")
            self.lockfile=fh
            for i in range(3,0,-1):
                src=self.directory/f"debug_{i-1}.log"
                if src.exists(): os.replace(src,self.directory/f"debug_{i}.log")
            self.file=self.directory/"debug_0.log"
            self.file.write_text("",encoding="utf-8")
            self.started=True
            self.write("INFO",f"Session begins; plugin {VERSION}; target {TARGET}")

    # Write diagnostic information to the current session log.
    def write(self,level,message):
        with self.lock:
            if not self.started: self.start()
            stamp=datetime.datetime.now().astimezone().isoformat(timespec="seconds")
            data=(f"{stamp} {level} {message}\n").encode("utf-8",errors="replace")
            # Fixed cap, keep early and most recent diagnostics. Truncate old content on overflow.
            if len(data)>MAX_LOG-1024:
                data=data[:MAX_LOG-1024]+b"\n[entry truncated]\n"
            if self.file.stat().st_size+len(data)>MAX_LOG:
                self.file.write_bytes(b"[session log cap reached; earlier records removed]\n")
            with self.file.open("ab") as f: f.write(data)

    # Close the session log and release its lock.
    def close(self):
        with self.lock:
            if self.lockfile:
                self.lockfile.close(); self.lockfile=None
            self.started=False

# ============================================================
# PRINT STATISTICS AND SOURCE INPUT
# ============================================================

# Read Orca's summary values and calculate optional paired-mode estimates.
def export_statistics(text,selection,output_name):
    """Read Orca's own summary after the config block. No extrusion re-count.
    The export context has no reliable preview plate ID; identify the file."""
    marker="; CONFIG_BLOCK_END"
    end=text.rfind(marker)
    lines=text[end+len(marker):].splitlines() if end>=0 else []

    # Read numeric summary values from the matching G-code comment.
    def read_numbers(key):
        hits=[l[len(key):].strip() for l in lines if l.startswith(key)]
        if len(hits)!=1:return None
        try:
            values=[float(v.strip()) for v in hits[0].split(",")]
            if not values or not all(math.isfinite(v) and v>=0 for v in values):return None
            return values
        except ValueError:return None

    # Combine valid summary values across the selected tools.
    def total(key,scalar=False):
        values=read_numbers(key)
        if values is None or (scalar and len(values)!=1):return None
        val=sum(values)
        return val if math.isfinite(val) else None
    multiplier=2 if selection.mode in ("Copy","Mirror") else 1
    values={"length_mm":total("; filament used [mm] = "),
            "weight_g":total("; total filament used [g] = ",True),
            "cost":total("; total filament cost = ",True)}
    for key,val in values.items():
        values[key]=val*multiplier if val is not None and math.isfinite(val*multiplier) else None
    return dict(filename=Path(output_name).name or "Exported G-code",mode=selection.mode,tool=selection.tool,
                multiplier=multiplier,**values,time_seconds=estimate_from_header(lines))

# Read the source G-code with strict UTF-8 and newline handling.
def read_source(path):
    path=Path(path)
    return path.read_text(encoding="utf-8-sig",errors="strict")

STATE=ModeState()
STATE_LOCK=threading.RLock()
EXPORT_LOCK=threading.Lock()
LOGGER=SessionLog()

# Record a diagnostic advisory for the current session.
def record_advisory(category,profile,message,*,notify=True):
    LOGGER.write("WARNING",f"{category} [{profile}]: {message}")
    if not notify: return
    with STATE_LOCK:
        enabled=STATE.diagnostic_notifications if category=="diagnostic" else STATE.slicing_notifications
        key=(category,profile,message)
        if enabled and key not in STATE.notice_seen and len(STATE.notice_seen)<256:
            STATE.notice_seen.add(key)
            if len(STATE.notices)<32: STATE.notices.append(key)

PAGE=r"""<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{color-scheme:light dark;--surface:var(--orca-bg,#fff);--ink:var(--orca-fg,#202020);--muted:var(--orca-muted,#777);--line:var(--orca-border,#999);--accent:var(--orca-accent,#009b91);--on-accent:var(--orca-accent-fg,#fff)}
*{box-sizing:border-box}body{font-family:var(--orca-font,system-ui);margin:0;padding:12px;color:var(--ink);background:var(--surface);font-size:13px;line-height:1.45}
h2{font-size:18px;line-height:1.2;margin:0;font-weight:650}p{margin:7px 0}small,.muted{color:var(--muted);font-size:11px}
.header{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:12px}
button{font:inherit;cursor:pointer;color:var(--ink);background:transparent;border:1px solid var(--line);border-radius:5px;padding:6px 10px}
button:hover,summary:hover{border-color:var(--accent);color:var(--accent)}button:focus-visible,summary:focus-visible,input:focus-visible+span{outline:2px solid var(--accent);outline-offset:2px}
.hide-btn{font-size:12px;white-space:nowrap}
.section{border:0;padding:0;margin:0 0 15px;min-width:0}legend,.section-title{font-weight:650;font-size:13px;margin:0 0 7px;padding:0}
.modes,.tool-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:6px}
.choice{cursor:pointer;position:relative;display:block;min-width:0}.choice input{position:absolute;opacity:0;width:1px;height:1px}
.choice span{display:block;border:1px solid var(--line);border-radius:6px;padding:8px 9px;min-height:48px}
 .choice span strong{display:block;font-size:13px}.choice span small{display:block;line-height:1.25;margin-top:2px}
.mode-tile span{display:flex;flex-direction:column;align-items:center;text-align:center;min-height:80px;padding:9px 5px;gap:3px}
.mode-tile .mode-icon{display:flex;align-items:center;justify-content:center;width:80px;max-width:100%;height:38px;font-style:normal}
.mode-icon svg{display:block;width:100%;height:100%;overflow:visible}
.mode-icon .boat-outline{stroke:#234b59;stroke-width:1.6;stroke-linejoin:round}
.mode-icon .cabin{fill:#20aa9b}.mode-icon .roof{fill:#48c5b6}
.mode-icon .hull{fill:#3583bb}.mode-icon .rail{fill:#74b9e4}.mode-icon .door{fill:#234b59}
.mode-icon.multi{width:45px}.mode-icon.multi rect{stroke:currentColor;stroke-width:.65;stroke-opacity:.35}
.stats{border:1px solid var(--line);border-radius:6px;margin:10px 0;padding:10px}.stats dl{display:grid;grid-template-columns:1fr auto;gap:4px 8px;margin:8px 0}.stats dt{color:var(--muted)}.stats dd{margin:0;text-align:right;font-variant-numeric:tabular-nums}.stats strong{overflow-wrap:anywhere}.stats .muted{overflow-wrap:anywhere}

.choice input:checked+span{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent);background:color-mix(in srgb,var(--accent) 10%,var(--surface))}
.choice input:checked+span strong{color:var(--accent)}.choice:hover span{border-color:var(--accent)}
.group-label{font-size:11px;color:var(--muted);margin:8px 0 4px}.tool-grid{grid-template-columns:repeat(3,minmax(0,1fr))}
.tool span{padding:5px;text-align:center;min-height:31px;font-weight:600}.left-tool{max-width:100%}
.locked{border:1px solid var(--line);border-radius:5px;padding:6px 9px;display:flex;justify-content:space-between;align-items:center}.locked b{color:var(--accent)}
.area{border:1px solid var(--line);padding:10px;border-radius:6px;margin:12px 0}.area-head{display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px;font-size:12px}
#bed{display:block;width:100%;height:126px;margin:8px 0 2px;color:var(--muted)}#usable{fill:var(--accent);opacity:.47}#reserved{fill:#d45b5b;opacity:.17}#limit{stroke:var(--accent);stroke-width:2;stroke-dasharray:6 4}
#area-hint{text-align:center;margin:3px 0 0}.warning{font-size:12px;color:var(--ink);overflow-wrap:anywhere}
.warning.restricted{color:#dc2626;font-weight:600}
@media(prefers-color-scheme:dark){.warning.restricted{color:#ff7777}}
.warning.pulse{animation:mode-warning-pulse 1s ease-in-out 2}
@keyframes mode-warning-pulse{0%,100%{opacity:1}50%{opacity:.4}}
@media(prefers-reduced-motion:reduce){.warning.pulse{animation:none}}
.status{font-size:11px;border-top:1px solid var(--line);padding-top:9px;color:var(--muted)}
.status.good{color:var(--accent)}details{border-top:1px solid var(--line);margin-top:13px;padding-top:9px}summary{cursor:pointer;font-weight:600}
.settings{padding:8px 0 0} .thermal input{width:82px;margin-left:auto;background:var(--surface);color:var(--ink);border:1px solid var(--line);border-radius:4px;padding:4px} .thermal label{margin:6px 0} progress{width:100%;accent-color:var(--accent)}.settings label{display:flex;align-items:center;gap:6px}input[type=checkbox]{accent-color:var(--accent)}
.actions{display:flex;flex-wrap:wrap;gap:6px;margin:9px 0}#nozzlerows label{display:grid;grid-template-columns:1fr repeat(3, minmax(45px,1fr));gap:4px;align-items:center}#nozzlerows input{width:100%;min-width:0}#featureselects label{display:flex;justify-content:space-between;margin:5px 0}#nozzlepanel{overflow-wrap:anywhere}#log{overflow-wrap:anywhere}#version{display:block;margin-top:12px}
.assignment-card{border:1px solid #d45b5b;border-radius:6px;padding:10px;margin:0 0 12px}.assignment-card strong{color:#d45b5b}.assignment-card p{overflow-wrap:anywhere}.assignment-card .actions{margin:6px 0}
.nozzlepair{display:grid;grid-template-columns:1fr 1fr;gap:6px;margin:9px 0}.nozzlepair div{border:1px solid var(--line);border-radius:5px;padding:8px;text-align:center}.nozzlepair b{display:block;font-size:19px;color:var(--ink);margin-top:3px} .hidden{display:none!important}
.tool-diameter{font-size:10px;font-weight:400;opacity:.8;white-space:nowrap}
.nozzle-head,.nozzle-row{display:grid;grid-template-columns:.7fr 1fr 1.25fr;gap:5px;align-items:center}
.nozzle-head{font-size:10px;color:var(--muted);margin:8px 0}.nozzle-row{padding:5px 0;border-bottom:1px solid var(--line)}
.nozzle-row select,.nozzle-row input,.nozzle-all select{min-width:0;width:100%;background:var(--surface);color:var(--ink);border:1px solid var(--line);border-radius:4px;padding:4px}
.nozzle-range{font-size:11px;color:var(--muted);text-align:right;white-space:nowrap}.nozzle-all{display:flex;align-items:center;gap:8px;margin-top:9px}.nozzle-all select{width:auto;margin-left:auto}
.nozzle-custom,.nozzle-manual{grid-column:2 / 4;display:flex;gap:5px;align-items:center}.nozzle-manual input{width:45%}
</style></head><body>
<div class="header"><h2>M1D Controls</h2><button class="hide-btn" id="hide" title="Hide the dock and show a reopen notification.">Hide</button></div>
<div id="controls" class="hidden">
<div id="pipelinewarning" class="assignment-card hidden" role="alert"><strong id="pipelinelabel">M1D slicing pipeline requires attention</strong><p id="pipelinewarningtext"></p><div class="actions"><button id="pipelinefix" class="hidden">Correct slicing pipeline</button><button id="pipelinecheck">Recheck process preset</button></div><p id="pipelineresult" role="status"></p></div>
<div id="assignmentbox" class="assignment-card hidden" role="status"><strong>Filament assignment warning</strong><p id="assignments"></p><div class="actions"><button id="fixassignments">Correct filament assignments</button><button id="continueassignments">Continue unchanged</button></div><p id="assignmentresult" class="muted"></p></div>
<div id="nozzlemismatch" class="assignment-card hidden" role="alert"><strong><span aria-hidden="true">⚠ </span>Incompatible nozzle selection</strong>
<div class="nozzlepair"><div><small>Left — T0</small><b id="mismatchleft"></b></div><div><small id="mismatchrightlabel">Right</small><b id="mismatchright"></b></div></div>
<p>Copy and Mirror modes require matching nozzle diameters. Select compatible tools before exporting.</p></div>
<div id="layerwarning" class="assignment-card hidden" role="alert"><strong>Incompatible layer height</strong><p id="layerwarningtext"></p></div>
<div id="nozzleconflict" class="assignment-card hidden" role="alert"><strong>Nozzle configuration requires review</strong><p id="nozzleconflicttext"></p><div class="actions"><button id="nozzleadopt">Adopt native nozzle configuration</button><button id="nozzlerestore">Restore managed configuration</button><button id="nozzlestop">Restore original preset &amp; stop management</button></div><small>Adopt is available in Multi only. Restore actions require confirmation.</small></div>
<fieldset class="section"><legend>Print mode</legend><div class="modes">
<label class="choice mode-tile"><input type="radio" name="mode" value="Mirror"><span><i class="mode-icon mirror" aria-hidden="true"><svg viewBox="0 0 168 68" focusable="false"><g transform="translate(84 0) scale(-1 1)"><g class="boat-outline"><path class="cabin" d="M32 18L31 7H40L39 17Z"/><rect class="cabin" x="29.5" y="3" width="12" height="5" rx=".6"/><path class="cabin" d="M31 22L59 19L57 42L32 53Z"/><path class="roof" d="M29 18L61 14.5L61.5 20L29.5 24Z"/><path class="door" d="M39 46V33A5.7 5.7 0 0 1 50.4 33V44Z"/><path class="cabin" d="M19 49L18 44H31L32 50Z"/><path class="hull" d="M4 51C24 51 43 50 52 44Q57 41 60 35L79 29Q77 50 58 63H11Z"/><path class="rail" d="M4 50C25 50 44 49 52 43Q57 39 59 34L79 27L80 31L62 38Q57 47 48 50Q32 54 5 54Z"/><circle class="rail" cx="72" cy="38" r="3.1"/><circle class="door" cx="72" cy="38" r="1.6" stroke="none"/></g></g><g transform="translate(84 0)"><g class="boat-outline"><path class="cabin" d="M32 18L31 7H40L39 17Z"/><rect class="cabin" x="29.5" y="3" width="12" height="5" rx=".6"/><path class="cabin" d="M31 22L59 19L57 42L32 53Z"/><path class="roof" d="M29 18L61 14.5L61.5 20L29.5 24Z"/><path class="door" d="M39 46V33A5.7 5.7 0 0 1 50.4 33V44Z"/><path class="cabin" d="M19 49L18 44H31L32 50Z"/><path class="hull" d="M4 51C24 51 43 50 52 44Q57 41 60 35L79 29Q77 50 58 63H11Z"/><path class="rail" d="M4 50C25 50 44 49 52 43Q57 39 59 34L79 27L80 31L62 38Q57 47 48 50Q32 54 5 54Z"/><circle class="rail" cx="72" cy="38" r="3.1"/><circle class="door" cx="72" cy="38" r="1.6" stroke="none"/></g></g></svg></i><strong>Mirror</strong><small>Mirrored pair</small></span></label>
<label class="choice mode-tile"><input type="radio" name="mode" value="Copy"><span><i class="mode-icon copy" aria-hidden="true"><svg viewBox="0 0 168 68" focusable="false"><g transform="translate(0 0)"><g class="boat-outline"><path class="cabin" d="M32 18L31 7H40L39 17Z"/><rect class="cabin" x="29.5" y="3" width="12" height="5" rx=".6"/><path class="cabin" d="M31 22L59 19L57 42L32 53Z"/><path class="roof" d="M29 18L61 14.5L61.5 20L29.5 24Z"/><path class="door" d="M39 46V33A5.7 5.7 0 0 1 50.4 33V44Z"/><path class="cabin" d="M19 49L18 44H31L32 50Z"/><path class="hull" d="M4 51C24 51 43 50 52 44Q57 41 60 35L79 29Q77 50 58 63H11Z"/><path class="rail" d="M4 50C25 50 44 49 52 43Q57 39 59 34L79 27L80 31L62 38Q57 47 48 50Q32 54 5 54Z"/><circle class="rail" cx="72" cy="38" r="3.1"/><circle class="door" cx="72" cy="38" r="1.6" stroke="none"/></g></g><g transform="translate(84 0)"><g class="boat-outline"><path class="cabin" d="M32 18L31 7H40L39 17Z"/><rect class="cabin" x="29.5" y="3" width="12" height="5" rx=".6"/><path class="cabin" d="M31 22L59 19L57 42L32 53Z"/><path class="roof" d="M29 18L61 14.5L61.5 20L29.5 24Z"/><path class="door" d="M39 46V33A5.7 5.7 0 0 1 50.4 33V44Z"/><path class="cabin" d="M19 49L18 44H31L32 50Z"/><path class="hull" d="M4 51C24 51 43 50 52 44Q57 41 60 35L79 29Q77 50 58 63H11Z"/><path class="rail" d="M4 50C25 50 44 49 52 43Q57 39 59 34L79 27L80 31L62 38Q57 47 48 50Q32 54 5 54Z"/><circle class="rail" cx="72" cy="38" r="3.1"/><circle class="door" cx="72" cy="38" r="1.6" stroke="none"/></g></g></svg></i><strong>Copy</strong><small>Identical pair</small></span></label>
<label class="choice mode-tile"><input type="radio" name="mode" value="Single"><span><i class="mode-icon single" aria-hidden="true"><svg viewBox="0 0 168 68" focusable="false"><g transform="translate(42 0)"><g class="boat-outline"><path class="cabin" d="M32 18L31 7H40L39 17Z"/><rect class="cabin" x="29.5" y="3" width="12" height="5" rx=".6"/><path class="cabin" d="M31 22L59 19L57 42L32 53Z"/><path class="roof" d="M29 18L61 14.5L61.5 20L29.5 24Z"/><path class="door" d="M39 46V33A5.7 5.7 0 0 1 50.4 33V44Z"/><path class="cabin" d="M19 49L18 44H31L32 50Z"/><path class="hull" d="M4 51C24 51 43 50 52 44Q57 41 60 35L79 29Q77 50 58 63H11Z"/><path class="rail" d="M4 50C25 50 44 49 52 43Q57 39 59 34L79 27L80 31L62 38Q57 47 48 50Q32 54 5 54Z"/><circle class="rail" cx="72" cy="38" r="3.1"/><circle class="door" cx="72" cy="38" r="1.6" stroke="none"/></g></g></svg></i><strong>Single</strong><small>One tool</small></span></label>
<label class="choice mode-tile"><input type="radio" name="mode" value="Multi"><span><i class="mode-icon multi" aria-hidden="true"><svg viewBox="0 0 40 38" focusable="false"><rect x="3" y="1" width="16" height="16" rx="3" fill="#20aa9b"/><rect x="21" y="1" width="16" height="16" rx="3" fill="#ef795e"/><rect x="3" y="19" width="16" height="16" rx="3" fill="#e5ae38"/><rect x="21" y="19" width="16" height="16" rx="3" fill="#5189cf"/></svg></i><strong>Multi</strong><small>Multiple tools</small></span></label>
</div></fieldset>
<fieldset class="section" id="toolbox"><legend>Extruder selection</legend>
<div class="group-label">Left extruder</div><label class="choice tool left-tool" id="left"><input type="radio" name="tool" value="0"><span>T0 <small id="leftsize" class="tool-diameter"></small></span></label><div id="locked" class="locked hidden"><b>T0 <small id="lockedsize" class="tool-diameter"></small></b><small>Required</small></div>
<div class="group-label">Right extruder</div><div id="tools" class="tool-grid"></div></fieldset>
<div id="area" class="area"><div class="area-head"><strong>Printable area</strong><span id="size"></span></div>
<svg id="bed" viewBox="0 0 360 300" role="img" aria-label="Mode printable area diagram"><rect width="360" height="300" fill="currentColor" opacity=".14"/><rect id="usable" width="360" height="300"/><rect id="reserved" x="360" width="0" height="300"/><line id="limit" x1="360" x2="360" y1="0" y2="300"/><rect x="1" y="1" width="358" height="298" fill="none" stroke="currentColor" stroke-width="3"/><path d="M90 0V300M180 0V300M270 0V300M0 75H360M0 150H360M0 225H360" fill="none" stroke="currentColor" opacity=".2" stroke-width="2"/></svg>
<p id="area-hint" class="muted"></p></div>
<p id="warning" class="warning"></p><p id="autostatus" class="status hidden" role="status"></p><button id="restoregeometry" class="hidden">Restore Default M1D Geometry</button><button id="geometryrecheck" class="hidden">Recheck geometry</button><p id="slice" class="status" role="status"></p><div id="processing" class="hidden" role="status"><progress id="bar"></progress><small id="stage"></small></div>
</div>
<div id="statistics" class="stats hidden" aria-live="polite">
<strong>Last exported file</strong><p id="statsfile" class="muted">Export G-code to calculate statistics.</p>
<div id="statsvalues" class="hidden"><dl>
<dt>Filament weight</dt><dd id="statsweight"></dd>
<dt>Filament length</dt><dd id="statslength"></dd>
<dt>Filament cost</dt><dd id="statscost"></dd>
<dt>Orca time estimate</dt><dd id="statstime"></dd>
</dl><p id="statsnote" class="muted"></p></div></div>
<details id="nozzlepanel"><summary>Nozzle configuration</summary>
<p class="muted">Select the actual installed diameters. Use a disposable printer preset.</p>
<div class="nozzle-head"><span>Tool</span><span>Diameter (mm)</span><span>Layer range (mm)</span></div>
<div id="nozzlerows"></div>
<label class="nozzle-all">Set all nozzles <select id="nozzleall"><option value="">Select diameter</option></select></label>
<div id="bulkcustom" class="nozzle-all hidden"><input id="bulkvalue" type="number" min="0.01" step="any" placeholder="Custom mm"><button id="bulkapply">Set all</button></div>
<div class="actions"><button id="nozzleapply">Apply nozzle configuration</button></div>
<p id="nozzleinfo" class="muted"></p><p id="nozzlestatus" role="status" class="warning"></p>
<details id="nozzleadvanced"><summary>Advanced settings</summary>
<label><input type="checkbox" id="nozzlelimits"> Override layer height limits manually</label>
<p class="muted">Standard limits are 20–80% of diameter. Apply does not change process layer height.</p>
<div class="actions"><button id="nozzledefaults">Use standard layer limits</button></div>
<p class="section-title">Mixed nozzle process tools</p>
<p class="muted">Optional explicit process edits. Original width reference should match the nozzle used to calibrate this process. Existing percentages and automatic widths stay unchanged.</p>
<label><input type="checkbox" id="widthconvert"> Convert absolute widths to percentages</label>
<label>Original nozzle (mm) <input type="number" id="widthref" min="0.01" step="any" value="0.4"></label>
<div id="featureselects"></div><button id="nozzlesuggest">Suggest wall/infill tools</button><p id="nozzlesuggestion" class="muted"></p>
<label>Infill combination <select id="infillcombine"><option value="">Unchanged</option><option value="1">On</option><option value="0">Off</option></select></label>
<label>Combined max (mm or %) <input id="infillmax" placeholder="Unchanged"></label>
<div class="actions"><button id="processapply">Apply selected process changes</button></div>
<p id="processinfo" class="muted"></p><p id="processstatus" role="status" class="warning"></p>
<p class="section-title">Recovery &amp; diagnostics</p>
<div class="actions"><button id="nozzlereload">Reload values</button><button id="nozzleadoptbottom">Adopt native values</button><button id="nozzlerestorebottom">Restore managed values</button><button id="nozzleforget">Restore original preset &amp; stop management</button><button id="nozzlediagnose">Log nozzle diagnostics</button></div>
<p class="muted">Return to Multi before saving or closing. Restore original preset to stop management; process edits are separate.</p>
</details></details>
<p id="inactive" class="muted">Waiting for printer profile…</p>
<details id="settings"><summary>Settings &amp; diagnostics</summary><div class="settings">
<label><input type="checkbox" id="enabled" checked> Enable M1D compatibility</label>
<label><input type="checkbox" id="nozzlecontrols"> Enable nozzle configuration controls (experimental)</label>
<label><input type="checkbox" id="managed" checked> Automatic bed geometry and slice invalidation</label>
<label><input type="checkbox" id="autopipeline"> Automatically correct missing M1D slicing pipeline</label>
<label><input type="checkbox" id="showstats"> Show adjusted print statistics</label>
<p id="legacyfilename" class="muted hidden"></p>
<label><input type="checkbox" id="remind" checked> Show print mode reminders</label>
<label><input type="checkbox" id="diagnostics" checked> Show diagnostic notifications</label>
<label><input type="checkbox" id="slicewarnings" checked> Show slicing / export warnings</label>
<p class="muted">Advisories are always logged. Critical validation errors cannot be disabled.</p>
<div class="thermal"><p class="section-title">Multi temperature management</p>
<label>Predictive preheat lead (s)<input type="number" min="0" step="any" id="lead"></label>
<label>Keep-hot threshold (s)<input type="number" min="0" step="any" id="keep_hot"></label>
<label>Standby temperature (°C)<input type="number" min="0" step="any" id="standby"></label>
<div class="actions"><button id="applythermal">Apply thermal settings</button><button id="resetthermal">Restore defaults</button></div>
<p id="thermalwarn" class="warning"></p></div>
<p class="section-title">Bed geometry and slice invalidation</p>
<p class="muted">Automatic geometry and slice invalidation are enabled by default. Uncheck the option above to restore the original active preset before saving or closing Orca. Never save mode-specific geometry or revision comments.</p>
<p id="bedstatus" class="muted"></p>
<p id="pipelinestatus" class="muted"></p>
<p id="compat" class="muted"></p>
<div class="actions"><button id="refresh">Refresh profile</button><button id="ack">Acknowledge version</button></div>
<p id="log" class="muted"></p></div></details>
<small id="version"></small>
<script>
// Retrieve a panel element by its ID.
const $=id=>document.getElementById(id);
const toolDiameterLabels=[];
for(let i=1;i<=6;i++){const l=document.createElement('label'),r=document.createElement('input'),s=document.createElement('span');l.className='choice tool';r.type='radio';r.name='tool';r.value=String(i);s.textContent='T'+i;const d=document.createElement('small');d.className='tool-diameter';s.append(d);toolDiameterLabels.push(d);l.append(r,s);$('tools').append(l);}
// Send user actions to the native OrcaSlicer plugin.
const send=(action,value)=>orca.postMessage({action,value});
// Connect the print mode and tool selection controls.
document.querySelectorAll('input[name=mode]').forEach(x=>x.onchange=()=>send('mode',x.value));
document.querySelectorAll('input[name=tool]').forEach(x=>x.onchange=()=>send('tool',Number(x.value)));
$('enabled').onchange=()=>send('enabled',$('enabled').checked);
$('managed').onchange=()=>send('managed_geometry',$('managed').checked);
$('autopipeline').onchange=()=>send('auto_pipeline',$('autopipeline').checked);
$('restoregeometry').onclick=()=>send('restore_geometry');
$('fixassignments').onclick=()=>send('correct_assignments');
$('continueassignments').onclick=()=>send('continue_assignments');
$('showstats').onchange=()=>send('show_statistics',$('showstats').checked);
$('remind').onchange=()=>send('reminders',$('remind').checked);
$('diagnostics').onchange=()=>send('diagnostic_notifications',$('diagnostics').checked);
$('slicewarnings').onchange=()=>send('slicing_notifications',$('slicewarnings').checked);
const nkeys=['nozzle_diameter','min_layer_height','max_layer_height'], ninputs=[], nselects=[], nranges=[], ncustom=[], nmanual=[];
const commonSizes=['0.2','0.4','0.8','1'];
// ============================================================
// NOZZLE CONFIGURATION CONTROLS
// ============================================================
// Create an option in the requested tool dropdown.
function addOption(sel,value,label){const o=document.createElement('option');o.value=value;o.textContent=label;sel.append(o);}
for(const v of commonSizes)addOption($('nozzleall'),v,v==='1'?'1.0 mm':v+' mm');addOption($('nozzleall'),'custom','Custom…');
for(let i=0;i<7;i++){
 const row=document.createElement('div'),name=document.createElement('span'),sel=document.createElement('select'),range=document.createElement('span'),custom=document.createElement('div'),manual=document.createElement('div');
 row.className='nozzle-row';name.textContent='T'+i+(i===0?' L':' R');range.className='nozzle-range';custom.className='nozzle-custom hidden';manual.className='nozzle-manual hidden';
 row.append(name,sel,range);for(const v of commonSizes)addOption(sel,v,v==='1'?'1.0 mm':v+' mm');addOption(sel,'custom','Custom…');sel.title='T'+i+' nozzle diameter';
 const ins=nkeys.map((k,j)=>{const e=document.createElement('input');e.type='number';e.min=j===0?'0.01':'0';e.step='any';e.title=['Diameter (mm)','Min height (mm)','Max height (mm)'][j];e.placeholder=['Custom mm','Min mm','Max mm'][j];(j===0?custom:manual).append(e);return e;});
 row.append(custom,manual);ninputs.push(ins);nselects.push(sel);nranges.push(range);ncustom.push(custom);nmanual.push(manual);$('nozzlerows').append(row);
}
const fkeys=['outer_wall_filament_id','inner_wall_filament_id','sparse_infill_filament_id','internal_solid_filament_id','top_surface_filament_id','bottom_surface_filament_id'], fselects={};
for(const k of fkeys){const row=document.createElement('label'),name=document.createElement('span'),sel=document.createElement('select');name.textContent={outer_wall_filament_id:'Outer walls',inner_wall_filament_id:'Inner walls',sparse_infill_filament_id:'Sparse infill',internal_solid_filament_id:'Internal solid infill',top_surface_filament_id:'Top surface',bottom_surface_filament_id:'Bottom surface'}[k];for(let j=-1;j<=7;j++){const o=document.createElement('option');o.value=j<0?'':String(j);o.textContent=j<0?'Unchanged':j===0?'Default':'Filament '+j;sel.append(o);}row.append(name,sel);$('featureselects').append(row);fselects[k]=sel;}
let nozzleKey=null, suggestedSizes=[];
// Refresh the displayed layer-height range for a nozzle row.
function refreshRange(i){const row=ninputs[i];nranges[i].textContent=row[1].value!==''&&row[2].value!==''?Number(row[1].value).toFixed(2)+'–'+Number(row[2].value).toFixed(2):'—';}
// Set the recommended layer-height limits for a nozzle row.
function standardRow(row){const d=Number(row[0].value);if(Number.isFinite(d)&&d>0){row[1].value=Number((d*.2).toFixed(8));row[2].value=Number((d*.8).toFixed(8));}refreshRange(ninputs.indexOf(row));}
// Refresh the recommended limits after a diameter change.
function diameterChanged(i){if($('nozzlelimits').checked)standardRow(ninputs[i]);else for(const r of ninputs)standardRow(r);}
for(let i=0;i<7;i++){const row=ninputs[i];row[0].oninput=()=>diameterChanged(i);for(let j=1;j<3;j++)row[j].oninput=()=>refreshRange(i);
 nselects[i].onchange=()=>{const v=nselects[i].value;ncustom[i].classList.toggle('hidden',v!=='custom');if(v!=='custom'){row[0].value=v;diameterChanged(i);}};
}
// Apply one nozzle diameter to all seven draft inputs.
function bulkSize(v){for(let i=0;i<7;i++){ninputs[i][0].value=v;nselects[i].value=commonSizes.includes(String(v))?String(v):'custom';ncustom[i].classList.toggle('hidden',nselects[i].value!=='custom');diameterChanged(i);}$('nozzleall').value='';$('bulkcustom').classList.add('hidden');}
$('nozzleall').onchange=()=>{const v=$('nozzleall').value;if(v==='custom'){$('bulkcustom').classList.remove('hidden');return;}if(v)bulkSize(v);else $('bulkcustom').classList.add('hidden');};
$('bulkapply').onclick=()=>{const v=Number($('bulkvalue').value);if(Number.isFinite(v)&&v>=.01&&$('bulkvalue').validity.valid)bulkSize(String(v));};
$('nozzlecontrols').onchange=()=>send('nozzle_controls',$('nozzlecontrols').checked);
$('pipelinecheck').onclick=()=>send('refresh');
$('pipelinefix').onclick=()=>send('correct_pipeline');
$('geometryrecheck').onclick=()=>send('recheck_geometry');
$('nozzledefaults').onclick=()=>{$('nozzlelimits').checked=false;for(const row of ninputs){standardRow(row);row[1].disabled=row[2].disabled=true;}for(const m of nmanual)m.classList.add('hidden');};
$('nozzlelimits').onchange=()=>{for(let i=0;i<7;i++){const row=ninputs[i];if(!$('nozzlelimits').checked)standardRow(row);for(let j=1;j<3;j++)row[j].disabled=!$('nozzlelimits').checked;nmanual[i].classList.toggle('hidden',!$('nozzlelimits').checked);}};
$('nozzleadopt').onclick=$('nozzleadoptbottom').onclick=()=>send('nozzle_adopt');
$('nozzlerestore').onclick=$('nozzlerestorebottom').onclick=()=>send('nozzle_restore');
$('nozzlestop').onclick=()=>send('nozzle_forget');
$('nozzlesuggest').onclick=()=>{if(suggestedSizes.length!==7)return;const min=Math.min(...suggestedSizes),max=Math.max(...suggestedSizes);if(min===max){$('nozzlesuggestion').textContent='All nozzles have the same size.';return;}fselects.outer_wall_filament_id.value=String(suggestedSizes.indexOf(min)+1);fselects.inner_wall_filament_id.value=String(suggestedSizes.indexOf(min)+1);fselects.sparse_infill_filament_id.value=String(suggestedSizes.indexOf(max)+1);$('nozzlesuggestion').textContent='Proposed only: smallest for walls, largest for sparse infill. Check material, layer height, geometry and extra toolchanges before Apply.';};
$('nozzlereload').onclick=()=>{nozzleKey=null;send('refresh');};
$('nozzleapply').onclick=()=>{const data={};for(let j=0;j<3;j++){if(j&&!$('nozzlelimits').checked)continue;if(ninputs.some(row=>row[j].value===''||row[j].value==null||!row[j].validity.valid)){$('nozzlestatus').textContent='Enter seven valid values in each selected column.';return;}data[nkeys[j]]=ninputs.map(row=>Number(row[j].value));}send('nozzle_apply',data);};
$('nozzleforget').onclick=()=>send('nozzle_forget');
$('nozzlediagnose').onclick=()=>send('nozzle_diagnostics');
$('processapply').onclick=()=>send('exploratory_process',{convert:$('widthconvert').checked,reference:Number($('widthref').value),...Object.fromEntries(fkeys.map(k=>[k,fselects[k].value||null])),combination:$('infillcombine').value,combination_max:$('infillmax').value});

// ============================================================
// THERMAL SETTINGS AND HOST STATE
// ============================================================
let lastMode=null,thermalKey=null;
$('applythermal').onclick=()=>{const keys=['lead','keep_hot','standby'];if(keys.some(k=>!$(k).value||!$(k).validity.valid)){ $('thermalwarn').textContent='Enter valid thermal settings.';return;}send('thermal',Object.fromEntries(keys.map(k=>[k,Number($(k).value)])));};
$('resetthermal').onclick=()=>send('thermal_defaults');
$('refresh').onclick=()=>send('refresh');$('ack').onclick=()=>send('ack');$('hide').onclick=()=>send('hide');
// Update the interface from the latest native plugin state.
orca.onMessage(s=>{
 const nv=s.nozzle_view||{}, physical=nv.physical||{}, live=nv.live||{}, nk=JSON.stringify([s.profile,physical]);
 $('nozzlepanel').classList.toggle('hidden',!s.m1d||!s.enabled||!s.nozzle_controls);
 $('pipelinewarning').classList.toggle('hidden',!s.m1d||!s.enabled||(!s.pipeline_warning&&!s.pipeline_result)||(s.auto_pipeline&&s.pipeline_busy));$('pipelinewarningtext').textContent=s.pipeline_warning||'';$('pipelinelabel').textContent=s.pipeline_warning?'M1D slicing pipeline requires attention':'M1D slicing pipeline';
 if(nk!==nozzleKey){for(let j=0;j<3;j++)for(let i=0;i<7;i++)ninputs[i][j].value=physical[nkeys[j]]?.[i]??'';for(let i=0;i<7;i++){const v=String(ninputs[i][0].value);nselects[i].value=commonSizes.includes(v)?v:'custom';ncustom[i].classList.toggle('hidden',nselects[i].value!=='custom');refreshRange(i);}nozzleKey=nk;}
 const busy=!!s.process_busy||!!s.nozzle_busy||!!s.geometry_busy||!!s.export_busy;
 $('pipelinefix').classList.toggle('hidden',!s.pipeline_can_repair);$('pipelinefix').disabled=busy;
 $('pipelineresult').textContent=s.pipeline_result||'';
 $('geometryrecheck').classList.toggle('hidden',!s.geometry_recheck);$('geometryrecheck').disabled=busy;
 $('nozzleapply').disabled=busy||!live.nozzle_diameter;
 $('nozzleforget').disabled=busy||!nv.managed;
 $('processapply').disabled=busy||!s.m1d;
 suggestedSizes=physical.nozzle_diameter||[];$('nozzlesuggest').disabled=busy||s.mode!=='Multi'||suggestedSizes.length!==7;
 $('nozzleinfo').textContent='Diameter / min / max (mm). Effective: '+(live.nozzle_diameter||[]).join(', ')+' · '+(nv.managed?'Managed physical configuration':'Read-only until Apply');
 $('nozzleall').disabled=busy||!live.nozzle_diameter;
 for(let i=0;i<7;i++){nselects[i].disabled=ninputs[i][0].disabled=busy||!live.nozzle_diameter;for(let j=1;j<3;j++)ninputs[i][j].disabled=!$('nozzlelimits').checked||busy;nmanual[i].classList.toggle('hidden',!$('nozzlelimits').checked);}
 const sizes=physical.nozzle_diameter||[], mismatch=s.m1d&&s.enabled&&s.nozzle_controls&&['Copy','Mirror'].includes(s.mode)&&sizes.length===7&&sizes[0]!==sizes[s.tool];
 const showSizes=s.m1d&&s.enabled&&s.nozzle_controls&&sizes.length===7;
 // Format the optional physical nozzle size label.
 function diameterLabel(i){return showSizes?' · '+sizes[i]+' mm':'';}
 $('leftsize').textContent=$('lockedsize').textContent=diameterLabel(0);
 for(let i=1;i<=6;i++)toolDiameterLabels[i-1].textContent=diameterLabel(i);
 const toolIds=s.mode==='Multi'?[0,1,2,3,4,5,6]:s.mode==='Single'?[s.tool]:[0,s.tool], heights=nv.layer_heights||{}, layerIssues=[];
 if(showSizes)for(const [k,label] of [['layer_height','Layer height'],['initial_layer_print_height','First layer height']]){
  const h=Number(heights[k]);if(!Number.isFinite(h)||h<=0)continue;
  const limited=toolIds.map(i=>{const d=sizes[i],m=physical.max_layer_height?.[i];return {i,d,max:Math.min(d,m>0?m:d*.8)};}).sort((a,b)=>a.max-b.max)[0];
  if(limited&&h>limited.max+1e-8)layerIssues.push(label+' '+h+' mm exceeds T'+limited.i+' ('+limited.d+' mm) '+(h>limited.d+1e-8?'nozzle diameter':'configured/recommended maximum '+Number(limited.max.toFixed(8))+' mm')+'.');
 }
 $('layerwarning').classList.toggle('hidden',!layerIssues.length);
 $('layerwarningtext').textContent=layerIssues.join(' ')+(layerIssues.length&&s.mode==='Multi'?' All configured tools considered; unused tools may not be relevant.':'')+(layerIssues.length?' Review the Orca process layer heights; no values were changed.':'');
 $('nozzlemismatch').classList.toggle('hidden',!mismatch);
 if(mismatch){$('mismatchleft').textContent=sizes[0]+' mm';$('mismatchrightlabel').textContent='Right — T'+s.tool;$('mismatchright').textContent=sizes[s.tool]+' mm';}
 $('nozzleconflict').classList.toggle('hidden',!s.m1d||!s.enabled||!nv.conflict);
 $('nozzleconflicttext').textContent=nv.conflict||'';
 $('nozzleadopt').disabled=$('nozzleadoptbottom').disabled=!s.nozzle_controls||busy||s.mode!=='Multi'||!live.nozzle_diameter;
 $('nozzlestop').disabled=busy||!nv.managed||!live.nozzle_diameter; $('nozzlerestore').disabled=$('nozzlerestorebottom').disabled=!s.nozzle_controls||$('nozzlestop').disabled;
 $('nozzledefaults').disabled=busy;
 const stopText=nv.managed&&!nv.original_known?'Stop management (keep physical values; original unavailable)':'Restore original preset & stop management';
 $('nozzleforget').textContent=$('nozzlestop').textContent=stopText;
 $('nozzlestatus').textContent=[mismatch?'':nv.warning,s.nozzle_status,s.nozzle_feedback].filter(Boolean).join(' · ');
 $('processinfo').textContent=nv.process_summary||'';
 $('processstatus').textContent=s.exploratory_process_status||'';
 $('inactive').textContent=s.profile_ready?'Mode controls are disabled.':'Waiting for printer profile…';
 $('controls').classList.toggle('hidden',!s.m1d||!s.enabled);$('inactive').classList.toggle('hidden',s.m1d&&s.enabled);
 document.querySelectorAll('input[name=mode]').forEach(x=>x.checked=x.value===s.mode);
 $('toolbox').classList.toggle('hidden',s.mode==='Multi');
 document.querySelectorAll('input[name=tool]').forEach(x=>{x.checked=Number(x.value)===s.tool;x.disabled=false;});
 const left=$('left').querySelector('input');
 const paired=s.mode==='Mirror'||s.mode==='Copy'; $('left').classList.toggle('hidden',paired); $('locked').classList.toggle('hidden',!paired); if(paired)left.disabled=true;
 const w={Single:360,Copy:178,Mirror:138}[s.mode]||360;
 $('usable').setAttribute('width',w);$('bed').classList.toggle('hidden',s.mode==='Multi');
 $('reserved').setAttribute('x',w);$('reserved').setAttribute('width',360-w);
 $('limit').setAttribute('x1',w);$('limit').setAttribute('x2',w);$('limit').classList.toggle('hidden',w===360);
 $('size').textContent=s.mode==='Multi'?'Original profile':w+' × 300 mm';
 $('bedstatus').textContent=s.bed_status;
 $('restoregeometry').classList.toggle('hidden',!s.can_restore_geometry);
 $('autostatus').textContent=s.bed_status; $('autostatus').classList.toggle('hidden',!s.auto_geometry_active);
 $('area-hint').textContent=s.geometry_applied?'Automatic geometry readback verified':s.mode==='Multi'?'Uses the printer profile’s bed limits.':'Illustration only · limits not applied to Orca’s bed';
 $('warning').textContent=s.mode==='Multi'?(s.count===null?'Filament count unavailable':s.count<7?'Warning: only '+s.count+' of 7 filaments configured':s.count+' filaments configured'):'All printed objects must use Filament 1 (marked as 1 in the filament list). Filament painting is not permitted. THERE IS NO TOOL VALIDATION';
 const warning=$('warning'),restricted=s.mode!=='Multi';
 warning.classList.toggle('restricted',restricted);
 if(s.mode!==lastMode){warning.classList.remove('pulse');if(restricted){void warning.offsetWidth;warning.classList.add('pulse');}lastMode=s.mode;}
 $('assignmentbox').classList.toggle('hidden',!s.assignment_warning||s.mode==='Multi'||!s.enabled||!s.m1d);
 $('assignments').textContent=s.assignment_warning||'';
 $('fixassignments').disabled=!!s.process_busy;
 $('continueassignments').disabled=!!s.process_busy;
 $('assignmentresult').textContent=s.assignment_result||'';
 $('showstats').checked=s.show_statistics;
 $('legacyfilename').textContent=s.filename_recovery_status||'';
 $('legacyfilename').classList.toggle('hidden',!s.filename_recovery_status);
 // Multi keeps the original statistics position; other modes put it before the bed dimensions.
 const stats=$('statistics'),controls=$('controls');
 if(s.mode==='Multi'){if(stats.parentNode===controls)controls.after(stats);}
 else if(stats.parentNode!==controls)$('area').before(stats);
 stats.classList.toggle('hidden',!s.show_statistics||!s.enabled||!s.m1d);
 const stat=s.last_statistics;
 $('statsvalues').classList.toggle('hidden',!stat);
 $('statsfile').textContent=stat?stat.filename+' · '+stat.mode+(stat.mode==='Multi'?'':stat.multiplier===2?' · T0 + T'+stat.tool:' · T'+stat.tool):'Export G-code to calculate statistics.';
 const fmt=(v,unit,div=1)=>typeof v==='number'&&Number.isFinite(v)?(v/div).toFixed(2)+unit:'Unavailable';
 if(stat){
   $('statsweight').textContent=fmt(stat.weight_g,' g');$('statslength').textContent=fmt(stat.length_mm,' m',1000);
   $('statscost').textContent=fmt(stat.cost,'');
   const secs=typeof stat.time_seconds==="number"?Math.round(stat.time_seconds):null;
   $('statstime').textContent=typeof secs==='number'&&Number.isFinite(secs)?Math.floor(secs/3600)+'h '+Math.floor((secs%3600)/60)+'m '+Math.round(secs%60)+'s':'Unavailable';
   $('statsnote').textContent=(stat.multiplier===2?'Paired filament usage ×2; time is not doubled. ':'Filament usage retained from Orca. ')+'Extra M1D heater waits are not included. Cost uses Orca’s configured units.';
 }
 $('remind').checked=s.reminders;
 $('autopipeline').checked=!!s.auto_pipeline;
 $('diagnostics').checked=s.diagnostic_notifications;
 $('slicewarnings').checked=s.slicing_notifications;
 const key=JSON.stringify(s.thermal);if(key!==thermalKey){for(const k of ['lead','keep_hot','standby'])$(k).value=s.thermal[k];thermalKey=key;}
 $('thermalwarn').textContent=s.thermal_warning;
 const progress=s.progress;
 $('processing').classList.toggle('hidden',!progress);
 if(progress){$('stage').textContent=progress.stage+' · '+progress.elapsed+' s';if(progress.total){$('bar').max=progress.total;$('bar').value=progress.done;}else $('bar').removeAttribute('value');}
 $('slice').textContent=s.fresh?'Slice observed · each file checked on export.':'Slice freshness unknown · each file checked on export.';
 $('slice').classList.remove('good');
 $('version').textContent='Plugin '+s.plugin+' · OrcaSlicer '+s.version;
 $('pipelinestatus').textContent=s.pipeline_status==='selected'?'M1D G-code Processing selected in active process preset.':s.pipeline_warning||'';
 $('compat').textContent=s.compat?'Target build detected (not runtime-certified).':'Version unverified; acknowledge or disable.';
 $('ack').classList.toggle('hidden',s.compat||s.ack);
 $('nozzlecontrols').checked=!!s.nozzle_controls;$('nozzlecontrols').disabled=busy;
 $('enabled').checked=s.enabled; $('managed').checked=s.managed_geometry;
 $('log').textContent='Debug folder: '+s.log;
});
send('refresh'); setInterval(()=>send('poll'),1000);
</script></body></html>"""

try:
    import orca
except ImportError:
    orca=None

if orca is not None:

    # ============================================================
    # NATIVE SLICE REVISION MANAGEMENT
    # ============================================================

    # Determine whether the panel can offer geometry recovery.
    def can_restore_geometry():
        # Expose recovery for a failed active transaction as well as unknown
        # initial geometry; explicit snapshot consistency is checked before consent.
        a=STATE.auto_geometry
        failed=bool(a and a.get("managed") and a["profile"]==STATE.profile and a.get("error"))
        unknown=not a and STATE.profile not in STATE.managed_sessions and STATE.managed_errors.get(STATE.profile)==UNKNOWN_GEOMETRY
        return bool(STATE.enabled and STATE.managed_geometry and is_m1d(STATE.profile)
                    and STATE.count==7 and not STATE.geometry_busy and not STATE.process_busy
                    and not STATE.revision_busy and not STATE.export_token
                    and not STATE.geometry_experiment and not STATE.revision_experiment
                    and (failed or unknown))

    # Summarize the current managed geometry and slice revision state.
    def revision_status():
        a=STATE.auto_geometry
        if a:
            if a["profile"]!=STATE.profile: return "Automatic geometry paused; return to original preset to restore"
            if STATE.geometry_busy: return "Applying automatic geometry and slice revision…"
            if a.get("error"): return "Automatic geometry failed: "+a["error"]+(" · use Restore Default M1D Geometry after verifying native preset values" if can_restore_geometry() else " · discard preset edits, then recheck geometry")
            if a.get("signature")!=revision_signature(STATE): return "Automatic geometry update pending"
            return f"Automatic geometry: {a['mode']} · revision {a['token']}/20"+(" · verified" if a.get("managed") else " · offline export blocked")
        if STATE.managed_geometry and STATE.enabled and is_m1d(STATE.profile):
            if STATE.profile in STATE.managed_errors:
                return "Automatic geometry failed: "+STATE.managed_errors[STATE.profile]+(" · use Restore Default M1D Geometry" if can_restore_geometry() else " · recheck geometry after reviewing/discarding native preset edits")
            return "Automatic geometry initializing; reslice after verification"
        g=STATE.geometry_experiment
        if STATE.geometry_busy: return "Offline bed geometry transaction processing…"
        if g: return "Offline bed geometry: "+g["mode"]+" · "+("readback error; discard edits" if g.get("error") else "export blocked; Run geometry script again to restore")
        x=STATE.revision_experiment
        if not x: return "Inactive · original bed geometry"
        if x["profile"]!=STATE.profile: return "Experiment paused on another printer; return to original preset to restore"
        if STATE.revision_busy: return "Updating machine start G-code revision…"
        if x.get("error"): return "Revision update failed: "+x["error"]+" · restore/discard preset"
        if x.get("signature")!=revision_signature(STATE) or x.get("pending"): return "Revision update pending"
        return "Active · revision "+str(x.get("token"))+"/20 · cycle "+str(x.get("cycle"))+" · original bed geometry"

    # Read the current M1D printer's original start G-code fields.
    def current_start(profile):
        preset=orca.host.preset_bundle().current_printer_preset()
        if preset.name!=profile: raise ReviewError("Active printer changed; refresh controls")
        # Restrict by the active M1D identity, not storage origin. Imported
        # bundle presets may have neither the user nor system flag.
        if not is_m1d(preset.name): raise ReviewError("Select an M1D printer preset")
        # Metadata is diagnostics only: some host presets expose different
        # classifications. Never save, reload or edit any preset file.
        origin={}
        for key in ("is_user","is_system","is_external","is_from_bundle","is_project_embedded","bundle_id"):
            try:
                flag=getattr(preset,key,None)
                origin[key]=flag() if callable(flag) else flag
            except Exception as e: origin[key]="unavailable: "+str(e)
        LOGGER.write("DEBUG",f"Revision preset read: {profile!r}; origin={origin!r}")
        if not any(origin.get(k) is True for k in ("is_user","is_system","is_external","is_from_bundle","is_project_embedded")):
            record_advisory("diagnostic",profile,"Preset origin is unclassified; attempting active M1D edit")
        value=preset.config_value("machine_start_gcode")
        canonical_start(value)
        return value

    # Apply a verified revision update through the native preset interface.
    def revision_transaction(*,enable=False,restore=False,claimed=False):
        # A native Script worker or plugin-created background thread runs this.
        # No STATE_LOCK held during host API calls, which may dispatch UI callbacks.
        owner=claimed
        try:
            with STATE_LOCK:
                if not owner:
                    if STATE.managed_geometry or STATE.geometry_experiment or STATE.auto_geometry or STATE.geometry_busy: raise ReviewError("Disable automatic geometry and restore the bed geometry experiment first")
                    if STATE.revision_busy or STATE.export_token: raise ReviewError("Another M1D operation is active")
                    STATE.revision_busy=True;owner=True
                profile=STATE.profile
                signature=revision_signature(STATE)
                old=STATE.revision_experiment
                if not is_m1d(profile) or (not restore and not STATE.enabled):
                    raise ReviewError("Select an enabled M1D printer preset")
                if old and old["profile"]!=profile:
                    raise ReviewError("Return to the original experimental printer preset first")
                if not old and not enable: raise ReviewError("Slice invalidation is not enabled")
            LOGGER.start()
            current=current_start(profile)
            if old:
                base=old["base"]
                # On an uncertain write allow restore only if either known pre- or post-edit value is present.
                acceptable=[old["applied"]]
                if restore and old.get("pending"): acceptable += [old.get("previous",base),base]
                if not any(canonical_start(current)==canonical_start(v) for v in acceptable):
                    raise ReviewError("Start G-code changed outside experiment; discard preset edits manually")
            else:
                base=current
                if REVISION_PREFIX.strip() in base or CYCLE_PREFIX.strip() in base:
                    raise ReviewError("Discard old experimental edits before enabling slice invalidation")
            with STATE_LOCK:
                if STATE.profile!=profile or revision_signature(STATE)!=signature:
                    raise ReviewError("Controls changed before preset edit; retry")
                token,cycle=(None,None) if restore else next_revision(PREF_PATH)
            desired=base if restore else revision_start(base,token,cycle)
            LOGGER.write("DEBUG",f"Slice revision requested profile={profile!r}; restoring={restore}; signature={signature!r}; original={base!r}; previous={current!r}; requested={desired!r}")
            tx=orca.host.preset.printer.begin_update()
            # The only editable setting in this experiment. No geometry setters.
            if canonical_start(desired)!=canonical_start(current): tx.set("machine_start_gcode",desired)
            if canonical_start(current_start(profile))!=canonical_start(current):
                raise ReviewError("Preset changed while staging revision; abort")
            with STATE_LOCK:
                if STATE.profile!=profile or revision_signature(STATE)!=signature:
                    raise ReviewError("Controls changed while staging revision; retry")
                STATE.revision_experiment=dict(profile=profile,base=base,applied=desired,previous=current,
                    token=token,cycle=cycle,signature=signature,pending=True,error=None)
                STATE.invalidate()
            if canonical_start(desired)!=canonical_start(current):
                result=tx.commit()
                LOGGER.write("DEBUG",f"Slice revision transaction result: {result!r}")
            returned=current_start(profile)
            LOGGER.write("DEBUG",f"Slice revision readback: returned={returned!r}; expected={desired!r}")
            if canonical_start(returned)!=canonical_start(desired):
                raise ReviewError("Revision-only change failed readback; restore/discard preset edits")
            with STATE_LOCK:
                if restore: STATE.revision_experiment=None
                else: STATE.revision_experiment["pending"]=False
                STATE.invalidate()
            LOGGER.write("INFO",f"Slice revision {'restored' if restore else 'verified'}: {token}")
            return token
        except Exception as e:
            if owner:
                with STATE_LOCK:
                    if STATE.revision_experiment:
                        STATE.revision_experiment["error"]=str(e)
                        STATE.invalidate()
            try: LOGGER.write("ERROR","Slice revision: "+traceback.format_exc())
            except Exception: pass
            raise
        finally:
            if owner:
                with STATE_LOCK: STATE.revision_busy=False

    # Schedule a revision update when managed settings change.
    def request_auto_revision():
        # Called only from the control dock's UI callbacks; never from export.
        request_nozzle_update()
        with STATE_LOCK:
            if STATE.process_busy:return
            auto=STATE.auto_geometry is not None or STATE.managed_geometry or STATE.profile in STATE.managed_sessions
        if auto:
            request_auto_geometry()
            return
        with STATE_LOCK:
            x=STATE.revision_experiment
            if not x or x["profile"]!=STATE.profile or not STATE.enabled or x.get("error") or STATE.revision_busy or STATE.geometry_busy or STATE.geometry_experiment or STATE.export_token:
                return
            if x["signature"]==revision_signature(STATE): return
            STATE.revision_busy=True
            STATE.invalidate()

        # Perform the requested native preset update in the background.
        def worker():
            try: revision_transaction(claimed=True)
            except Exception: pass # Logged and surfaced on next dock poll.
        try: threading.Thread(target=worker,name="M1D revision update",daemon=True).start()
        except Exception as e:
            with STATE_LOCK:
                STATE.revision_busy=False
                if STATE.revision_experiment: STATE.revision_experiment["error"]=str(e)
            LOGGER.write("ERROR","Could not start revision worker: "+str(e))

    # ============================================================
    # OPTIONAL NOZZLE CONFIGURATION
    # ============================================================

    # Read active and effective nozzle configuration for the selected printer.
    def nozzle_snapshot(profile):
        b=orca.host.preset_bundle(); p=b.current_printer_preset()
        if p.name!=profile or not is_m1d(profile):
            raise ReviewError("Active M1D printer changed")
        own={}; effective={}
        for k in NOZZLE_KEYS:
            try:a=p.config_value(k); v=b.full_config_value(k)
            except (KeyError,AttributeError,RuntimeError):
                if k!="nozzle_diameter":continue
                raise
            if a is None and v is None and k!="nozzle_diameter":continue
            own[k]=nozzle_vector(a,k);effective[k]=nozzle_vector(v,k)
        if own!=effective:raise ReviewError("Physical and effective nozzle preset values differ")
        return physical_nozzle_config(own)

    # Read the active and effective optional process settings.
    def exploratory_process_snapshot():
        b=orca.host.preset_bundle(); p=b.current_process_preset()
        return (b.current_printer_preset().name,p.name,
            {k:process_scalar(p.config_value(k)) for k in EX_PROCESS_KEYS},
            {k:process_scalar(b.full_config_value(k)) for k in EX_PROCESS_KEYS})

    # Select the configuration fields relevant to an operation.
    def project_config(data, keys):
        return {k:data[k] for k in keys if k in data}

    # Refresh the displayed physical nozzle configuration and recovery state.
    def refresh_nozzle_view(profile):
        if not is_m1d(profile):
            with STATE_LOCK:STATE.nozzle_view={}
            return
        with STATE_LOCK:
            enrolled=profile in STATE.nozzle_sessions
            enabled=STATE.nozzle_controls
            if not enabled and not enrolled:
                STATE.nozzle_view={};STATE.nozzle_status=""
                return
        try:live=nozzle_snapshot(profile)
        except Exception as e:
            live={};warning="Nozzle API read unavailable: "+str(e)
        else:warning=""
        heights={}
        try:
            process=exploratory_process_snapshot()
            cfg=process[3]
            heights={k:cfg[k] for k in ("layer_height","initial_layer_print_height")}
            summary="Current process: "+str(process[1])+" · Layer "+str(cfg["layer_height"])+" · Wall "+str(cfg["outer_wall_filament_id"])+" · Infill "+str(cfg["sparse_infill_filament_id"])+" · Combination "+str(cfg["infill_combination"])
        except Exception:summary="Process API read unavailable"
        with STATE_LOCK:
            if STATE.profile!=profile:return
            entry=STATE.nozzle_sessions.get(profile)
            physical=entry["physical"] if entry else live
            if paired_mismatch(physical,STATE.selection):
                warning="WARNING: paired nozzles differ; printable export unavailable until matching sizes are selected."
            if physical and STATE.selection.mode=="Single" and not entry:
                v=physical["nozzle_diameter"]
                if v[0]!=v[STATE.selection.tool]:warning="Apply physical configuration to map selected nozzle before slicing."
            STATE.nozzle_view=dict(live=live,physical=physical,managed=bool(entry),original_known=bool(entry and entry.get("original") is not None),layer_heights=heights,warning=warning,process_summary=summary,conflict=STATE.nozzle_errors.get(profile,"") or ("Nozzle management is disabled but this preset has an earlier managed configuration. Restore original preset & stop management, or enable controls to resume." if entry and not enabled else ""))
            STATE.nozzle_status=STATE.nozzle_errors.get(profile,"") or ("Applying nozzle settings…" if STATE.nozzle_busy else
                ("Managed · effective configuration "+("verified" if live and project_config(live,physical)==effective_nozzle_config(physical,STATE.selection if STATE.enabled else Selection()) else "pending / unverified") if entry else ""))

    # Store the managed physical configuration for later recovery.
    def persist_nozzle_entry(profile, entry):
        # Store intent before any mutation. A restart may encounter either exact
        # pre-commit or target settings. Unknown edits are never overwritten.
        with STATE_LOCK:
            updated=dict(STATE.nozzle_sessions)
            if entry is None:updated.pop(profile,None)
            else:updated[profile]=entry
            save_preferences(PREF_PATH,exploratory_nozzles=updated)
            STATE.nozzle_sessions=updated

    # Validate and schedule an optional nozzle configuration change.
    def request_nozzle_update(value=None,*,forget=False,restore=False,adopt=False,confirmed=None,disable_controls=False):
        explicit=value is not None or forget or restore or adopt
        with STATE_LOCK:
            profile=STATE.profile; choice=STATE.selection if STATE.enabled and not forget else Selection()
            entry=STATE.nozzle_sessions.get(profile)
            verified=STATE.nozzle_verified.get(profile)
            if not STATE.nozzle_controls and not forget:return False
            if not is_m1d(profile) or (not entry and not explicit):return False
            if STATE.process_busy or STATE.geometry_busy or STATE.revision_busy or STATE.export_token:
                if explicit:STATE.nozzle_feedback[profile]="Busy; wait and retry"
                return False
            if not explicit and profile in STATE.nozzle_errors:return False
            if STATE.count!=7:
                if explicit:STATE.nozzle_errors[profile]="Seven filament slots are required"
                return False
        try:
            current=nozzle_snapshot(profile)
            if confirmed is not None and current!=confirmed:
                raise ReviewError("Native configuration changed after confirmation; retry")
            original=entry.get("original") if entry else current.copy()
            if entry and entry.get("stop_pending") and not explicit:
                raise ReviewError("Previous stop was interrupted; confirm recovery before further edits")
            if adopt:
                if choice.mode!="Multi":raise ReviewError("Switch to Multi before adopting physical nozzle values")
                physical=current.copy()
                if entry:
                    old=entry["physical"]
                    standard=standard_layer_limits(physical["nozzle_diameter"])
                    if not all(k in physical for k in NOZZLE_KEYS[1:]):
                        raise ReviewError("Native layer limits unavailable; cannot adopt changed diameters")
                    for key in NOZZLE_KEYS[1:]:
                        physical[key]=tuple(standard[key][i] if d!=old["nozzle_diameter"][i] else physical[key][i]
                                            for i,d in enumerate(physical["nozzle_diameter"]))
            elif value is not None:
                # Explicit entry describes physical tools, not the remapped live
                # T0. Set standard limits unless explicitly overridden.
                physical=dict(entry["physical"] if entry else current)
                physical.update(physical_nozzle_config(value))
                # Default all seven limits on explicit physical Apply; override only
                # when the user deliberately supplies both arrays. No automatic
                # calibration or update to actual process layer height.
                if ("min_layer_height" in value)!=("max_layer_height" in value):
                    raise ReviewError("Supply both custom layer limit arrays or use standard limits")
                if "min_layer_height" not in value:
                    if not all(k in current for k in NOZZLE_KEYS[1:]):
                        raise ReviewError("Native layer limits unavailable; no diameter change applied")
                    physical.update(standard_layer_limits(physical["nozzle_diameter"]))
                # Refuse writing optional fields the host cannot read back.
                if set(physical)-set(current):raise ReviewError("Layer-limit settings unavailable")
                physical=physical_nozzle_config(physical)
            elif entry:
                physical=entry["physical"]
                observed=project_config(current,physical)
                accepted=[verified] if verified is not None else entry["accepted"]
                if observed not in accepted and confirmed is None:
                    raise ReviewError("Nozzle preset changed externally; adopt native values or confirm restoration")
                if confirmed is not None and not (forget or restore):
                    raise ReviewError("Unexpected recovery action")
            else:return False
            # Legacy entries have no original baseline; stop can restore only
            # the managed physical vector, with separate explicit consent.
            target=original if forget and original is not None else effective_nozzle_config(physical,choice)
            before=project_config(current,target)
            if set(before)!=set(target):raise ReviewError("Cannot verify all nozzle settings")
            if not explicit and before==target:
                with STATE_LOCK:
                    if STATE.profile==profile:STATE.nozzle_verified[profile]=before
                return False
        except Exception as e:
            with STATE_LOCK:
                changed=STATE.nozzle_errors.get(profile)!=str(e)
                STATE.nozzle_errors[profile]=str(e)
                STATE.nozzle_feedback[profile]="Recovery required: "+str(e)
            if changed or explicit:LOGGER.write("WARNING",f"Nozzle configuration refused [{profile}]: {e}")
            return False
        with STATE_LOCK:
            if STATE.profile!=profile or STATE.process_busy or STATE.geometry_busy or STATE.revision_busy or STATE.export_token:return False
            STATE.process_busy=True;STATE.nozzle_busy=True
            STATE.nozzle_errors.pop(profile,None)
            STATE.nozzle_feedback[profile]="Updating nozzle configuration…"
            signature=revision_signature(STATE)
            STATE.invalidate()

        # Perform the requested native preset update in the background.
        def worker():
            try:
                if nozzle_snapshot(profile)!=current:raise ReviewError("Preset changed while preparing nozzle edit")
                with STATE_LOCK:
                    if STATE.profile!=profile or revision_signature(STATE)!=signature:raise ReviewError("Controls changed; retry nozzle edit")
                persist_nozzle_entry(profile,{"physical":physical,"original":original,"accepted":[before,target],"stop_pending":forget})
                changes={k:v for k,v in target.items() if before[k]!=v}
                LOGGER.write("INFO",f"Exploratory nozzle intent {profile!r}; mode={choice}; original={original!r}; physical={physical!r}; before={before!r}; target={target!r}")
                if changes:
                    tx=orca.host.preset.printer.begin_update()
                    for k,v in changes.items():tx.set(k,",".join(f"{n:.12g}" for n in v))
                    if nozzle_snapshot(profile)!=current:raise ReviewError("Preset changed before committing nozzle edit")
                    with STATE_LOCK:
                        if STATE.profile!=profile or revision_signature(STATE)!=signature:raise ReviewError("Controls changed before nozzle commit")
                    result=tx.commit()
                    LOGGER.write("DEBUG","Exploratory nozzle commit: "+repr(result))
                actual=nozzle_snapshot(profile)
                if project_config(actual,target)!=target:
                    raise ReviewError("Nozzle readback failed; discard/review unsaved edits, then explicitly Apply")
                persist_nozzle_entry(profile,None if forget else {"physical":physical,"original":original,"accepted":[target,physical]})
                with STATE_LOCK:
                    if forget:STATE.nozzle_verified.pop(profile,None)
                    if disable_controls:
                        save_preferences(PREF_PATH,nozzle_controls=False)
                        STATE.nozzle_controls=False
                    else:STATE.nozzle_verified[profile]=target
                    STATE.nozzle_errors.pop(profile,None)
                    STATE.nozzle_feedback[profile]=(("Original preset restored; nozzle management stopped. Reslice." if original is not None else "Original unavailable; physical sizes retained, nozzle management stopped. Reslice.") if forget else
                        "Native values adopted. Nozzle management active." if adopt else "Nozzle configuration verified. Reslice all plates.")
                LOGGER.write("INFO",f"Nozzle recovery action: {'stop' if forget else 'adopt' if adopt else 'restore' if restore else 'apply/automatic'}; profile={profile!r}")
                with STATE_LOCK:
                    if forget and STATE.profile==profile:STATE.set_mode("Multi")
                    STATE.control_revision+=1;STATE.invalidate()
                    if STATE.profile==profile:STATE.nozzle_status="Nozzle readback verified. Reslice all plates."
                LOGGER.write("INFO",f"Exploratory nozzle verified {actual!r}")
            except Exception as e:
                with STATE_LOCK:
                    STATE.nozzle_errors[profile]=str(e);STATE.nozzle_feedback[profile]="Recovery failed: "+str(e);STATE.invalidate()
                LOGGER.write("ERROR","Exploratory nozzle edit: "+traceback.format_exc())
            finally:
                with STATE_LOCK:STATE.process_busy=False;STATE.nozzle_busy=False
        try:threading.Thread(target=worker,name="M1D exploratory nozzles",daemon=True).start()
        except Exception as e:
            with STATE_LOCK:
                STATE.process_busy=False;STATE.nozzle_busy=False;STATE.nozzle_errors[profile]=str(e)
        return True

    # Validate and schedule optional process setting edits.
    def request_exploratory_process(options):
        with STATE_LOCK:
            profile=STATE.profile
            if STATE.process_busy or STATE.geometry_busy or STATE.revision_busy or STATE.export_token:
                STATE.exploratory_process_status="Busy; wait and retry process Apply"
                LOGGER.write("WARNING","Exploratory process Apply deferred: busy")
                return False
            selection=STATE.selection
        try:
            before=exploratory_process_snapshot()
            if before[0]!=profile:raise ReviewError("Active printer changed")
            changes=process_edit_plan(before[3],options,options.get("reference",0.4))
            if not changes:raise ReviewError("No process changes requested")
            if any(not scalar_equal(before[2][k],before[3][k]) for k in changes):
                raise ReviewError("Preset and effective process values differ; edit manually")
            if selection.mode!="Multi" and any(k in FEATURE_KEYS and int(v)>1 for k,v in changes.items()):
                raise ReviewError("Use Multi mode for non-first filament feature assignments")
        except Exception as e:
            with STATE_LOCK:STATE.exploratory_process_status=str(e)
            LOGGER.write("WARNING","Exploratory process: "+str(e));return False
        with STATE_LOCK:
            if STATE.profile!=profile or STATE.process_busy or STATE.geometry_busy or STATE.revision_busy or STATE.export_token:return False
            STATE.process_busy=True;STATE.exploratory_process_busy=True;STATE.exploratory_process_status="Applying process changes…"
            signature=revision_signature(STATE)

        # Perform the requested native preset update in the background.
        def worker():
            try:
                if exploratory_process_snapshot()!=before:raise ReviewError("Process changed; retry")
                tx=orca.host.preset.process.begin_update()
                for k,v in changes.items():tx.set(k,v)
                if exploratory_process_snapshot()!=before:raise ReviewError("Process changed before commit")
                with STATE_LOCK:
                    if STATE.profile!=profile or revision_signature(STATE)!=signature or STATE.export_token:raise ReviewError("Controls changed")
                result=tx.commit()
                actual=exploratory_process_snapshot()
                LOGGER.write("INFO",f"Exploratory process commit {result!r}; old={before[3]!r}; requested={changes!r}; effective={actual[3]!r}")
                if actual[:2]!=before[:2] or any(not scalar_equal(actual[i][k],v) for i in (2,3) for k,v in changes.items()):
                    raise ReviewError("Process readback unverified; review/discard unsaved edits")
                with STATE_LOCK:
                    STATE.control_revision+=1;STATE.invalidate();STATE.exploratory_process_status="Verified "+str(len(changes))+" process changes. Reslice all plates."
            except Exception as e:
                with STATE_LOCK:STATE.exploratory_process_status=str(e);STATE.invalidate()
                LOGGER.write("ERROR","Exploratory process edit: "+traceback.format_exc())
            finally:
                with STATE_LOCK:STATE.process_busy=False;STATE.exploratory_process_busy=False
        try:threading.Thread(target=worker,name="M1D exploratory process",daemon=True).start()
        except Exception as e:
            with STATE_LOCK:STATE.process_busy=False;STATE.exploratory_process_busy=False;STATE.exploratory_process_status=str(e)
        return True

    # Report optional nozzle and process configuration diagnostics.
    def exploratory_diagnostics():
        profile=STATE.profile
        try:
            live=nozzle_snapshot(profile)
            try:process=exploratory_process_snapshot()
            except Exception as e:process="Unavailable: "+str(e)
            LOGGER.write("INFO",f"Exploratory diagnostic profile={profile!r}; printer nozzle arrays={live!r}; process own/effective={process!r}; managed={STATE.nozzle_sessions.get(profile)!r}")
            with STATE_LOCK:STATE.exploratory_process_status="Nozzle and process diagnostics logged."
        except Exception as e:
            LOGGER.write("WARNING","Exploratory diagnostic: "+str(e))
            with STATE_LOCK:STATE.exploratory_process_status="Diagnostic unavailable: "+str(e)

    # ============================================================
    # NATIVE SLICING PIPELINE CORRECTION
    # ============================================================

    # Read the selected process pipeline and its effective value.
    def pipeline_snapshot(bundle=None):
        try:
            b=bundle if bundle is not None else orca.host.preset_bundle()
            printer=b.current_printer_preset().name
            process=b.current_process_preset()
            return (printer,str(process.name),pipeline_names(process.config_value("slicing_pipeline_plugin")),
                    pipeline_names(b.full_config_value("slicing_pipeline_plugin")))
        except Exception:return None

    # Determine whether pipeline correction can be performed without guessing.
    def pipeline_repairable(snap):
        return bool(snap and is_m1d(snap[0]) and snap[2] is not None and snap[2]==snap[3]
                    and pipeline_selection_status(snap[2])!="selected")

    # Schedule a verified process pipeline correction.
    def request_pipeline_correction(expected,*,automatic=False):
        if not pipeline_repairable(expected):return False
        with STATE_LOCK:
            if (STATE.process_busy or STATE.geometry_busy or STATE.revision_busy or STATE.export_token
                    or STATE.profile!=expected[0] or not STATE.enabled):return False
            if automatic and (not STATE.auto_pipeline or STATE.pipeline_auto_attempt==expected):return False
            if automatic:STATE.pipeline_auto_attempt=expected
            STATE.process_busy=True;STATE.pipeline_busy=True
            STATE.pipeline_result="Correcting active process pipeline…"
            signature=revision_signature(STATE)

        # Perform the requested native preset update in the background.
        def worker():
            attempted=False
            try:
                if pipeline_snapshot()!=expected:raise ReviewError("Preset changed; recheck and confirm again")
                target=corrected_pipeline(expected[2])
                tx=orca.host.preset.process.begin_update()
                tx.set("slicing_pipeline_plugin",serialize_pipeline(target))
                with STATE_LOCK:
                    if (STATE.export_token or revision_signature(STATE)!=signature or not STATE.enabled
                            or (automatic and not STATE.auto_pipeline)):
                        raise ReviewError("Controls changed; recheck the pipeline")
                if pipeline_snapshot()!=expected:raise ReviewError("Preset changed; recheck and confirm again")
                attempted=True
                tx.commit()
                if pipeline_snapshot()!=expected[:2]+(target,target):
                    raise ReviewError("Readback not verified; inspect or discard unsaved process edits")
                message=("M1D G-code Processing added." if PIPELINE_NAME not in expected[2]
                         else "M1D G-code Processing selection corrected.")
                with STATE_LOCK:
                    if STATE.profile==expected[0] and STATE.pipeline_identity==expected[:2]:
                        STATE.pipeline_status="selected";STATE.pipeline_warning="";STATE.pipeline_can_repair=False
                        STATE.pipeline_result="";STATE.pipeline_auto_attempt=None
                    if len(STATE.pipeline_notices)<32:
                        STATE.pipeline_notices.append((expected[0],message+" Reslice affected plates."))
                LOGGER.write("INFO","Slicing pipeline corrected "+("automatically" if automatic else "with consent")+"; other pipeline entries preserved")
            except Exception as e:
                with STATE_LOCK:
                    if STATE.profile==expected[0] and STATE.pipeline_identity==expected[:2]:
                        STATE.pipeline_result="Correction unavailable: "+str(e)+". Select the pipeline manually if needed."
                try:record_advisory("slicing",expected[0],"Optional pipeline correction: "+str(e),notify=False)
                except Exception:pass
            finally:
                with STATE_LOCK:
                    if attempted:STATE.control_revision+=1;STATE.invalidate()
                    STATE.process_busy=False;STATE.pipeline_busy=False
        try:threading.Thread(target=worker,name="M1D pipeline correction",daemon=True).start()
        except Exception as e:
            with STATE_LOCK:
                STATE.process_busy=False;STATE.pipeline_busy=False
                STATE.pipeline_result="Correction unavailable: "+str(e)
            return False
        return True

    # ============================================================
    # PROCESS FILAMENT ASSIGNMENT CORRECTION
    # ============================================================

    # Read active process assignments without inspecting object painting.
    def assignment_snapshot():
        """Read only active process defaults; no object or painting inspection."""
        try:
            bundle=orca.host.preset_bundle()
            printer=bundle.current_printer_preset().name
            process=bundle.current_process_preset()
            fields={k:filament_number(bundle.full_config_value(k)) for k in PROCESS_FILAMENT_KEYS}
            own={k:filament_number(process.config_value(k)) for k in PROCESS_FILAMENT_KEYS}
            return printer,process.name,fields,own
        except Exception:
            return None

    # Schedule a correction for incompatible process feature assignments.
    def request_assignment_correction(expected):
        if not expected or not process_filament_issues(expected[2]):return False
        with STATE_LOCK:
            if (STATE.process_busy or STATE.export_token or STATE.geometry_busy or STATE.revision_busy or STATE.profile!=expected[0]
                    or not STATE.enabled or STATE.selection.mode=="Multi"):
                return False
            STATE.process_busy=True
            STATE.assignment_result="Correcting active process settings…"
            signature=revision_signature(STATE)

        # Perform the requested native preset update in the background.
        def worker():
            try:
                if assignment_snapshot()!=expected:
                    raise ReviewError("Process preset changed; review assignments again")
                issues=process_filament_issues(expected[2])
                # Refuse ambiguous effective/own values; user can still edit manually.
                if any(expected[3].get(k)!=v for k,v in issues.items()):
                    raise ReviewError("Process and effective assignments differ; correct manually")
                tx=orca.host.preset.process.begin_update()
                for key in issues:tx.set(key,"1")
                with STATE_LOCK:
                    if STATE.export_token or revision_signature(STATE)!=signature or STATE.profile!=expected[0] or not STATE.enabled:
                        raise ReviewError("Controls changed; review assignments again")
                if assignment_snapshot()!=expected:
                    raise ReviewError("Process preset changed; review assignments again")
                tx.commit()
                actual=assignment_snapshot()
                if (not actual or actual[:2]!=expected[:2] or
                        any(actual[2].get(k)!=1 or actual[3].get(k)!=1 for k in issues)):
                    raise ReviewError("Process correction not verified; review/discard unsaved process edits")
                LOGGER.write("INFO","Process assignments corrected to Filament 1 (unsaved): "+", ".join(issues))
                with STATE_LOCK:
                    STATE.assignment_result="Corrected to Filament 1. Reslice all plates."
                    STATE.invalidate()
            except Exception as e:
                with STATE_LOCK:STATE.assignment_result="Correction unavailable: "+str(e)+". Correct the listed settings manually or continue unchanged."
                try:record_advisory("slicing",expected[0],"Optional process correction: "+str(e),notify=False)
                except Exception:pass
            finally:
                with STATE_LOCK:STATE.process_busy=False
        try:threading.Thread(target=worker,name="M1D assignment correction",daemon=True).start()
        except Exception as e:
            with STATE_LOCK:
                STATE.process_busy=False
                STATE.assignment_result="Correction unavailable: "+str(e)
            try:record_advisory("slicing",expected[0],"Optional process correction unavailable: "+str(e),notify=False)
            except Exception:pass
            return False
        return True

    # ============================================================
    # LEGACY NATIVE FILENAME RESTORATION
    # ============================================================

    # Read the active and effective filename template values.
    def filename_snapshot():
        """Read the current edited process template, and do not infer missing values."""
        try:
            bundle=orca.host.preset_bundle()
            printer=bundle.current_printer_preset().name
            process=bundle.current_process_preset()
            name=process.name
            if not isinstance(name,str) or not name:return None
            # Name alone is used only on hosts that don't expose the additional identity.
            identity=json.dumps([name,str(getattr(process,"file","") or ""),str(getattr(process,"bundle_id","") or "")])
            own=process.config_value("filename_format")
            effective=bundle.full_config_value("filename_format")
            if not isinstance(own,str) or not isinstance(effective,str) or not own:return None
            return printer,identity,own,effective
        except Exception:return None

    # Locate the journal for previously managed filename templates.
    def filename_journal_path():
        return PREF_PATH.with_name("filename-ownership.json")

    # Read and validate the legacy filename recovery journal.
    def filename_journal():
        path=filename_journal_path()
        if not path.exists():return {}
        obj=json.loads(path.read_text(encoding="utf-8"))
        entries=obj.get("entries") if isinstance(obj,dict) else None
        if not isinstance(entries,dict):raise ReviewError("Filename ownership record is unreadable")
        return entries

    # Resolve a native process identity to its preset name.
    def filename_preset_name(key):
        # v0.1.30 stored raw name plus file/bundle metadata. Orca can rebuild
        # the edited preset without changing its canonical name.
        try:
            fields=json.loads(key)
            if isinstance(fields,list) and len(fields)==3 and all(isinstance(v,str) for v in fields):
                return fields[0]
        except (TypeError,ValueError):pass
        return None

    # Check whether a filename value was previously managed by the plugin.
    def filename_owned_value(entry,value):
        # Recovery requires an exact recorded generated value, never just
        # a matching suffix. A bare baseline alone is not ownership evidence.
        if not isinstance(entry,dict) or not all(isinstance(entry.get(k),str) for k in ("base","applied","previous")):
            return False
        if value==entry["base"] or value not in (entry["applied"],entry["previous"]):return False
        choices=[Selection()]+[Selection("Single",t) for t in range(7)]+[Selection(m,t) for m in ("Copy","Mirror") for t in range(1,7)]
        try:return any(filename_with_suffix(entry["base"],c)==value for c in choices)
        except ReviewError:return False

    # Locate the matching legacy filename journal entry.
    def recover_filename_identity(entries,key,own):
        if key in entries:return entries[key]
        name=filename_preset_name(key)
        if not name:return None
        matches=[k for k,e in entries.items() if filename_preset_name(k)==name and filename_owned_value(e,own)]
        if len(matches)>1:raise ReviewError("Multiple filename ownership records match; edit filename template manually")
        if not matches:return None
        LOGGER.start()
        if filename_journal()!=entries:raise ReviewError("Filename ownership changed before recovery")
        old=matches[0]
        entries[key]=entry=entries.pop(old)
        save_preferences(filename_journal_path(),entries=entries)
        LOGGER.write("INFO","Recovered filename ownership for unchanged process name and exact template: "+repr(name))
        return entry

    # Schedule recovery of an exact previously managed filename.
    def request_legacy_filename_recovery():
        """Migration only: restore exact previously owned templates, never add suffixes."""
        with STATE_LOCK:
            if STATE.process_busy or STATE.geometry_busy or STATE.revision_busy or STATE.export_token:return
            profile=STATE.profile
        if not filename_journal_path().exists():return
        snap=filename_snapshot()
        if not snap or snap[0]!=profile:return
        printer,key,own,effective=snap
        failed=(snap,"legacy restoration")
        with STATE_LOCK:
            if STATE.filename_failed==failed:return
        try:
            entries=filename_journal()
            if not entries:return
            if own!=effective:raise ReviewError("Process/effective filename templates differ")
            entry=recover_filename_identity(entries,key,own)
            if not entry:
                if is_m1d(profile) and re.search(r"_(?:Multi|Single_T[0-6]|(?:Copy|Mirror)_T0-T[1-6])(?:\.gcode(?:\.3mf)?)?$",own,re.I):
                    with STATE_LOCK:STATE.filename_recovery_status="Old suffix not recognized; remove it from Filename format manually if desired."
                return
            if not isinstance(entry,dict) or not all(isinstance(entry.get(k),str) for k in ("base","applied","previous")):
                raise ReviewError("Filename ownership entry invalid")
            base=entry["base"]
            if own==base or not filename_owned_value(entry,own):
                # The template is already restored or edited by the user.
                LOGGER.start()
                if filename_journal()!=entries:raise ReviewError("Ownership changed")
                entries.pop(key);save_preferences(filename_journal_path(),entries=entries)
                with STATE_LOCK:STATE.filename_recovery_status="Original or user-edited filename format retained."
                return
        except Exception as e:
            with STATE_LOCK:
                STATE.filename_failed=failed
                STATE.filename_recovery_status="Old template recovery unavailable: "+str(e)+". Edit manually if needed."
            try:LOGGER.write("WARNING","Legacy filename template recovery: "+str(e))
            except Exception:pass
            return
        with STATE_LOCK:
            if STATE.process_busy or STATE.geometry_busy or STATE.revision_busy or STATE.export_token or STATE.profile!=profile:return
            STATE.process_busy=True
            STATE.filename_recovery_status="Restoring old filename template…"

        # Perform the requested native preset update in the background.
        def worker():
            try:
                LOGGER.start()
                if filename_snapshot()!=snap or filename_journal().get(key)!=entry:raise ReviewError("Active preset or ownership changed")
                tx=orca.host.preset.process.begin_update()
                tx.set("filename_format",base)
                if filename_snapshot()!=snap:raise ReviewError("Active preset changed before restore")
                with STATE_LOCK:
                    if STATE.profile!=profile or STATE.export_token:raise ReviewError("Controls changed")
                tx.commit()
                actual=filename_snapshot()
                if not actual or actual[0]!=printer or filename_preset_name(actual[1])!=filename_preset_name(key) or actual[2:]!=(base,base):
                    raise ReviewError("Original template readback failed")
                ledger=filename_journal()
                if ledger.get(key)!=entry:raise ReviewError("Ownership changed after restore")
                ledger.pop(key);save_preferences(filename_journal_path(),entries=ledger)
                with STATE_LOCK:
                    STATE.filename_recovery_status="Original filename format restored."
                    STATE.filename_failed=None
                LOGGER.write("INFO","Restored legacy filename template (unsaved): "+base)
            except Exception as e:
                current=filename_snapshot()
                with STATE_LOCK:
                    STATE.filename_failed=(current or snap,"legacy restoration")
                    STATE.filename_recovery_status="Old template recovery unavailable: "+str(e)+". Edit manually if needed."
                try:LOGGER.write("WARNING","Legacy filename recovery: "+str(e))
                except Exception:pass
            finally:
                with STATE_LOCK:STATE.process_busy=False
        try:threading.Thread(target=worker,name="M1D legacy filename recovery",daemon=True).start()
        except Exception as e:
            with STATE_LOCK:
                STATE.process_busy=False;STATE.filename_failed=failed
                STATE.filename_recovery_status="Old template recovery unavailable: "+str(e)

    # ============================================================
    # M1D CONTROLS PANEL
    # ============================================================

    class ModePanel(orca.script.ScriptPluginCapabilityBase):

        # Initialize dock state, preferences and notification tracking.
        def __init__(self):
            super().__init__()
            self.panel=None
            self.ack=set()
            self.visible=False
            self.manual_hidden=False
            self.last_profile=None
            self.ui_thread=None
            self.active=False
            self.notice_epoch=0
            self.reminders=True
            self.profile_ready=False
            self.startup_messages=[]
            self.startup_show_remaining=0
            self.startup_show_deadline=0.0
            self.startup_show_attempt=0
            self.startup_project_retry=False
            self.assignment_warning=""
            self.assignment_key=None
            self.assignment_prompted=None
            self.assignment_dialog_busy=False

        # Queue a startup diagnostic for logging.
        def startup_note(self,message):
            # Retain a small trace without opening/locking the session log at launch.
            message="M1D startup: "+str(message)
            if len(self.startup_messages)<32 and message not in self.startup_messages:
                self.startup_messages.append(message)
                print(message)

        # Write queued startup diagnostics to the debug log.
        def flush_startup_notes(self):
            while self.startup_messages:
                LOGGER.write("DEBUG",self.startup_messages[0])
                self.startup_messages.pop(0)

        # Load panel preferences and saved management settings.
        def load_preferences(self):
            try:
                self.reminders=load_reminders(PREF_PATH)
                with STATE_LOCK:
                    STATE.thermal=load_thermal(PREF_PATH)
                    prefs=load_preferences(PREF_PATH)
                    STATE.diagnostic_notifications=prefs.get("diagnostic_notifications",True) is not False
                    STATE.slicing_notifications=prefs.get("slicing_notifications",True) is not False
                    STATE.auto_pipeline=prefs.get("auto_pipeline",False) is True
                    STATE.managed_geometry=prefs.get("managed_geometry",True) is not False
                    STATE.nozzle_controls=prefs.get("nozzle_controls",False) is True
                    STATE.show_statistics=prefs.get("show_statistics",False) is True
                    raw=prefs.get("exploratory_nozzles",{})
                    if isinstance(raw,dict):
                        for profile,entry in raw.items():
                            try:
                                STATE.nozzle_sessions[profile]={"physical":physical_nozzle_config(entry["physical"]),
                                    "accepted":[physical_nozzle_config(v) for v in entry["accepted"]],
                                    "original":physical_nozzle_config(entry["original"]) if entry.get("original") is not None else None,
                                    "stop_pending":entry.get("stop_pending",False) is True}
                            except (KeyError,TypeError,ValueError):pass
            except Exception as e:
                self.reminders=True
                self.startup_note("Preference read deferred: "+str(e))

        # Return the capability name used by OrcaSlicer.
        def get_name(self): return "M1D Controls"

        # Initialize the dock and schedule its startup visibility checks.
        def on_load(self):
            # The host can restore its layout before presets or dock creation are ready.
            self.active=True
            self.ui_thread=threading.get_ident()
            self.manual_hidden=False
            self.last_profile=None
            self.profile_ready=False
            self.startup_show_remaining=4
            self.startup_show_deadline=time.monotonic()+45
            self.startup_show_attempt=0
            self.startup_project_retry=True
            self.startup_note("on_load entered")
            self.load_preferences()
            with STATE_LOCK:
                STATE.set_profile("")
                STATE.selection=Selection()
                STATE.invalidate()
            self.retry_dock("on_load")
            if self.profile_ready:
                request_auto_revision();request_legacy_filename_recovery()

        # Retry dock creation or display after the host becomes ready.
        def retry_dock(self,reason):
            try:
                self.refresh()
                self.maybe_auto_pipeline()
            except Exception as e:
                self.startup_note(reason+" preset deferred: "+str(e))
                # Unknown profile only: a loading dock can retry through its UI poll.
                # If a previously resolved profile becomes temporarily unavailable,
                # retain its known identity; user actions still require a successful refresh.
            try:
                if reason in ("refresh","poll"):self.check_assignments(prompt=True)
                self.apply_visibility()
                self.reassert_startup_visibility(reason)
            except Exception as e:
                self.startup_note(reason+" dock deferred: "+str(e))

        # Cancel pending startup visibility attempts.
        def cancel_startup_show(self):
            self.startup_show_remaining=0
            self.startup_project_retry=False

        # Reopen the dock during the bounded startup recovery window.
        def reassert_startup_visibility(self,reason):
            # The Python flag records our last show request, NOT actual native layout
            # visibility. The API has no is_visible() query: retry finitely on UI callbacks.
            if time.monotonic()>self.startup_show_deadline:
                self.cancel_startup_show()
                return
            state=self.snapshot()
            if not self.active or self.manual_hidden or (self.profile_ready and not state["m1d"]):
                self.cancel_startup_show()
                return
            if not state["m1d"] or not self.visible or self.panel is None or not self.panel.is_open():
                return
            if reason in ("refresh","poll") and self.startup_show_remaining>0:
                self.startup_show_remaining-=1
            elif reason in ("NewProject","ProjectOpened","ProjectClosed") and self.startup_project_retry:
                self.startup_project_retry=False
            else:
                return
            self.startup_show_attempt+=1
            self.panel.show()
            self.sync()
            self.startup_note(f"Deferred dock show #{self.startup_show_attempt} ({reason}) requested")

        # Stop panel activity and release session resources.
        def on_unload(self):
            self.active=False
            self.cancel_startup_show()
            self.notice_epoch+=1
            self.panel=None
            self.visible=False
            LOGGER.close()

        # ============================================================
        # PANEL STATE AND PIPELINE STATUS
        # ============================================================

        # Refresh the selected printer and managed state from OrcaSlicer.
        def refresh(self):
            b=orca.host.preset_bundle()
            name=b.current_printer_preset().name
            if not isinstance(name,str) or not name.strip():
                raise RuntimeError("Printer preset not ready")
            count=None
            try:
                count=len(b.current_filament_preset_names())
            except Exception as e:
                self.startup_note("Filament list deferred: "+str(e))
            with STATE_LOCK:
                STATE.set_profile(name,count)
            refresh_nozzle_view(name)
            self.refresh_pipeline(b,name)
            if not self.profile_ready:
                self.profile_ready=True
                self.startup_note("Printer profile resolved: "+name)

        # Update pipeline status for the active process.
        def refresh_pipeline(self,b,profile):
            if not is_m1d(profile):
                with STATE_LOCK:STATE.pipeline_status="";STATE.pipeline_warning=""
                return
            snap=pipeline_snapshot(b)
            process_name=snap[1] if snap else ""
            status=(pipeline_selection_status(snap[2]) if snap and snap[2] is not None and snap[2]==snap[3]
                    else "unknown")
            msg=("" if status=="selected" else
                 "Cannot verify the active process pipeline. Check Process settings and select M1D G-code Processing before local export or network send." if status=="unknown" else
                 "Select M1D G-code Processing in the active process's Slicing pipeline plugin setting. Remove obsolete or duplicate M1D entries. Without the pipeline, local or network exports can bypass M1D processing.")
            with STATE_LOCK:
                STATE.pipeline_status=status;STATE.pipeline_warning=msg
                identity=(profile,process_name)
                if STATE.pipeline_identity!=identity and not STATE.pipeline_busy:
                    STATE.pipeline_result="";STATE.pipeline_auto_attempt=None
                STATE.pipeline_identity=identity
                STATE.pipeline_can_repair=pipeline_repairable(snap)
                if status=="selected" and not STATE.pipeline_busy:
                    STATE.pipeline_result="";STATE.pipeline_auto_attempt=None
                auto_expected=STATE.enabled and STATE.auto_pipeline and STATE.pipeline_can_repair
                key=(profile,process_name,status)
                log=status not in ("unknown","selected") and key not in STATE.pipeline_reported
                if log:STATE.pipeline_reported.add(key)
            if log:record_advisory("slicing",profile,msg,notify=not auto_expected)
            # Preserve startup's deferred log opening; record the classification
            # without dumping other process settings or changing the preset.
            self.startup_note(f"Pipeline selection: process={process_name!r}; status={status}")

        # Attempt an opted-in correction when the active pipeline is repairable.
        def maybe_auto_pipeline(self):
            if not self.active:return
            with STATE_LOCK:
                if not STATE.enabled or not STATE.auto_pipeline or not STATE.pipeline_can_repair:return
            snap=pipeline_snapshot()
            if pipeline_repairable(snap):request_pipeline_correction(snap,automatic=True)

        # Take a consistent panel state snapshot.
        def snapshot(self):
            with STATE_LOCK:
                return dict(profile=STATE.profile,profile_ready=self.profile_ready,m1d=self.profile_ready and is_m1d(STATE.profile),count=STATE.count,
                            mode=STATE.selection.mode,tool=STATE.selection.tool,enabled=STATE.enabled,
                            nozzle_controls=STATE.nozzle_controls,pipeline_status=STATE.pipeline_status,pipeline_warning=STATE.pipeline_warning,pipeline_can_repair=STATE.pipeline_can_repair,pipeline_result=STATE.pipeline_result,auto_pipeline=STATE.auto_pipeline,pipeline_busy=STATE.pipeline_busy,nozzle_view=STATE.nozzle_view,nozzle_status=STATE.nozzle_status,nozzle_feedback=STATE.nozzle_feedback.get(STATE.profile,""),
                            nozzle_busy=STATE.nozzle_busy,geometry_busy=STATE.geometry_busy,export_busy=bool(STATE.export_token),
                            exploratory_process_status=STATE.exploratory_process_status,
                            fresh=STATE.slice_revision==STATE.revision,plugin=VERSION,
                            version=STATE.version,compat=STATE.version in TARGETS,ack=STATE.version in self.ack,
                            log=str(LOG_DIR),reminders=self.reminders,diagnostic_notifications=STATE.diagnostic_notifications,slicing_notifications=STATE.slicing_notifications,thermal=dataclasses.asdict(STATE.thermal),
                            thermal_warning=" ".join(STATE.thermal.warnings()),
                            revision_active=bool((STATE.revision_experiment and STATE.revision_experiment["profile"]==STATE.profile) or (STATE.auto_geometry and STATE.auto_geometry["profile"]==STATE.profile)),
                            managed_geometry=STATE.managed_geometry,show_statistics=STATE.show_statistics,
                            last_statistics=STATE.last_statistics,filename_recovery_status=STATE.filename_recovery_status,assignment_warning=self.assignment_warning,assignment_result=STATE.assignment_result,process_busy=STATE.process_busy,
                            auto_geometry_active=bool(STATE.auto_geometry or (STATE.managed_geometry and STATE.enabled)),
                            geometry_applied=bool(STATE.auto_geometry and STATE.auto_geometry["profile"]==STATE.profile and not STATE.auto_geometry.get("error") and not STATE.geometry_busy and STATE.auto_geometry.get("signature")==revision_signature(STATE)),
                            bed_status=revision_status(),
                            can_restore_geometry=can_restore_geometry(),
                            geometry_recheck=bool(STATE.enabled and STATE.managed_geometry and is_m1d(STATE.profile) and
                                (STATE.profile in STATE.managed_errors or (STATE.auto_geometry and STATE.auto_geometry.get("error")))),
                            progress=dict(stage=STATE.progress["stage"],done=STATE.progress["done"],total=STATE.progress["total"],elapsed=round(time.monotonic()-STATE.progress["started"])) if STATE.progress and STATE.enabled else None)

        # Deliver queued confirmations and notifications to the user.
        def deliver_advisories(self):
            # Only invoked on a known dock/UI callback; never from slicing worker.
            with STATE_LOCK:
                if not self.active or STATE.export_token or STATE.revision_busy: return
                notices=STATE.notices[:];STATE.notices.clear()
                confirmations=STATE.pipeline_notices[:];STATE.pipeline_notices.clear()
                profile=STATE.profile
                enabled={"diagnostic":STATE.diagnostic_notifications,"slicing":STATE.slicing_notifications}
            for p,message in confirmations:
                if p!=profile:continue
                try:
                    ui=orca.host.ui
                    level=getattr(ui.NotificationLevel,"RegularNotificationLevel",ui.NotificationLevel.ImportantNotificationLevel)
                    ui.push_notification(level,message)
                except Exception as e:
                    LOGGER.write("DEBUG",f"Pipeline success notification unavailable (correction remains logged): {e}")
            for category,p,text in notices:
                if p!=profile or not enabled.get(category,False): continue
                try:
                    ui=orca.host.ui
                    ui.push_notification(ui.NotificationLevel.ImportantNotificationLevel,
                        "M1D "+category+" warning: "+text)
                except Exception as e:
                    LOGGER.write("DEBUG",f"Advisory notification unavailable (warning remains logged): {e}")

        # Send current panel state to the visible dock.
        def sync(self):
            if self.visible and self.panel is not None and self.panel.is_open():
                self.panel.post(self.snapshot())

        # ============================================================
        # DOCK VISIBILITY AND USER REMINDERS
        # ============================================================

        # Show or hide the dock according to the selected printer and user preference.
        def apply_visibility(self,force=False):
            if not self.active: return
            profile=self.snapshot()["profile"]
            if profile!=self.last_profile:
                self.last_profile=profile
                self.manual_hidden=False
                self.notice_epoch+=1
            if force:
                self.manual_hidden=False
                self.notice_epoch+=1
            if (self.profile_ready and not is_m1d(profile)) or self.manual_hidden:
                if self.visible and self.panel is not None and self.panel.is_open(): self.panel.hide()
                self.visible=False
                return
            if self.panel is None or not self.panel.is_open():
                self.panel=orca.host.ui.create_dock_panel(html=PAGE,title="M1D Controls",
                          width=340,height=650,dock="right",on_message=self.on_message,on_close=self.on_close)
                self.visible=False
                self.startup_note("Dock created")
            if not self.visible or force:
                self.panel.show()
                self.startup_note("Dock show requested")
            self.visible=True
            self.sync()

        # Open the M1D Controls dock through the native capability.
        def execute(self):
            try:
                if not self.active:
                    self.active=True
                    self.load_preferences()
                    self.startup_note("Manual Run without observed on_load")
                else:
                    self.startup_note("Manual Run after on_load")
                self.ui_thread=threading.get_ident()
                self.cancel_startup_show()
                self.refresh()
                try: self.flush_startup_notes()
                except Exception as e: print("M1D startup log unavailable:",str(e))
                if not is_m1d(self.snapshot()["profile"]):
                    self.apply_visibility()
                    return orca.ExecutionResult.success("Select an M1D printer to open the mode panel")
                self.apply_visibility(force=True)
                request_auto_revision();request_legacy_filename_recovery()
                self.startup_note("Manual Run dock show requested")
                try: self.flush_startup_notes()
                except Exception as e: print("M1D startup log unavailable:",str(e))
                return orca.ExecutionResult.success("M1D Controls opened")
            except Exception as e:
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,str(e))

        # Offer a way to reopen a manually hidden dock.
        def notify_reopen(self):
            # Native, non-blocking notification. Its lifetime is controlled by Orca.
            # Old links become harmless after reopening, switching printers or unloading.
            state=self.snapshot()
            if not self.active or not self.manual_hidden or not state["m1d"]: return
            self.notice_epoch+=1
            epoch=self.notice_epoch
            profile=state["profile"]

            # Reopen the dock only when the notification is still current.
            def reopen():
                if not self.active or not self.manual_hidden or epoch!=self.notice_epoch:
                    return True
                self.ui_thread=threading.get_ident()
                self.refresh()
                if self.snapshot()["profile"]!=profile:
                    return True
                self.apply_visibility(force=True)
                return True
            try:
                ui=orca.host.ui
                ui.push_notification(ui.NotificationLevel.ImportantNotificationLevel,
                          "M1D controls hidden · Print mode: "+state["mode"],
                          hyper_text="Show M1D controls",on_click=reopen)
            except Exception as e:
                # Older builds or unavailable notifications: manual Run still works.
                print("M1D reopen notification unavailable:",str(e))

        # Update visibility state when the user closes the dock.
        def on_close(self,*args):
            self.cancel_startup_show()
            was_visible=self.visible
            self.panel=None
            self.visible=False
            self.manual_hidden=True
            if was_visible: self.notify_reopen()

        # Save whether mode-change reminders are enabled.
        def set_reminders(self,enabled):
            save_reminders(PREF_PATH,enabled)
            self.reminders=bool(enabled)

        # Show the mode-change reminder before changing the selection.
        def confirm_mode(self,mode):
            if not self.reminders:return True
            size=f"Available area: {WIDTH[mode]} × 300 mm."
            html=f"""<!doctype html><html><body style="font-family:var(--orca-font,system-ui);background:var(--orca-bg);color:var(--orca-fg);padding:14px">
<h3>Print mode warning</h3><p>{FILAMENT_WARNING}</p><p>{size} Reslice all plates.</p>
<label><input id="skip" type="checkbox"> Do not remind me again</label>
<p><button onclick="orca.submit({{ok:false}})">Cancel</button>
<button onclick="orca.submit({{ok:true,skip:document.getElementById('skip').checked}})">Continue</button></p></body></html>"""
            try:
                response=orca.host.ui.show_dialog(html=html,title="M1D Mode Warning",width=430,height=300)
            except (AttributeError,TypeError):
                # Native fallback still works if HTML dialog isn't supported by host.
                return orca.host.ui.message(FILAMENT_WARNING+" "+size+" Reslice all plates.",title="M1D Mode Warning",buttons="ok_cancel",icon="warning")=="ok"
            if not isinstance(response,dict) or response.get("ok") is not True:return False
            if response.get("skip") is True:
                try:self.set_reminders(False)
                except OSError as e:
                    print("Could not persist M1D reminder preference:",str(e))
            return True

        # ============================================================
        # FILAMENT AND GEOMETRY CONFIRMATIONS
        # ============================================================

        # Identify the set of incompatible process assignments.
        @staticmethod
        def assignment_identity(snap):
            issues=process_filament_issues(snap[2]) if snap else {}
            return (snap[0],snap[1],tuple(issues.items())) if issues else None

        # Request native correction of approved feature assignments.
        def correct_assignments(self,snap):
            if not request_assignment_correction(snap):
                with STATE_LOCK:
                    STATE.assignment_result="Another operation is active or settings are unavailable. Try again or correct the settings manually."
                try:record_advisory("slicing",STATE.profile,STATE.assignment_result,notify=False)
                except Exception:pass

        # Refresh assignment warnings for the current restricted mode.
        def check_assignments(self,prompt=False):
            # Only UI callbacks; a nested modal/poll cannot open another dialog.
            with STATE_LOCK:
                applicable=STATE.enabled and is_m1d(STATE.profile) and STATE.selection.mode!="Multi"
                if STATE.process_busy or STATE.export_token or self.assignment_dialog_busy:return
            snap=assignment_snapshot() if applicable else None
            issues=process_filament_issues(snap[2]) if snap else {}
            warning="Process assignments: "+assignment_description(issues)+". Use Filament 1." if issues else ""
            key=self.assignment_identity(snap)
            self.assignment_warning=warning
            if key!=self.assignment_key:
                self.assignment_key=key
                with STATE_LOCK:STATE.assignment_result=""
                if key:
                    try:record_advisory("slicing",snap[0],warning,notify=False)
                    except Exception:pass
            if not key:
                self.assignment_prompted=None
            elif prompt and STATE.slicing_notifications and self.visible and key!=self.assignment_prompted:
                self.assignment_prompted=key
                if self.review_assignments(snap)=="correct":
                    self.correct_assignments(snap)

        # Present detected process assignments for user review.
        def review_assignments(self,snap):
            issues=process_filament_issues(snap[2]) if snap else {}
            if not issues:return "continue"
            description=assignment_description(issues)
            details="\n".join(f"{PROCESS_FILAMENT_KEYS[k]}: Filament {v} (not Filament 1)" for k,v in issues.items())
            self.assignment_dialog_busy=True
            try:
                # The native message box is more reliable from a dock callback than
                # opening another WebView. No choice ever implies consent.
                native=getattr(orca.host.ui,"message",None)
                if callable(native):
                    try:
                        decision=native(ASSIGNMENT_RULE+"\n\nThe following settings are not assigned to Filament 1:\n"+details+"\n\nCorrect these process assignments to Filament 1? Changes are unsaved.\nYes: Correct; No: Continue unchanged; Cancel: Cancel this action.",
                                        title="M1D filament assignments",buttons="yes_no_cancel",icon="warning")
                        if decision in ("yes","no","cancel"):
                            return {"yes":"correct","no":"continue","cancel":"cancel"}[decision]
                        # An unsupported/unrecognised response falls through to the explicit HTML dialog.
                    except Exception as e:
                        try:LOGGER.write("DEBUG","Native assignment dialog unavailable: "+str(e))
                        except Exception:pass
                html=f"""<!doctype html><html><body style="font-family:system-ui;padding:14px">
<h3>Process filament assignments</h3><p>{ASSIGNMENT_RULE}</p>
<p>The following settings are not assigned to Filament 1:</p><ul>{"".join(f"<li>{PROCESS_FILAMENT_KEYS[k]}: Filament {v} (not Filament 1)</li>" for k,v in issues.items())}</ul>
<p>Correct only these process defaults to Filament 1? Changes are unsaved. Objects and painting are not checked.</p>
<button onclick="orca.submit({{decision:'cancel'}})">Cancel</button>
<button onclick="orca.submit({{decision:'continue'}})">Continue unchanged</button>
<button onclick="orca.submit({{decision:'correct'}})">Correct to Filament 1</button></body></html>"""
                response=orca.host.ui.show_dialog(html=html,title="M1D filament assignments",width=490,height=440)
                decision=response.get("decision") if isinstance(response,dict) else None
                return decision if decision in ("cancel","continue","correct") else "cancel"
            except Exception as e:
                try:record_advisory("slicing",snap[0],description+"; dialog unavailable: "+str(e)+". Use the sidebar correction button.",notify=False)
                except Exception:pass
                return "continue"
            finally:
                self.assignment_dialog_busy=False

        # Ask for approval before restoring stock geometry.
        def confirm_geometry_restore(self):
            msg=("Restore stock 360 × 300 mm M1D geometry, original seven nozzle ranges, "
                 "and clear custom bed exclusions? This is for a stock physical M1D only. "
                 "Any intentionally customized bed zones will be replaced in the active working preset. "
                 "Other settings and non-plugin start G-code are preserved. Reslice all plates.")
            html=f"""<!doctype html><html><body style="font-family:system-ui;padding:14px"><h3>Restore default M1D geometry?</h3><p>{msg}</p>
<button onclick="orca.submit({{ok:false}})">Cancel</button>
<button onclick="orca.submit({{ok:true}})">Restore geometry</button></body></html>"""
            try:
                response=orca.host.ui.show_dialog(html=html,title="Restore M1D geometry",width=440,height=285)
            except (AttributeError,TypeError):
                return orca.host.ui.message(msg,title="Restore M1D geometry",buttons="ok_cancel",icon="warning")=="ok"
            return isinstance(response,dict) and response.get("ok") is True

        # ============================================================
        # PANEL MESSAGES AND HOST EVENTS
        # ============================================================

        # Handle user actions sent from the embedded control panel.
        def on_message(self,data):
            try:
                if not isinstance(data,dict): return
                action=data.get("action"); value=data.get("value")
                if not self.active or self.assignment_dialog_busy: return
                self.ui_thread=threading.get_ident()
                if action in ("refresh","poll"):
                    if action=="refresh":
                        with STATE_LOCK:STATE.filename_failed=None;STATE.pipeline_auto_attempt=None
                    self.retry_dock(action)
                    request_auto_revision();request_legacy_filename_recovery()
                    refresh_nozzle_view(STATE.profile);self.sync()
                    self.deliver_advisories()
                    if action=="refresh" and is_m1d(STATE.profile):
                        try: LOGGER.write("INFO",f"Manual pipeline recheck: status={STATE.pipeline_status or 'unknown'}")
                        except Exception as e: print("M1D pipeline log unavailable:",str(e))
                    if action=="refresh" or self.profile_ready:
                        try: self.flush_startup_notes()
                        except Exception as e: print("M1D startup log unavailable:",str(e))
                    return
                # Real user input ends startup recovery rather than fighting layout choices.
                self.cancel_startup_show()
                if action!="hide":
                    self.refresh()
                if action=="hide":
                    was_visible=self.visible
                    self.manual_hidden=True
                    self.apply_visibility()
                    if was_visible: self.notify_reopen()
                    return
                self.apply_visibility()
                if action=="poll": return
                if not self.visible: return
                if action in ("nozzle_controls","nozzle_apply","nozzle_forget","nozzle_restore","nozzle_adopt","nozzle_diagnostics","exploratory_process"):
                    if not STATE.enabled or not is_m1d(STATE.profile):return
                    disabling=action=="nozzle_controls" and not bool(value)
                    if action=="nozzle_controls":
                        with STATE_LOCK:
                            busy=bool(STATE.process_busy or STATE.geometry_busy or STATE.revision_busy or STATE.export_token)
                        if busy:self.sync();return
                        with STATE_LOCK:
                            if not disabling or STATE.profile not in STATE.nozzle_sessions:
                                save_preferences(PREF_PATH,nozzle_controls=bool(value))
                                STATE.nozzle_controls=bool(value)
                                STATE.control_revision+=1;STATE.invalidate()
                                refresh_direct=True
                            else:refresh_direct=False
                        if refresh_direct:
                            request_auto_revision();refresh_nozzle_view(STATE.profile);self.sync();return
                        action="nozzle_forget"
                    if not STATE.nozzle_controls and action!="nozzle_forget":
                        self.sync();return
                    if action=="nozzle_diagnostics":exploratory_diagnostics()
                    elif action=="exploratory_process":request_exploratory_process(value)
                    elif action=="nozzle_apply":request_nozzle_update(value)
                    else:
                        profile=STATE.profile
                        current=nozzle_snapshot(profile)
                        if action=="nozzle_adopt" and STATE.selection.mode!="Multi":
                            raise ReviewError("Switch to Multi before adopting physical nozzle values")
                        if action!="nozzle_adopt" and profile not in STATE.nozzle_sessions:
                            raise ReviewError("No managed configuration to restore")
                        msg=("Adopt native nozzle diameters? Layer limits for changed diameters will reset to 20–80%; unchanged tools retain their native limits. Verify actual installed tools." if action=="nozzle_adopt" else
                             ("Restore all original preset nozzle diameters and layer limits, then stop management?" if STATE.nozzle_sessions[profile].get("original") is not None else "This older session has no saved original preset. Restore the managed physical values and stop management WITHOUT restoring the original? Restore original values manually from your backup.") if action=="nozzle_forget" else
                             "Reapply the managed nozzle configuration for the selected mode, replacing external nozzle edits?")
                        try:
                            response=orca.host.ui.show_dialog(html=f"""<!doctype html><html><body style="font-family:system-ui;padding:14px"><p>{msg}</p><p>Only nozzle diameters and managed layer limits are affected. Reslice all plates.</p><button onclick="orca.submit({{ok:false}})">Cancel</button><button onclick="orca.submit({{ok:true}})">Confirm</button></body></html>""",title="M1D nozzle recovery",width=450,height=230)
                            confirmed=isinstance(response,dict) and response.get("ok") is True
                        except (AttributeError,TypeError):
                            confirmed=orca.host.ui.message(msg+" Reslice all plates.",title="M1D nozzle recovery",buttons="ok_cancel",icon="warning")=="ok"
                        if confirmed and STATE.profile==profile:
                            request_nozzle_update(forget=action=="nozzle_forget",restore=action=="nozzle_restore",adopt=action=="nozzle_adopt",confirmed=current,disable_controls=disabling)
                    refresh_nozzle_view(STATE.profile)
                    self.sync();return
                if action=="correct_pipeline":
                    expected=pipeline_snapshot()
                    if not pipeline_repairable(expected):
                        with STATE_LOCK:STATE.pipeline_result="Cannot safely edit this list; select the pipeline manually and recheck."
                        self.sync();return
                    msg="Select M1D G-code Processing in the active process preset? Other pipeline entries are preserved. Reslice all plates."
                    try:
                        response=orca.host.ui.show_dialog(html="""<!doctype html><html><body style="font-family:system-ui;padding:14px"><p>Correct the active process slicing pipeline? Other pipeline entries are preserved. Reslice all plates.</p><button onclick="orca.submit({ok:false})">Cancel</button><button onclick="orca.submit({ok:true})">Correct pipeline</button></body></html>""",title="M1D slicing pipeline",width=450,height=230)
                        confirmed=isinstance(response,dict) and response.get("ok") is True
                    except (AttributeError,TypeError):
                        confirmed=orca.host.ui.message(msg,title="M1D slicing pipeline",buttons="ok_cancel",icon="warning")=="ok"
                    if confirmed:request_pipeline_correction(expected)
                    self.sync();return
                if action=="recheck_geometry":
                    recheck_geometry()
                    self.sync();return
                if action=="restore_geometry":
                    with STATE_LOCK:
                        if not can_restore_geometry(): raise ReviewError("Geometry reset unavailable; check log")
                        profile=STATE.profile
                    # Bind consent to the exact snapshot, not just preset name.
                    previous=geometry_snapshot(profile)
                    recover_geometry_baseline(previous,manual=True)
                    if not self.confirm_geometry_restore(): self.sync(); return
                    self.refresh()
                    request_auto_geometry(recovery=(profile,previous))
                    self.sync()
                    return
                correction=None
                if action in ("correct_assignments","review_assignments","continue_assignments"):
                    if STATE.enabled and is_m1d(STATE.profile) and STATE.selection.mode!="Multi":
                        snap=assignment_snapshot()
                        self.assignment_prompted=self.assignment_identity(snap)
                        if action!="continue_assignments":
                            self.correct_assignments(snap)
                        else:
                            with STATE_LOCK:STATE.assignment_result="Continuing unchanged; review settings before printing."
                    self.check_assignments();self.sync();return
                if action=="mode" and STATE.enabled and is_m1d(STATE.profile) and value!=STATE.selection.mode:
                    if value not in MODE_FOOTER: raise ReviewError("Invalid mode")
                    if value!="Multi" and not self.confirm_mode(value): self.sync(); return
                    if value!="Multi" and STATE.slicing_notifications:
                        snap=assignment_snapshot()
                        decision=self.review_assignments(snap)
                        self.assignment_prompted=self.assignment_identity(snap)
                        if decision=="cancel": self.sync();return
                        if decision=="correct":correction=snap
                with STATE_LOCK:
                    if action=="enabled":
                        STATE.enabled=bool(value)
                        STATE.selection=Selection()
                        STATE.control_revision+=1
                        STATE.invalidate()
                    elif action=="managed_geometry":
                        save_preferences(PREF_PATH,managed_geometry=bool(value))
                        STATE.managed_geometry=bool(value)
                        if not value and not STATE.auto_geometry:
                            STATE.managed_errors.pop(STATE.profile,None)
                        STATE.control_revision+=1;STATE.invalidate()
                    elif action=="auto_pipeline":
                        save_preferences(PREF_PATH,auto_pipeline=bool(value))
                        STATE.auto_pipeline=bool(value)
                        STATE.pipeline_auto_attempt=None
                    elif action=="show_statistics":
                        save_preferences(PREF_PATH,show_statistics=bool(value))
                        STATE.show_statistics=bool(value)
                    elif action=="reminders":
                        self.set_reminders(bool(value))
                    elif action in ("diagnostic_notifications","slicing_notifications"):
                        save_preferences(PREF_PATH,**{action:bool(value)})
                        setattr(STATE,action,bool(value))
                        if not value:
                            category="diagnostic" if action=="diagnostic_notifications" else "slicing"
                            STATE.notices=[item for item in STATE.notices if item[0]!=category]
                    elif action in ("thermal","thermal_defaults"):
                        new=ThermalSettings(**value) if action=="thermal" else ThermalSettings()
                        save_preferences(PREF_PATH,thermal=dataclasses.asdict(new))
                        if new!=STATE.thermal:
                            STATE.thermal=new;STATE.control_revision+=1;STATE.invalidate()
                    elif action=="ack": self.ack.add(STATE.version)
                    elif STATE.enabled and is_m1d(STATE.profile):
                        if action=="mode":
                            if value not in MODE_FOOTER: raise ReviewError("Invalid mode")
                            STATE.set_mode(value)
                        elif action=="tool": STATE.set_tool(value)
                    LOGGER.write("DEBUG",f"UI {action}: {STATE.selection}; profile={STATE.profile}; revision={STATE.revision}")
                if action=="auto_pipeline" and value:
                    self.refresh();self.maybe_auto_pipeline()
                self.check_assignments()
                if correction:self.correct_assignments(correction)
                self.check_assignments()
                request_auto_revision();request_legacy_filename_recovery()
                self.sync()
            except Exception as e:
                try: LOGGER.write("ERROR",traceback.format_exc())
                except Exception: pass
                orca.host.ui.message(str(e),title="M1D error",icon="error")
                self.sync()

        # Respond to native printer, process and slice lifecycle events.
        def on_lifecycle_event(self,event,ctx):
            # Never call dock UI on slicing/worker events. Only retry on known UI-thread events.
            name=str(event).split(".")[-1]
            printer_selected=name=="PresetSelected" and str(getattr(ctx,"msg","")).lower()=="printer"
            with STATE_LOCK:
                if name=="PresetSelected":
                    if str(getattr(ctx,"msg","")).lower()=="printer":
                        selected=getattr(ctx,"name",None)
                        if isinstance(selected,str) and selected.strip():
                            STATE.set_profile(selected)
                        else:
                            STATE.invalidate()
                    else:
                        STATE.invalidate()
                elif name in ("NewProject","ProjectOpened","ProjectClosed"):
                    STATE.selection=Selection(); STATE.control_revision+=1; STATE.invalidate()
                elif name in ("ObjectAdded","ObjectDeleted","ObjectChanged","ObjectTransformed",
                              "PlateCreated","PlateDeleted","PresetSaved"):
                    STATE.invalidate()
                elif name=="SliceStarted":
                    STATE.slice_revision=STATE.revision
                elif name=="SlicingJobComplete" and getattr(ctx,"code",None)!=orca.LifecycleEvtCode.Ok:
                    STATE.slice_revision=-1
            # During startup, any documented UI edit/project/preset event can retry.
            # Once the dock is ready, only project and printer changes need this work.
            retry_events=("NewProject","ProjectOpened","ProjectClosed","ProjectDirtyChanged",
                          "PlateCreated","PlateDeleted","PlateSelected","PlateRenamed",
                          "ObjectAdded","ObjectDeleted","ObjectChanged","ObjectTransformed",
                          "ObjectRenamed","PresetSelected","PresetSaved")
            pending=not self.profile_ready or (is_m1d(STATE.profile) and not self.visible and not self.manual_hidden)
            if (self.active and self.ui_thread==threading.get_ident() and
                    (name=="PresetSelected" or name in ("NewProject","ProjectOpened","ProjectClosed")
                     or (pending and name in retry_events))):
                self.retry_dock(name)
                request_auto_revision();request_legacy_filename_recovery()
                if name in ("NewProject","ProjectOpened","ProjectClosed") and LOGGER.started:
                    try: self.flush_startup_notes()
                    except Exception as e: print("M1D startup log unavailable:",str(e))

    # ============================================================
    # DEVELOPMENT REVISION CAPABILITY
    # ============================================================

    class ExperimentalRevision(orca.script.ScriptPluginCapabilityBase):

        # Return the capability name used by OrcaSlicer.
        def get_name(self): return "M1D Experimental Slice Invalidation"

        # Run the selected native capability.
        def execute(self):
            try:
                with STATE_LOCK: restoring=STATE.revision_experiment is not None
                token=revision_transaction(enable=not restoring,restore=restoring)
                return orca.ExecutionResult.success("Original start G-code restored; reslice all plates" if restoring else f"Revision {token} verified. Automatic invalidation enabled for this session and preset; do not save experimental edits.")
            except Exception as e:
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,str(e))

    # ============================================================
    # NATIVE PRINTABLE AREA MANAGEMENT
    # ============================================================

    # Read the active and effective native bed geometry.
    def geometry_snapshot(profile):
        bundle=orca.host.preset_bundle()
        preset=bundle.current_printer_preset()
        if preset.name!=profile or not is_m1d(profile):
            raise ReviewError("Select the original M1D preset")
        LOGGER.write("DEBUG",f"Geometry raw nozzle ranges {profile!r}: preset={preset.config_value('extruder_printable_area')!r}; effective={bundle.full_config_value('extruder_printable_area')!r}")
        for diagnostic_key in ("extruder_printable_height","printable_height","printer_extruder_id","nozzle_diameter"):
            try:
                LOGGER.write("DEBUG",f"Geometry diagnostic {diagnostic_key}: preset={preset.config_value(diagnostic_key)!r}; effective={bundle.full_config_value(diagnostic_key)!r}")
            except Exception as e:
                LOGGER.write("DEBUG",f"Geometry diagnostic {diagnostic_key} unavailable: {e}")
        own=read_bed_values(preset)
        effective={key:point_string(bundle.full_config_value(key)) for key in BED_KEYS[:3]}
        LOGGER.write("DEBUG",f"Geometry snapshot {profile!r}: preset={own!r}; effective={effective!r}")
        return own,effective

    # Apply an explicit verified native geometry change.
    def geometry_transaction():
        # Manual, single-key, session-local experiment; never save a preset.
        owner=False
        try:
            with STATE_LOCK:
                if STATE.geometry_busy or STATE.revision_busy or STATE.export_token:
                    raise ReviewError("Another M1D operation is active")
                if STATE.managed_geometry or STATE.auto_geometry:
                    raise ReviewError("Disable automatic geometry and wait for restoration first")
                if STATE.revision_experiment:
                    raise ReviewError("Restore Experimental Slice Invalidation first by running it again")
                STATE.geometry_busy=True; owner=True
                profile=STATE.profile
                mode=STATE.selection.mode
                old=STATE.geometry_experiment
                if not is_m1d(profile) or (not old and not STATE.enabled):
                    raise ReviewError("Select an enabled M1D printer")
                if old and old["profile"]!=profile:
                    raise ReviewError("Return to the original geometry experiment preset")
            LOGGER.start()
            own,effective=geometry_snapshot(profile)
            if old:
                base=old["base"]; base_effective=old["base_effective"]; key=old["key"]
                # A failed/unknown geometry write is not safe to reverse through
                # the same serializer. Allow manual discard, or known exact state.
                if (own,effective)==(base,base_effective):
                    if old.get("error"):
                        raise ReviewError("Baseline readback restored, but native refresh was not verified; discard remaining edits and restart Orca before exporting")
                    with STATE_LOCK:
                        STATE.geometry_experiment=None; STATE.invalidate()
                    return "Original geometry already restored; reslice"
                if (own,effective)!=(old["desired"],old["desired_effective"]):
                    raise ReviewError("Unexpected geometry readback; discard experimental preset edits manually, then Run again")
                desired=base; expected_effective=base_effective
            else:
                if mode=="Multi":
                    raise ReviewError("Select Single, Copy or Mirror before running the geometry experiment")
                if own["printable_area"]!=FULL_BED or own["extruder_printable_area"]!=MULTI_TOOLS or own["bed_exclude_area"] not in ("","0x0"):
                    raise ReviewError("Geometry does not match the known stock M1D baseline; no changes made")
                if any(own[k]!=effective[k] for k in BED_KEYS[:3]):
                    raise ReviewError("Preset and effective bed geometry differ; no changes made (see log)")
                if REVISION_PREFIX.strip() in own["machine_start_gcode"] or CYCLE_PREFIX.strip() in own["machine_start_gcode"]:
                    raise ReviewError("Discard previous slice revision edits first")
                base=own; base_effective=effective
                key="extruder_printable_area" if mode=="Single" else "bed_exclude_area"
                # Native v0.1.19 confirmed the empty-list preset write, but
                # Orca still reported zero nozzle bounds. Use explicit full-bed
                # polygons and trigger a real bed-shape refresh independently.
                value="#".join([FULL_BED]*7) if mode=="Single" else rect(WIDTH[mode],360)
                desired=dict(own); desired[key]=value
                expected_effective=dict(effective); expected_effective[key]=value
            LOGGER.write("INFO",f"Geometry experiment: profile={profile!r}, mode={mode}, restoring={bool(old)}, key={key}, value={desired[key]!r}")
            tx=orca.host.preset.printer.begin_update()
            tx.set(key,desired[key])
            if geometry_snapshot(profile)!=(own,effective):
                raise ReviewError("Preset changed while staging geometry; abort")
            with STATE_LOCK:
                if STATE.profile!=profile or (not old and STATE.selection.mode!=mode):
                    raise ReviewError("Controls changed while staging geometry; retry")
                if not old:
                    STATE.geometry_experiment=dict(profile=profile,mode=mode,key=key,
                        base=base,base_effective=base_effective,desired=desired,desired_effective=expected_effective,error=None)
                STATE.invalidate()
            result=tx.commit()
            LOGGER.write("DEBUG",f"Geometry transaction result: {result!r}")
            returned=geometry_snapshot(profile)
            if returned!=(desired,expected_effective):
                raise ReviewError("Geometry failed strict preset/effective readback; discard experimental edits manually; do not slice or export")
            if key=="extruder_printable_area":
                # The published Plater change handler refreshes the bed on
                # bed_exclude_area changes, but not on extruder_printable_area.
                # Use two separate, actual changes to the known exclusion key,
                # AFTER the nozzle write has verified. Restore the exact original
                # exclusion shape before returning. Offline only, export locked.
                pulse=rect(WIDTH["Copy"],360)
                if desired["bed_exclude_area"] not in ("","0x0"):
                    raise ReviewError("Unexpected original exclusion; refresh refused")
                LOGGER.write("INFO","Single nozzle-area readback verified; starting exclusion refresh pulse")
                for value in (pulse,desired["bed_exclude_area"]):
                    before=geometry_snapshot(profile)
                    with STATE_LOCK:
                        if STATE.profile!=profile:
                            raise ReviewError("Active printer changed during geometry refresh; discard experimental edits")
                    expected_own=dict(desired);expected_own["bed_exclude_area"]=value
                    expected_full=dict(expected_effective);expected_full["bed_exclude_area"]=value
                    # Do not write over unrelated external modifications.
                    # First step must start at desired, second at the exact pulse.
                    prior_own=dict(desired);prior_full=dict(expected_effective)
                    if value!=pulse:
                        prior_own["bed_exclude_area"]=pulse;prior_full["bed_exclude_area"]=pulse
                    if before!=(prior_own,prior_full):
                        raise ReviewError("Unexpected geometry before exclusion refresh; discard experimental edits")
                    refresh=orca.host.preset.printer.begin_update()
                    refresh.set("bed_exclude_area",value)
                    if geometry_snapshot(profile)!=before:
                        raise ReviewError("Preset changed while staging exclusion refresh; discard experimental edits")
                    with STATE_LOCK:
                        if STATE.profile!=profile:
                            raise ReviewError("Active printer changed while staging refresh; discard experimental edits")
                    LOGGER.write("INFO",f"Geometry refresh pulse: bed_exclude_area={value!r}")
                    refresh_result=refresh.commit()
                    LOGGER.write("DEBUG",f"Geometry refresh result: {refresh_result!r}")
                    if geometry_snapshot(profile)!=(expected_own,expected_full):
                        raise ReviewError("Exclusion refresh failed strict readback; discard experimental edits; do not slice or export")
                LOGGER.write("INFO","Single exclusion refresh complete; original exclusion restored; native visual/slice test pending")
            with STATE_LOCK:
                if old: STATE.geometry_experiment=None
                STATE.invalidate()
            LOGGER.write("INFO","Geometry restoration verified" if old else "Geometry readback verified; native visual and slice test pending")
            return ("Original geometry restored; reslice" if old else
                    f"{mode} geometry readback verified. Offline visual/slice test only. Run again to restore; do not save preset.")
        except Exception as e:
            if owner:
                with STATE_LOCK:
                    if STATE.geometry_experiment:
                        STATE.geometry_experiment["error"]=str(e);STATE.invalidate()
            try: LOGGER.write("ERROR","Geometry experiment: "+traceback.format_exc())
            except Exception: pass
            raise
        finally:
            if owner:
                with STATE_LOCK: STATE.geometry_busy=False

    # Apply mode-specific geometry or restore a managed baseline.
    def auto_geometry_transaction(*,enable=False,stop=False,claimed=False,managed=False,recovery=None):
        # One owner across all preset operations, with one immutable baseline.
        # No host call while holding STATE_LOCK.
        owner=claimed
        relevant=False
        try:
            with STATE_LOCK:
                if not owner:
                    if STATE.geometry_busy or STATE.revision_busy or STATE.export_token:
                        raise ReviewError("Another M1D operation is active")
                    if STATE.geometry_experiment or STATE.revision_experiment:
                        raise ReviewError("Restore the other experiment first")
                    if STATE.managed_geometry and not managed:
                        raise ReviewError("Disable automatic geometry first to run the offline experiment")
                    STATE.geometry_busy=True;owner=True
                profile=STATE.profile
                sig=revision_signature(STATE)
                mode=STATE.selection.mode
                old=STATE.auto_geometry
                if old:managed=bool(old.get("managed"))
                if not is_m1d(profile) or (not stop and not STATE.enabled):
                    raise ReviewError("Select an enabled M1D preset")
                if old and old["profile"]!=profile:
                    raise ReviewError("Return to the original automatic geometry preset first")
                if old and old.get("error") and not recovery:
                    raise ReviewError("Automatic geometry has an uncertain edit; discard edits and restart Orca")
                if not old and not enable:
                    raise ReviewError("Automatic geometry not enabled")
                relevant=True
            LOGGER.start()
            current=geometry_snapshot(profile)
            markers=[]
            if recovery and (profile!=recovery[0] or current!=recovery[1]):
                relevant=False  # no write, keep original unknown-geometry latch
                raise ReviewError("Preset changed after reset confirmation; no geometry edits made; retry")
            if recovery:
                base,markers=recover_geometry_baseline(current,manual=True)
                with STATE_LOCK:
                    if STATE.profile!=profile or not STATE.enabled or not STATE.managed_geometry:raise ReviewError("Recovery state changed")
                    STATE.set_mode("Multi");mode=STATE.selection.mode;sig=revision_signature(STATE)
                LOGGER.write("INFO",f"Geometry recovery confirmed manual: {profile!r}; previous={current!r}; baseline={base!r}; removed markers={markers!r}")
            elif old:
                base=old["base"]
                # On switching away Orca may discard unsaved edits. A complete
                # exact baseline is known, but no partial external edits allowed.
                if current!=old["applied"] and current!=base:
                    raise ReviewError("Preset changed outside automatic geometry; discard edits and restart")
            else:
                if managed:
                    base,markers=recover_geometry_baseline(current,manual=recovery is not None)
                    if base!=current:
                        with STATE_LOCK:
                            if STATE.profile!=profile or STATE.count!=7 or not STATE.enabled or not STATE.managed_geometry:
                                raise ReviewError("Recovery requires the active M1D and seven filament slots")
                            STATE.set_mode("Multi")
                            mode=STATE.selection.mode;sig=revision_signature(STATE)
                        LOGGER.write("INFO",f"Geometry recovery {'confirmed manual' if recovery else 'recognized automatic'}: {profile!r}; previous={current!r}; baseline={base!r}; removed markers={markers!r}")
                else:
                    # Owner offline experiment retains its strict original baseline.
                    own,full=current
                    if own["printable_area"]!=FULL_BED or own["extruder_printable_area"]!=MULTI_TOOLS or own["bed_exclude_area"] not in ("","0x0"):
                        raise ReviewError(UNKNOWN_GEOMETRY)
                    if any(own[k]!=full[k] for k in BED_KEYS[:3]):
                        raise ReviewError("Preset and effective geometry differ")
                    if any(p.strip() in own["machine_start_gcode"] for p in (REVISION_PREFIX,CYCLE_PREFIX)):
                        raise ReviewError("Discard older revision edits before enabling")
                    base=current
            target_own=dict(base[0]);target_full=dict(base[1])
            if not stop:
                if mode=="Single":
                    target_own["extruder_printable_area"]="#".join([FULL_BED]*7)
                elif mode in ("Copy","Mirror"):
                    target_own["bed_exclude_area"]=rect(WIDTH[mode],360)
                for key in BED_KEYS[:3]: target_full[key]=target_own[key]
                with STATE_LOCK:
                    if STATE.profile!=profile: raise ReviewError("Active printer changed before revision allocation")
                    token,cycle=next_revision(PREF_PATH)
                    # Preferences might have been reset/reinstalled. Never reuse
                    # a previously present revision marker in the recovered slice.
                    old_cycles=[int(line[len(CYCLE_PREFIX):]) for line in markers if line.startswith(CYCLE_PREFIX)]
                    if old_cycles and int(cycle)<=max(old_cycles):
                        cycle=str(max(old_cycles)+1)
                        save_preferences(PREF_PATH,slice_revision_counter=int(token),slice_revision_cycle=int(cycle))
                target_own["machine_start_gcode"]=revision_start(base[0]["machine_start_gcode"],token,cycle)
            else: token=cycle=None
            with STATE_LOCK:
                if STATE.profile!=profile:
                    raise ReviewError("Active printer changed before automatic geometry")
                if not old or recovery:
                    STATE.auto_geometry=dict(profile=profile,base=base,applied=current,signature=None,
                                             mode=mode,token=None,cycle=None,error=None,managed=managed)
                STATE.invalidate()
            LOGGER.write("INFO",f"Automatic geometry: profile={profile!r}; target={mode}; stop={stop}; signature={sig!r}; revision={token}/{cycle}")

            # Apply one checked native geometry field update.
            def edit(key,value):
                nonlocal current
                if current[0][key]==value: return
                if geometry_snapshot(profile)!=current:
                    raise ReviewError("Unexpected geometry before automatic edit")
                expected_own=dict(current[0]);expected_full=dict(current[1])
                expected_own[key]=value
                if key in BED_KEYS[:3]:expected_full[key]=value
                tx=orca.host.preset.printer.begin_update()
                tx.set(key,value)
                if geometry_snapshot(profile)!=current:
                    raise ReviewError("Preset changed while staging automatic edit")
                with STATE_LOCK:
                    if STATE.profile!=profile: raise ReviewError("Active printer changed during automatic edit")
                LOGGER.write("INFO",f"Automatic geometry edit: {key}={value!r}")
                result=tx.commit()
                LOGGER.write("DEBUG",f"Automatic geometry commit: {result!r}")
                actual=geometry_snapshot(profile)
                if actual!=(expected_own,expected_full):
                    raise ReviewError("Automatic geometry readback failed; discard edits and restart Orca")
                current=actual
            # Marker first, so an abandoned edited preset cannot later export
            # unnoticed, and last on restoration. Native geometry writes also
            # invalidate the slice. No geometry writes for a tool/thermal change.
            if not stop: edit("machine_start_gcode",target_own["machine_start_gcode"])
            bed_changed=current[0]["printable_area"]!=target_own["printable_area"]
            if bed_changed: edit("printable_area",target_own["printable_area"])
            nozzle_changed=current[0]["extruder_printable_area"]!=target_own["extruder_printable_area"]
            if nozzle_changed:
                edit("extruder_printable_area",target_own["extruder_printable_area"])
                # A known exclusion change triggers the native bed refresh.
                # If desired exclusion already differs, it is itself that trigger;
                # otherwise pulse to a distinct rectangle then restore it.
            if nozzle_changed or bed_changed or recovery:
                if current[0]["bed_exclude_area"]==target_own["bed_exclude_area"]:
                    pulse=next(v for v in (rect(WIDTH["Copy"],360),rect(WIDTH["Mirror"],360)) if v!=current[0]["bed_exclude_area"])
                    edit("bed_exclude_area",pulse)
            edit("bed_exclude_area",target_own["bed_exclude_area"])
            if stop:edit("machine_start_gcode",target_own["machine_start_gcode"])
            if current!=(target_own,target_full) or geometry_snapshot(profile)!=current:
                raise ReviewError("Final automatic geometry readback failed")
            with STATE_LOCK:
                if stop:
                    STATE.auto_geometry=None
                    STATE.managed_errors.pop(profile,None)
                    STATE.set_mode("Multi")
                else:
                    STATE.auto_geometry.update(applied=current,signature=sig,mode=mode,token=token,cycle=cycle,error=None)
                    STATE.managed_errors.pop(profile,None)
                STATE.invalidate()
            LOGGER.write("INFO",f"Automatic geometry {'restored' if stop else 'verified'}: {mode}; revision={token}/{cycle}")
            return "Original geometry and start G-code restored; reslice" if stop else f"Automatic geometry {mode} verified; mode changes update automatically."+("" if managed else " Offline test only.")
        except Exception as e:
            if owner:
                with STATE_LOCK:
                    if relevant and STATE.auto_geometry:
                        STATE.auto_geometry["error"]=str(e);STATE.invalidate()
                    elif relevant and managed:
                        STATE.managed_errors[profile]=str(e);STATE.invalidate()
                try: LOGGER.write("ERROR","Automatic geometry: "+traceback.format_exc())
                except Exception: pass
            raise
        finally:
            if owner:
                with STATE_LOCK: STATE.geometry_busy=False

    # Refresh managed geometry after native preset values are reconciled.
    def recheck_geometry():
        # User-requested retry only if the existing baseline is recognizable.
        with STATE_LOCK:
            profile=STATE.profile;old=STATE.auto_geometry
            if (not STATE.enabled or not STATE.managed_geometry or not is_m1d(profile)
                or STATE.count!=7 or STATE.process_busy or STATE.geometry_busy or STATE.revision_busy or STATE.export_token
                or (old and old["profile"]!=profile)):return False
            if not (STATE.managed_errors.get(profile) or (old and old.get("error"))):return False
        try:
            current=geometry_snapshot(profile)
            if old:
                if current!=old["base"] and current!=old["applied"]:
                    raise ReviewError("Geometry differs from known baseline; use explicit Restore Default M1D Geometry or discard edits")
            else:recover_geometry_baseline(current)
        except Exception as e:
            LOGGER.write("INFO","Geometry recheck: "+str(e))
            record_advisory("diagnostic",profile,"Geometry recheck: "+str(e),notify=False)
            return False
        with STATE_LOCK:
            if STATE.profile!=profile or STATE.auto_geometry is not old or STATE.process_busy or STATE.geometry_busy or STATE.export_token:return False
            STATE.managed_errors.pop(profile,None)
            if old:old["error"]=None;old["signature"]=None
        request_auto_geometry()
        return True

    # Schedule an automatic geometry update or restoration.
    def request_auto_geometry(recovery=None):
        with STATE_LOCK:
            if recovery and (STATE.profile!=recovery[0] or not can_restore_geometry()):
                raise ReviewError("Geometry reset no longer available; retry")
            if STATE.process_busy or STATE.geometry_busy or STATE.revision_busy or STATE.export_token or STATE.geometry_experiment or STATE.revision_experiment:
                return
            a=STATE.auto_geometry
            # Never mutate an inactive preset; park managed sessions in memory
            # until that precise preset is selected again. Manual test stays paused.
            if a and a["profile"]!=STATE.profile:
                if not a.get("managed"):return
                STATE.managed_sessions[a["profile"]]=a
                STATE.auto_geometry=None
                a=None
            if not a and STATE.profile in STATE.managed_sessions:
                a=STATE.managed_sessions.pop(STATE.profile)
                STATE.auto_geometry=a
            if not is_m1d(STATE.profile):return
            if a and a.get("error") and not recovery:return
            if not a and (not STATE.enabled or not STATE.managed_geometry or (STATE.profile in STATE.managed_errors and not recovery)):return
            managed=bool(a.get("managed")) if a else True
            stopping=bool(a and (not STATE.enabled or (managed and not STATE.managed_geometry)))
            if a and not stopping and not recovery and a["signature"]==revision_signature(STATE):return
            enabling=not a
            STATE.geometry_busy=True;STATE.invalidate()

        # Perform the requested native preset update in the background.
        def worker():
            try:auto_geometry_transaction(enable=enabling,stop=stopping,claimed=True,managed=managed,recovery=recovery)
            except Exception:pass # Logged and shown by dock poll
        try:threading.Thread(target=worker,name="M1D geometry update",daemon=True).start()
        except Exception as e:
            with STATE_LOCK:
                STATE.geometry_busy=False
                if STATE.auto_geometry:STATE.auto_geometry["error"]=str(e)
                elif managed:STATE.managed_errors[STATE.profile]=str(e)
            LOGGER.write("ERROR","Could not start geometry worker: "+str(e))

    # ============================================================
    # DEVELOPMENT GEOMETRY CAPABILITIES
    # ============================================================

    class AutomaticGeometry(orca.script.ScriptPluginCapabilityBase):

        # Return the capability name used by OrcaSlicer.
        def get_name(self): return "M1D Automatic Geometry (offline only)"

        # Run the selected native capability.
        def execute(self):
            try:
                with STATE_LOCK:
                    if STATE.managed_geometry or (STATE.auto_geometry and STATE.auto_geometry.get("managed")):
                        raise ReviewError("Disable automatic geometry in M1D Controls first")
                    stop=STATE.auto_geometry is not None
                return orca.ExecutionResult.success(auto_geometry_transaction(enable=not stop,stop=stop))
            except Exception as e:
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,str(e))

    class ExperimentalGeometry(orca.script.ScriptPluginCapabilityBase):

        # Return the capability name used by OrcaSlicer.
        def get_name(self): return "M1D Experimental Bed Geometry (offline only)"

        # Run the selected native capability.
        def execute(self):
            try: return orca.ExecutionResult.success(geometry_transaction())
            except Exception as e:
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,str(e))

    class BedDiagnostics(orca.script.ScriptPluginCapabilityBase):

        # Return the capability name used by OrcaSlicer.
        def get_name(self): return "M1D Bed Geometry Diagnostics (read only)"

        # Run the selected native capability.
        def execute(self):
            try:
                preset=orca.host.preset_bundle().current_printer_preset()
                if not is_m1d(preset.name): raise ReviewError("Select an M1D printer")
                LOGGER.write("INFO",f"Read-only geometry diagnostic for {preset.name!r}")
                for key in BED_KEYS[:3]:
                    value=preset.config_value(key)
                    try: serialized=point_string(value)
                    except Exception as e: serialized="UNSUPPORTED: "+str(e)
                    LOGGER.write("DEBUG",f"Geometry {key}: type={type(value).__name__}; raw={value!r}; serialized={serialized!r}")
                    bundle=orca.host.preset_bundle()
                    if hasattr(bundle,"full_config_value"):
                        LOGGER.write("DEBUG",f"Geometry effective {key}: {bundle.full_config_value(key)!r}")
                return orca.ExecutionResult.success("Bed geometry logged. No preset settings changed.")
            except Exception as e:
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,str(e))

    # ============================================================
    # NATIVE G-CODE EXPORT PIPELINE
    # ============================================================

    class ReviewPipeline(orca.slicing.SlicingPipelineCapabilityBase):

        # Return the capability name used by OrcaSlicer.
        def get_name(self): return "M1D G-code Processing"

        # Process the native export callback under the export lock.
        def execute(self,ctx):
            if ctx.step!=orca.slicing.Step.psGCodePostProcess:
                return orca.ExecutionResult.success()
            # Native multi-file export may invoke multiple callbacks. Serialize
            # independent jobs; never infer a plate from the selected UI plate.
            with EXPORT_LOCK:
                return self.export_one(ctx)

        # Analyze, validate and commit one exported plate.
        def export_one(self,ctx):

            # Return a fatal export failure without committing the candidate.
            def fail(msg):
                return orca.ExecutionResult.failure(orca.PluginResult.FatalError,msg)
            token=None
            try:
                path=Path(ctx.gcode_path)
                text=read_source(path)
                config=config_from(text.splitlines())
                profile=config.get("printer_settings_id")
                if not profile:
                    raise ReviewError("Cannot establish export printer profile; review aborted")
                if not is_m1d(profile): return orca.ExecutionResult.skipped("Not an M1D profile")
                host=getattr(ctx,"host",None); output_name=str(getattr(ctx,"output_name","") or "")
                host_label=export_host_label(host)
                LOGGER.start()
                LOGGER.write("INFO",f"Post-processing callback: host={host_label}; transport owned by OrcaSlicer")
                if not allow_test_export(host,output_name):
                    raise ReviewError("Export destination context is missing; retry through OrcaSlicer")
                if str(ctx.orca_version) not in TARGETS:
                    raise ReviewError("Supervised test exports require OrcaSlicer "+TARGET)
                with STATE_LOCK:
                    STATE.version=str(ctx.orca_version)
                    choice=STATE.selection; thermal=STATE.thermal
                    signature=revision_signature(STATE)
                    observed=STATE.slice_revision==STATE.revision
                    pipeline_status=STATE.pipeline_status or "unknown"
                    auto=dict(STATE.auto_geometry) if STATE.auto_geometry else None
                    managed=STATE.managed_geometry
                    geometry_busy=STATE.geometry_busy
                    if STATE.geometry_experiment or (auto and not auto.get("managed")) or (geometry_busy and not managed):
                        raise ReviewError("Offline bed geometry experiment is active; restore/discard experimental edits before export")
                    if STATE.revision_busy: raise ReviewError("Experimental revision edit is processing")
                    experiment=STATE.revision_experiment
                    if not STATE.enabled:
                        return fail("M1D compatibility disabled; remove pipeline from process profile to use raw output knowingly.")
                    if STATE.profile!=profile:
                        raise ReviewError("Refresh M1D panel: active and exported printer profiles differ")
                    if STATE.nozzle_busy or STATE.exploratory_process_busy or STATE.pipeline_busy:
                        raise ReviewError("Nozzle or process preset update in progress; wait and reslice")
                    nentry=STATE.nozzle_sessions.get(profile)
                    physical=nentry["physical"] if nentry else None
                    if physical and not STATE.nozzle_controls:
                        raise ReviewError("Earlier nozzle management is paused; restore original preset or enable nozzle controls before export")
                    if physical and profile in STATE.nozzle_errors:
                        raise ReviewError("Nozzle configuration unverified; review the panel and reslice")
                    nozzle_notes=nozzle_export_check(config,choice,physical)
                    token=object(); STATE.export_token=token
                    STATE.last_statistics=None
                    stats_revision=STATE.revision
                LOGGER.write("INFO",f"Export file: {Path(output_name).name!r}; Orca {STATE.version}; mode={choice.mode}; tool={choice.tool}; profile={profile!r}; observed slice={observed} (not plate-specific); panel pipeline status={pipeline_status}")
                # Legacy owner-only offline revision experiment remains strict.
                if experiment: require_slice_revision(text,experiment,profile,signature)
                file_warnings=file_export_advisories(text,config,auto,profile,signature,managed,observed,geometry_busy)
                if choice.mode!="Multi" and (issues:=process_filament_issues(config)):
                    file_warnings.append("Process filament assignments: "+assignment_description(issues)+". Use Filament 1; actual exported toolpath checked independently.")
                for note in nozzle_notes:LOGGER.write("INFO",note)
                for advisory in file_warnings:record_advisory("slicing",profile,advisory,notify=False)
                started=time.monotonic()

                # Verify that the selected printer and controls did not change during export.
                def check_controls():
                    if STATE.export_token is not token or STATE.profile!=profile or revision_signature(STATE)!=signature or not STATE.enabled:
                        raise ReviewError("M1D controls changed during export; retry with the intended mode")

                # Update the processing status for the current export.
                def progress(stage,done=0,total=0):
                    with STATE_LOCK:
                        check_controls()
                        STATE.progress=dict(token=token,started=started,stage=stage,done=done,total=total)
                LOGGER.write("INFO",f"Thermal settings: {dataclasses.asdict(thermal)}")
                progress("Reading G-code")
                plan_started=time.perf_counter()
                report,analysis=prepare_gcode(text,choice,thermal,progress=progress)
                for message in report.get("information",[]):LOGGER.write("INFO",message)
                for advisory in report.get("advisories",[]):record_advisory("slicing",profile,advisory,notify=False)
                report["advisories"]=file_warnings+report.get("advisories",[])
                report["warnings"]=file_warnings+report.get("warnings",[])
                LOGGER.write("INFO",f"Plan completed in {time.perf_counter()-plan_started:.2f}s")
                LOGGER.write("DEBUG",json.dumps(report,ensure_ascii=True,separators=(",",":")))
                render_started=time.perf_counter()
                candidate,validation=render_candidate(text,report,supervised=True,source_analysis=analysis,progress=progress)
                LOGGER.write("INFO",f"Render and validation completed in {time.perf_counter()-render_started:.2f}s")
                progress("Saving verified G-code")
                commit_started=time.perf_counter()
                with STATE_LOCK:
                    check_controls()
                    atomic_candidate_write(path,text,candidate,validation)
                    try:
                        if STATE.revision==stats_revision:
                            STATE.last_statistics=export_statistics(text,choice,output_name)
                    except Exception:
                        # Optional display information must not affect a valid export.
                        STATE.last_statistics=None
                LOGGER.write("INFO",f"File commit completed in {time.perf_counter()-commit_started:.2f}s")
                LOGGER.write("INFO",json.dumps(validation,ensure_ascii=True,separators=(",",":")))
                advisories=report["advisories"]
                if advisories:
                    summary=advisories[0] if len(advisories)==1 else f"{len(advisories)} advisories; see debug log. First: {advisories[0]}"
                    record_advisory("slicing",profile,summary)
                LOGGER.write("INFO",f"Post-processing complete: host={host_label}; SHA256={validation['sha256']}; delivery status not observable by plugin")
                return orca.ExecutionResult.success("M1D G-code processed. OrcaSlicer manages delivery.")
            except MemoryError:
                try: LOGGER.write("ERROR","Not enough memory during G-code processing; export aborted before delivery.")
                except Exception: pass
                return fail("M1D G-code unusable: insufficient available memory. Close other applications or split the print into smaller plates, then retry. Do not send unprocessed G-code.")
            except Exception as e:
                try: LOGGER.write("ERROR",traceback.format_exc())
                except Exception: pass
                return fail("M1D G-code unusable: "+str(e))
            finally:
                with STATE_LOCK:
                    if STATE.export_token is token and token is not None:
                        STATE.export_token=None
                        STATE.progress=None

    # ============================================================
    # PLUGIN REGISTRATION
    # ============================================================

    @orca.plugin
    class M1DPlugin(orca.base):

        # Register the supported plugin capabilities with OrcaSlicer.
        def register_capabilities(self):
            orca.register_capability(ModePanel)
            orca.register_capability(ReviewPipeline)
            if not TESTER_BUILD:
                orca.register_capability(ExperimentalRevision)
                orca.register_capability(BedDiagnostics)
                orca.register_capability(ExperimentalGeometry)
                orca.register_capability(AutomaticGeometry)


# ============================================================
# OFFLINE REVIEW ENTRY POINT
# ============================================================

# Run offline G-code review and write a change plan.
def main(argv=None):
    parser=argparse.ArgumentParser(description="Offline M1D review. Writes a JSON change plan only, never executable G-code.")
    parser.add_argument("source",type=Path)
    parser.add_argument("--mode",choices=list(MODE_FOOTER),default="Multi")
    parser.add_argument("--tool",type=int)
    parser.add_argument("--report",type=Path,required=True)
    parser.add_argument("--candidate",type=Path,help="Optional offline candidate (.txt), never overwrites input")
    args=parser.parse_args(argv)
    choice=Selection.default(args.mode) if args.tool is None else Selection(args.mode,args.tool)
    if args.report.suffix.lower()!=".json": parser.error("Report must use .json extension")
    if args.report.resolve()==args.source.resolve(): parser.error("Cannot overwrite source")
    source=read_source(args.source)
    report,analysis=prepare_gcode(source,choice)
    if args.candidate:
        if args.candidate.suffix.lower()!=".txt" or args.candidate.resolve() in (args.source.resolve(),args.report.resolve()): parser.error("Candidate must be a separate .txt file")
        candidate,validation=render_candidate(source,report,source_analysis=analysis)
        report["output_validation"]=validation
        with args.candidate.open("x",encoding="utf-8",newline="") as f:f.write(candidate)
    with args.report.open("x",encoding="utf-8") as f: json.dump(report,f,indent=2)
    print(f"REVIEW ONLY: {len(report['edits'])} edit locations; candidate rendered={bool(args.candidate)}.")
    return 0

if __name__=="__main__" and orca is None:
    try: sys.exit(main())
    except (ReviewError,OSError,ValueError) as e:
        print("Review failed:",e,file=sys.stderr);sys.exit(2)
