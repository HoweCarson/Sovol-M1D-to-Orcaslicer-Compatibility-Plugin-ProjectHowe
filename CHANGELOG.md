# What's changed

## v0.2.0-beta.5 — development candidate

- Reduced memory overhead when processing larger G-code files.
- Removed the previous fixed 150 MiB source-file limit. Available memory and storage still matter.
- Changed file verification and writing to use smaller chunks while retaining integrity checks.

The latest export changes are intended to reduce large-file failures; real-world OrcaSlicer and printer testing are still needed.

## v0.2.0-beta.4

- Added an optional automatic correction for missing or incorrect M1D slicing pipeline settings.
- Removed the red warning after the pipeline is successfully corrected and added a success notification.
- Kept other pipeline entries intact without automatically saving presets.

## v0.2.0-beta.3

- Merged native Send to Printer processing and enabled OrcaSlicer 2.5.5 alongside 2.5.4.
- Added an option to correct the active slicing pipeline with permission.
- Improved geometry recovery and rechecking.
- Added the GPLv3 license to the plugin.

## v0.2.0-beta.2

- Added optional nozzle configuration controls, including per-tool diameter settings and layer-height warnings.
- Added slicing pipeline checks and expanded geometry restoration options.

## v0.2.0-beta.1

- Combined the four print modes into one beta plugin.
- Added adaptive nozzle heating, mode-specific geometry, multi-plate processing and optional adjusted statistics.
- Removed forced filename changes so users can name files normally.

Earlier v0.1.x builds were used to develop these features. The separately versioned M1D Preset Tool handles printer installation and filament migration. All versions above are beta or development builds.


## M1D Preset Tool

- **v1.2.8 (Windows):** Includes the native installer, plugin version checks and update controls, filament migration/repair, updated branding and built-in setup instructions. This repository bundles the beta.5 plugin candidate in place of the original beta.4.
- **v1.2.8-posix.1 (experimental):** Adds platform-specific configuration discovery, backup paths, macOS/Linux launch scripts and optional native vendor cache installation. It has not been validated in a native OrcaSlicer session.
