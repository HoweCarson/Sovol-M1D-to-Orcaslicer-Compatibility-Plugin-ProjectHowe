# M1D Controls — User guide

[Back to README](../README.md)

## Preset Tool

The companion M1D Preset Tool is intended to make the switch to OrcaSlicer easier. It installs the printer and plugin and includes tools to transfer or repair filament presets. The repository includes two complete installer folders with their respective source files, runtime, printer assets and bundled plugin. The Windows and experimental macOS/Linux versions are kept separate.

### Installing the printer and plugin on Windows

1. Install [Python 3.10 or newer](https://www.python.org/downloads/windows/) with Tcl/Tk. To check it, run `py -3 -c "import tkinter"` in Command Prompt.
2. Extract the entire compatible Preset Tool ZIP and keep its folders together. Close OrcaSlicer.
3. Open **M1D Preset Tool.cmd** and choose **Install M1D & Plugin**.
4. Check the OrcaSlicer installation, select the desired components, click **Check status**, then **Install selected**. Review any prompts. Only elevate when requested for protected vendor files; don't run the entire tool as administrator.
5. Open OrcaSlicer. Under Add Printers, enable **Sovol M1D 0.4 nozzle** and confirm all seven filament slots are present.
6. Follow the [plugin activation steps](../README.md#installation), including Full access and the M1D G-code Processing slicing pipeline.

If the tool does not recognize your vendor preset revision, please don't force the installation. Report the revision and error instead.

### macOS and Linux (experimental)

1. Use the complete [macOS-Linux folder](../Preset%20Tool/macOS-Linux/) and install Python 3.10+ with Tcl/Tk. Check with `python3 -m tkinter`.
2. Open OrcaSlicer 2.5.4 or 2.5.5, complete its setup wizard, then quit. Do not run the Preset Tool as root.
3. From the extracted folder, run `python3 preset_tool.py`, or use the included `.command` on macOS or `.sh` on Linux. The macOS launcher is unsigned.
4. Confirm the detected configuration directory. If needed, use `python3 preset_tool.py --config "/full/path/to/OrcaSlicer"` with the correct path.
5. Plugin-only is selected by default. Check status, then Install selected. Follow the same manual plugin permissions and pipeline steps in the README.
6. Native preset installation is optional and experimental. Enable a stock Sovol printer first, quit OrcaSlicer, and review the preview. The tool accepts only the exact supported active vendor cache revision, not an unknown vendor package. If the printer disappears after restart, restore the backup and report it.

Native GUI, Orca plugin callbacks, preset persistence and network/printing behavior still need testing on these operating systems. Use a local reviewed export before trying network sending.

### Transferring your filament presets

Back up both slicers' presets first. Close OrcaSlicer before applying direct changes.

1. In the Preset Tool, open **Filament Migrator & Repair → Transfer filaments**.
2. Select your destination OrcaSlicer account and native M1D printer. Choose the SovolSlicer configuration or supported exported presets as the source.
3. Click **Scan** and select the filaments you want to transfer. Review any missing parent, naming conflict or Needs review messages.
4. Leave **Install directly in OrcaSlicer** checked for editable user presets, or uncheck it if you only want an import ZIP.
5. Click **Transfer selected** and review the result. If installed directly, there is no need to import the ZIP again.

If you already imported a filament but it doesn't appear under the M1D, use **Repair presets → Preview repair**. Review the proposed changes before applying them. Keep the reports and backups. Save custom machine variants from the native M1D preset rather than assuming older imported machine profiles will be reparented.

Once you reopen OrcaSlicer, check that the material appears in the filament list, including on your saved M1D printer preset. Verify temperature, flow, pressure advance, volumetric speed and other calibration settings before printing. Migration does not recalibrate the filament or transfer every process setting.

## Using the plugin

| Mode | What to select | Usable area (stock preset) |
|---|---|---|
| Multi | T0–T6 as assigned in the slicer; keep seven slots | Preset's native restrictions |
| Single | Exactly one physical tool, T0–T6 | 360 × 300 mm |
| Copy | T0 and one right tool | 178 × 300 mm |
| Mirror | T0 and one right tool | 138 × 300 mm |

Multi is the default mode. Single, Copy and Mirror slice with Filament 1's settings. Make sure **every object and printing feature uses Filament 1 and has no filament painting**. If the plugin offers to correct process assignments, you still need to inspect object assignments yourself.

After changing mode, tools, geometry or relevant settings, reslice the affected plates. Check the actual OrcaSlicer bed and nozzle ranges; automatic geometry management depends on the host's preset readback. Before saving a machine preset, restore the original geometry and avoid saving temporary mode-specific values.

### Heating settings

Under **Settings & diagnostics**, you can change:

| Setting | Default |
|---|---:|
| Preheat lead time | 20 seconds |
| Keep-hot threshold | 60 seconds |
| Parked nozzle standby temperature | 130°C |

The plugin uses estimated movement and tool reuse times, not live temperature feedback. It preserves first-layer and normal-layer temperature settings and schedules the heaters and fans for the M1D. Adjust these settings to your nozzle, material and printer, and reslice after applying changes. Do not assume a shorter lead time automatically makes prints faster.

### Different nozzle diameters (experimental)

Nozzle configuration controls are disabled by default. If you have different size nozzles installed, enable the optional controls under Settings & diagnostics and enter the actual physical size for each tool. The plugin suggests layer-height ranges and warns about mismatches, but does not automatically tune materials or rewrite native layer heights.

Copy and Mirror require matching nozzle diameters. Single remaps the logical slicing nozzle to the physical tool chosen. Review the native configuration after applying changes; use a disposable preset initially. Return to Multi and use **Restore original preset & stop management** when you're done, before saving your machine preset. Restore your own backup if an older session lacks original values.

### Exporting and sending prints

Use the M1D G-code Processing pipeline, then Export G-code file with any filename you prefer. Check for the version and SUCCESS comments described in the README. If they are absent, stop and correct the process setting.

Native Send to Printer uses OrcaSlicer's own connection; the plugin does not handle upload status or delivery. Start by reviewing a local export, then test network sending under supervision. Native preview may show the original rather than the processed G-code.

Optional adjusted statistics estimate filament use and cost for paired modes; they are not measured print times.

### Updating and restoring

Close OrcaSlicer before changing its files. Open the Preset Tool and check the plugin's reported version. To update a standalone bundled copy, replace `Plugin/OrcaSlicer_M1D_Compatibility.py` with the trusted compatible version using the same filename, then refresh and install. Force plugin install is intended for a deliberate version replacement, not bypassing unknown vendor revisions. Review permissions again after a different plugin file is installed.

Use Restore backup for the corresponding installer transaction. Migration and repair reports are stored in the selected output directory; keep original source profiles and confirm calibration after restoring.

## Troubleshooting

| What you're seeing | What to check |
|---|---|
| M1D missing from Add Printers | Close OrcaSlicer, check the correct installation and supported vendor revision in the Preset Tool, reinstall the printer component, and enable it in Add Printers. |
| M1D Controls doesn't appear | Check M1D printer selection, activation and Full access, then run M1D Controls manually from Plugins. |
| Slicing pipeline warning or no SUCCESS comment | Check Advanced process settings → Slicing pipeline plugin. Select M1D G-code Processing once, retaining any unrelated plugins. Recheck and reslice. Don't print the raw export. |
| Filament warning in Single/Copy/Mirror | Confirm every feature and object uses Filament 1. Clear filament painting. |
| Incorrect printable area | Check the selected mode and actual native nozzle ranges. Restore original geometry or a known good preset. Only use Restore Default M1D Geometry if the printer uses the stock geometry and you have reviewed the reset. |
| A custom filament is missing | Check the correct destination account, updated native printer parent and Repair presets preview. |
| G-code validation error | Don't bypass it. Save the source G-code, error and log if you can share them. |
| Export appears stalled | Check processing progress and allow it to finish. Large files can take time and use significant memory. Report file size and processing duration if it does not complete. |
| Network sending fails | Confirm the pipeline and OrcaSlicer connection. Review a local export before trying again. |
| Debug session lock error | Close every OrcaSlicer instance. The installer can remove an unused lock during plugin updates. Don't remove an actively held lock. |

### Logs and backups (Windows)

| Item | Location |
|---|---|
| Latest plugin log | `%LOCALAPPDATA%\OrcaSlicer-M1D\logs\debug_0.log` |
| Previous logs | Same folder, `debug_1.log` through `debug_3.log` |
| Preset Tool log | `%LOCALAPPDATA%\Project Howe\M1D Preset Tool.log` |
| Installer backups | `%LOCALAPPDATA%\Project Howe\M1D Vendor Backups` and `M1D Plugin Backups` |
| Filament migration/repair reports | Your selected output folder |

You can paste these paths into Windows Explorer. On macOS, the Preset Tool backup and log folder is under `~/Library/Application Support/Project Howe`; on Linux it is under `~/.local/share/Project Howe`. The POSIX plugin debug logs are under `~/OrcaSlicer-M1D/logs` unless LOCALAPPDATA is set. If something still isn't working, please [open an issue](../../../issues) with the information requested in the README. Stop a print if you see unexpected movement, heating or carriage clearance problems.
