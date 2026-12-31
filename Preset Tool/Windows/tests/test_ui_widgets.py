# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Optional real-widget smoke test with a display; never opens real Orca files."""
import tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import preset_tool as app

# ============================================================
# WIDGET SMOKE
# ============================================================

class WidgetSmoke(unittest.TestCase):

    # Verify navigation theme and rounding.
    def test_navigation_theme_and_rounding(self):
        import tkinter as tk
        from modern_ui import ctk
        try:root=ctk.CTk()
        except tk.TclError as e:self.skipTest(f'No usable Tk display: {e}')
        self.addCleanup(root.destroy)
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);cfg=base/'OrcaSlicer';cfg.mkdir()
            with patch.object(app,'account_paths',return_value=(cfg,base/'v',base/'p')),patch.object(app.App,'refresh_install',lambda ui:ui.update_controls()),patch.object(app.migrator,'source_auto',return_value=''),patch.object(app.migrator,'orca_auto',return_value=str(cfg)):
                ui=app.App(root)
                root.update()
                self.assertEqual(ui.install_card.cget('corner_radius'),12)
                self.assertTrue(ui.install_card.winfo_ismapped())
                for card,expected in ((ui.install_card,'install'),(ui.filament_card,'repair')):
                    labels=[w for w in card.winfo_children() if isinstance(w,ctk.CTkLabel)]
                    self.assertEqual([w.cget('image').name for w in labels if w.cget('image') is not None],[expected])
                # Close a disposable real help window after verifying its permission steps.
                seen=[]

                # Provide the inspect help helper for the regression fixtures.
                def inspect_help():
                    dialogs=[w for w in root.winfo_children() if isinstance(w,tk.Toplevel)]
                    for dialog in dialogs:
                        if 'Help & Setup' not in dialog.title():continue

                        # Provide the descend helper for the regression fixtures.
                        def descend(widget):
                            for child in widget.winfo_children():
                                yield child
                                yield from descend(child)
                        try:
                            seen.extend(w.get('1.0','end') for w in descend(dialog) if isinstance(w,tk.Text))
                        finally:dialog.destroy()
                root.after(150,inspect_help);ui.show_guide('permissions')
                self.assertTrue(any('ONLY if you trust this plugin' in content for content in seen))
                ui.install_card.invoke();root.update()
                self.assertEqual(ui.page,'install');self.assertEqual(ui.install_btn.cget('corner_radius'),7)
                self.assertEqual(ui.plugin_check.cget('state'),'normal')
                self.assertEqual(ui.force_check.cget('state'),'normal');self.assertFalse(ui.force.get())
                ui.toggle_theme();root.update()
                self.assertEqual(ui.page,'install')
                ui.home_btn.invoke();ui.filament_card.invoke();root.update()
                self.assertEqual(ui.page,'filaments');self.assertTrue(ui.mig[0].winfo_ismapped())
                ui.home_btn.invoke();root.update();self.assertEqual(ui.page,'home')

if __name__=='__main__':unittest.main(verbosity=2)
