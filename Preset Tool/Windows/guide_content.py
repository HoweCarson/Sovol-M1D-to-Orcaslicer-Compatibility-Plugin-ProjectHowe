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

7. In M1D Controls, check the slicing pipeline. If a warning appears, click Correct slicing pipeline and confirm. Or, in Advanced process settings, select M1D G-code Processing under Slicing pipeline plugin. Keep other desired plugins; remove old or duplicate M1D entries.

Optional: In M1D Controls > Settings & diagnostics, check Automatically correct missing M1D slicing pipeline if you want the plugin to make this correction for you. It is off by default on a fresh setup and remembers your choice. When corrected, a success notification appears; the red warning clears. Reslice affected plates. This changes the working process only, not the saved preset. If correction fails, use Recheck process preset or select the pipeline manually.

8. Reslice and test local Export G-code file with the printer disconnected if possible. Verify M1D_PLUGIN_VERSION and M1D_PROCESSING_STATUS: SUCCESS in the exported file. Never export or send with the M1D pipeline missing; a missing pipeline cannot process the file. Review G-code before printing.

9. For network printing, use OrcaSlicer's normal printer connection. Test Send/Upload without starting a print first. Verify the actual uploaded file has the success and version markers before any supervised print. Network transport and naming are managed by OrcaSlicer. Mixed-nozzle controls are optional and experimental.

Important: This installer does not automatically grant plugin permissions. Full access grants broad privileges. Approve it again after installing a different plugin build, including a forced older version; identical installed files keep their existing grants."""

# ============================================================
# IN-APP SETUP AND MIGRATION TOPICS
# ============================================================

GUIDE_TOPICS = {
    "start": ("Getting started", """1. Extract the entire ZIP to a folder. Keep Assets, UI Runtime and the component folders together.

2. Run M1D Preset Tool.cmd as your normal Windows user. Python 3.10 or newer with Tcl/Tk is required. No separate UI package installation is needed.

3. Back up important OrcaSlicer presets and projects. The plugin targets Windows OrcaSlicer 2.5.4 / 2.5.5. Native printer installation requires the exact supported Sovol vendor package (7 × 0.4 mm).

4. Choose Install M1D & Plugin to install the printer, add the plugin or update it. Choose Filament Migrator & Repair to transfer your custom filaments or repair compatibility.

Select a topic on the left for step-by-step instructions. Help & Setup is available from every screen."""),
    "install": ("Install M1D & plugin", """1. Install OrcaSlicer 2.5.4 / 2.5.5 if needed. You can install the M1D and plugin before opening OrcaSlicer for the first time. If OrcaSlicer is open, close it completely.

2. Open Install M1D & Plugin. This installer detects the OrcaSlicer resources/profiles folder. Use Browse if needed.

3. The M1D Compatibility Plugin v0.2.0-beta.5 is included. No separate import is needed. To update it later, click Open Plugin folder, replace OrcaSlicer_M1D_Compatibility.py with a trusted compatible build, then click Refresh. Keep the exact filename.

4. Select the printer and/or plugin. For plugin-only updates, uncheck the printer. Activate plugin on startup is optional for new installations and replacements.

5. Click Check status to preview. Click Install selected and review the confirmation. If no active Sovol preset bundle is found, select Yes only if OrcaSlicer is newly installed or you have never used a Sovol printer in OrcaSlicer. No previous active bundle can be backed up; existing factory files and changed assets are still backed up. Otherwise select No and check the selected installation/account. Close OrcaSlicer and any remaining plugin process before changes.

6. If Windows asks for administrator permission for printer vendor files, approve using the same Windows account. Do not run the whole application elevated.

7. When finished, open OrcaSlicer. Follow Activate printer and Plugin permissions as appropriate.

If the bundled plugin compares older than the installed one (for example, when switching from an experimental beta to a mainline beta), check Force plugin install, review Check status, and confirm Install selected. The confirmation shows both versions. This installer backs up the installed plugin, replaces it with the bundled file and resets permissions. Only force install a trusted, compatible build. The override resets after the attempt; normal version protection remains the default.

This installer supports the exact verified Sovol OPC vendor revision (2.4.0.11), not every possible OrcaSlicer 2.5.4/2.5.5 installation. It refuses unsupported revisions, duplicate plugins and different bytes with the same version. Existing identical plugin grants are preserved; replacing a plugin requires manual approval."""),
    "activate": ("Activate printer", """1. After printer installation, open OrcaSlicer.

2. In the first-run printer selection wizard, select Sovol M1D (0.4 mm nozzle) under Sovol. If you have already completed first-run setup, open Add Printers to enable the M1D instead.

3. Select the M1D in the printer dropdown. Confirm the printer image, bed model/texture, seven tool slots, default M1D PLA filaments and available process presets.

4. If you customize the printer, save a copy of this native M1D preset. Existing descendants of older imported bundles are not automatically reparented. Carry over their required settings manually; do not delete old bundles while projects depend on them.

5. If using the plugin, follow Plugin permissions next. Verify profiles and G-code output before printing.

If the M1D is missing in the first-run wizard or Add Printers, close OrcaSlicer, reopen Install M1D & Plugin, choose the printer component and install again to refresh the generated printer-list cache."""),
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

Log lock: Close OrcaSlicer and any remaining plugin processes. This installer removes an unused M1D session.lock before plugin import/update, including an identical-version reinstall. An active or inaccessible lock stops the plugin operation. Debug logs and preferences are preserved.

Plugin version compares older: Use Force plugin install to intentionally replace a higher-numbered beta or other newer version. Check both versions in the preview and confirm the replacement. Reapprove permissions afterward.

Plugin not visible: In OrcaSlicer open Plugins and click Refresh. Check Activate, the installed version and Permissions. Use M1D Controls from the Plugins window if it does not appear automatically.

Slicing pipeline missing: Open M1D Controls. Use Correct slicing pipeline or choose M1D G-code Processing in Advanced process settings. Reslice before export/send. If the auto-correction fails, click Recheck process preset, or choose manually.

Network send failed: Verify the local export first, then check OrcaSlicer's printer connection and upload queue. Do not bypass the pipeline or assume processing success means delivery success.

Printer missing: See Activate printer. Reinstall the printer component to refresh the printer-list cache. Unsupported vendor versions are refused; do not force a different vendor revision.

Restore: Close OrcaSlicer, choose Restore backup in Install M1D & Plugin, select Yes for plugin or No for printer/vendor, and choose the transaction backup folder. A restored plugin may require permissions again. Keep independent exported presets/projects too.

Backups and diagnostics:
%LOCALAPPDATA%\\Project Howe\\M1D Vendor Backups
%LOCALAPPDATA%\\Project Howe\\M1D Plugin Backups
%LOCALAPPDATA%\\Project Howe\\M1D Preset Tool.log
Migration and repair reports/backups: selected output folder (default Desktop).

Do not bypass errors or print unverified G-code. This installer does not run or grant permissions to plugin code."""),
}
