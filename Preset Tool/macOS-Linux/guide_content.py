# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""In-program setup guide: plain, task-focused directions; no preset writes."""
# ============================================================
# PLUGIN PERMISSION INSTRUCTIONS
# ============================================================

PERMISSIONS = """1. Open OrcaSlicer. Go to File > Plugins (or the main menu > Plugins).

2. Select OrcaSlicer-M1D Compatibility Plugin. If it is missing, click Refresh.

3. Ensure Activate is checked. Enable the plugin capabilities required by the plugin version.

4. In the lower details pane, select the Permissions tab.

5. Enable the Full access switch and confirm OrcaSlicer's warning ONLY if you trust this plugin.

6. Select your Sovol M1D printer. If it is not listed, see Activate printer. If M1D Controls does not appear, run M1D Controls from the Plugins window.

7. In Advanced process settings, set Slicing pipeline plugin to M1D G-code Processing. Remove any old M1D G-code Review or duplicate entries. If offered, the panel can correct the pipeline with your confirmation; check the result and reslice.

8. Test local Export G-code file with the printer disconnected if possible. Verify M1D_PLUGIN_VERSION and M1D_PROCESSING_STATUS: SUCCESS in the exported file. Never print an unprocessed M1D file; review G-code before sending it to the printer. Mixed-nozzle controls are optional and experimental.

Important: This installer does not automatically grant plugin permissions. Full access grants broad privileges. Approve it again after installing a different plugin build, including a forced older version; identical installed files keep their existing grants."""

# ============================================================
# IN-APP SETUP AND MIGRATION TOPICS
# ============================================================

GUIDE_TOPICS = {
    "start": ("Getting started", """This is an experimental macOS/Linux build. Extract the entire ZIP. Keep Assets, UI Runtime and all component folders together.

Run python3 preset_tool.py from the extracted folder, or use the included platform launcher. Python 3.10+ with Tcl/Tk is required. Open OrcaSlicer 2.5.4 or 2.5.5 and complete initial setup, then close it completely before using this tool.

Back up your OrcaSlicer presets and projects. Plugin-only installation is selected by default. Native printer installation requires an existing, exact supported Sovol user cache. Never use sudo or modify installed application files.

Select a topic on the left for step-by-step instructions."""),
    "install": ("Install M1D & plugin", """1. Close OrcaSlicer completely.
2. Choose Install M1D & Plugin. Confirm the detected active configuration directory.
3. Leave printer installation unchecked for plugin-only installation. To test the native printer installer, first enable a stock Sovol printer inside OrcaSlicer and close it. The active system/Sovol.opc must match the exact supported revision 2.4.0.11.
4. Click Check status, then Install selected and review the confirmation. This tool never modifies the app bundle, AppImage or system packages. It backs up changed user files.
5. Reopen OrcaSlicer and follow Plugin permissions. If automatic plugin registration is not recognized, use the Plugins window to install the included .py manually.

If a newer plugin exists, Force plugin install allows an explicitly confirmed older version. Existing identical plugin permissions remain intact; a replacement needs manual approval. Unsupported OPCs are refused. Orca may rebuild its active vendor cache; if the M1D disappears, restore the backup and report it. Native acceptance is not yet verified."""),
    "activate": ("Activate printer", """After the native printer experiment, reopen OrcaSlicer and check Add Printers for Sovol M1D (0.4 mm). If absent, do not modify the application resources. Restore the backup and report the cache behavior.

If you already have a working imported M1D profile, you can use plugin-only installation. Verify seven tools and geometry before slicing."""),
    "permissions": ("Plugin permissions", PERMISSIONS),
    "transfer": ("Transfer filaments", """1. Choose Filament Migrator & Repair, then Transfer filaments. Select your destination Orca account and native M1D printer.

2. Select your SovolSlicer configuration folder or a supported exported preset file. Click Scan.

3. Review the identified presets. Select the M1D filaments you want to transfer. Use Select M1D or Clear selection as needed.

4. Leave Install directly in OrcaSlicer checked if you want editable user filaments. Close OrcaSlicer before transferring. Uncheck it to create a compatible import ZIP without installing.

5. Click Transfer selected. Review the confirmation and the transfer report. Conflicting names are skipped unless you choose renamed copies in Settings. This installer always produces a report and a compatible import ZIP.

6. Reopen OrcaSlicer and select the native M1D or its saved copy. Confirm your custom filaments are visible and their calibration is correct. If directly installed, do not import the ZIP again.

For missing parent presets, check Settings and the report. Supply the correct parent source or restore it rather than guessing calibration."""),
    "repair": ("Repair presets", """1. Choose Filament Migrator & Repair, then Repair presets.

2. Select the destination account and M1D printer. Click Preview repair. Preview makes no changes.

3. Inspect the exact process and filament changes. Include Needs review filaments only when you know they belong to the M1D. Missing parent profiles may need to be restored first.

4. Close OrcaSlicer. Click Apply repair and confirm. The compatibility repair preserves calibration and parent links; some root @-named filaments require a new copy.

5. Reopen OrcaSlicer. Confirm filaments and processes are available for the native M1D and for a saved copy. Verify calibration before printing.

Use View details or Open output folder to inspect the report and backups. Backups are created before changes."""),
    "troubleshoot": ("Troubleshooting", """Plugin missing: The test package includes the plugin. If removed, restore OrcaSlicer_M1D_Compatibility.py to the Plugin folder and click Refresh.

Log lock: Close OrcaSlicer and any remaining plugin processes. This installer checks the POSIX session lock and leaves its file intact. A stale file alone is harmless. An active or inaccessible lock stops the plugin operation. Debug logs and preferences are preserved.

Plugin version compares older: Use Force plugin install to intentionally replace a higher-numbered beta or other newer version. Check both versions in the preview and confirm the replacement. Reapprove permissions afterward.

Plugin not visible: In OrcaSlicer open Plugins and click Refresh. Check Activate, the installed version and Permissions. Use M1D Controls from the Plugins window if it does not appear automatically.

Printer missing: See Activate printer. Report any overwritten native vendor cache; do not force a different revision.

Restore: Close OrcaSlicer, choose Restore backup in Install M1D & Plugin, select Yes for plugin or No for printer/vendor, and choose the transaction backup folder. A restored plugin may require permissions again. Keep independent exported presets/projects too.

Backups and diagnostics:
macOS: ~/Library/Application Support/Project Howe/
Linux: ~/.local/share/Project Howe/
Plugin logs: ~/OrcaSlicer-M1D/logs/ (unless LOCALAPPDATA is set).
Migration and repair reports/backups: selected output folder (default Desktop).

Do not bypass errors or print unverified G-code. This installer does not run or grant permissions to plugin code."""),
}
