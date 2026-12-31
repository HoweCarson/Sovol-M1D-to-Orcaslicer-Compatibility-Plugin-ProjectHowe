# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Presentation-only CustomTkinter components; no preset or plugin operations."""
from pathlib import Path
import sys
import tkinter as tk

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE / "UI Runtime"))
import customtkinter as ctk


MENU_SIZES = (40, 48, 60, 72, 84, 96, 120, 144, 192)


# ============================================================
# DPI-AWARE MENU ICONS
# ============================================================

# Choose an appropriate raster icon size for the current display scale.
def menu_asset_size(scale):
    """Pick a matching raster size, without requiring Pillow at runtime."""
    target = 48 * scale
    return min(MENU_SIZES, key=lambda size: (abs(size-target), size))


class MenuIcon(ctk.CTkImage):
    """Native Tk image with pre-rendered DPI sizes, compatible with CTk scaling."""

    # Initialize the menu icon and its cached image sizes.
    def __init__(self, root, name):
        if name not in ("install", "repair"):
            raise ValueError("Unknown menu icon")
        self.root, self.name = root, name
        self._size = (48, 48)
        self._light_image = self._dark_image = None
        self._configure_callback_list = []
        self._photos = {}

    # Load or reuse the icon image for the current widget scale.
    def create_scaled_photo_image(self, widget_scaling, appearance_mode):
        size = menu_asset_size(widget_scaling)
        if size not in self._photos:
            self._photos[size] = tk.PhotoImage(master=self.root,
                file=str(BASE / "Assets" / "Menu" / f"{self.name}-{size}.png"))
        return self._photos[size]


# ============================================================
# THEMED INTERFACE WIDGETS
# ============================================================

class ModernUI:

    # Initialize the theme-aware widget factory.
    def __init__(self, root, palettes, mode):
        self.root, self.palettes = root, palettes
        self.logos = []
        self.mode = mode
        self.theme(mode)
        try:
            self.icon = tk.PhotoImage(master=root, file=str(BASE / "Assets" / "m1d-import.png"))
            root.iconphoto(True, self.icon)
            if sys.platform == "win32":
                root.iconbitmap(str(BASE / "Assets" / "m1d-import.ico"))
        except tk.TclError:
            # Icon failure must not stop the installer.
            pass

    # Return the light and dark values for a palette color.
    def colors(self, key):
        return tuple(self.palettes[m][key] for m in ("light", "dark"))

    # Apply the requested light or dark appearance.
    def theme(self, mode):
        self.mode = mode
        ctk.set_appearance_mode(mode)
        for logo in self.logos:
            if logo.winfo_exists():
                logo.configure(bg=self.palettes[mode]["bg"])

    # Create a styled button using the selected theme.
    def button(self, parent, text="", command=None, style="", state="normal", **kwargs):
        primary = style == "Primary.TButton"
        base = self.colors("accent" if primary else "line")
        button = ctk.CTkButton(
            parent, text=text, command=command, state=state,
            fg_color=base, bg_color=self.colors("bg"),
            hover_color=self.colors("selected") if not primary else ("#007F73", "#087E71"),
            text_color=self.colors("on_accent" if primary else "fg"),
            text_color_disabled=self.colors("muted"),
            border_color=base, border_width=1, corner_radius=7,
            width=max(72, min(240, len(text)*7+24)), height=34,
            font=("Segoe UI", 13, "bold" if primary else "normal"), **kwargs,
        )
        # CTk buttons use a canvas; expose keyboard activation and a focus ring.
        tk.Frame.configure(button, takefocus=1)
        tk.Misc.bind(button, "<Return>", lambda e: button.invoke())
        tk.Misc.bind(button, "<space>", lambda e: button.invoke())
        tk.Misc.bind(button, "<FocusIn>", lambda e: button.configure(border_color=self.colors("accent"), border_width=2))
        tk.Misc.bind(button, "<FocusOut>", lambda e: button.configure(border_color=base, border_width=1))
        return button

    # Create a themed checkbox bound to its setting.
    def checkbox(self, parent, text, variable, command=None):
        return ctk.CTkCheckBox(parent, text=text, variable=variable, command=command,
            fg_color=self.colors("accent"), hover_color=self.colors("accent"),
            border_color=self.colors("muted"), bg_color=self.colors("bg"),
            text_color=self.colors("fg"), text_color_disabled=self.colors("muted"),
            checkmark_color=self.colors("on_accent"), corner_radius=5,
            checkbox_width=20, checkbox_height=20, border_width=1,
            font=("Segoe UI", 13))

    # Create a themed text entry field.
    def entry(self, parent, **kwargs):
        return ctk.CTkEntry(parent, fg_color=self.colors("bg"),
            bg_color=self.colors("bg"), border_color=self.colors("muted"),
            text_color=self.colors("fg"), corner_radius=7, border_width=1,
            height=34, font=("Segoe UI", 13), **kwargs)

    # Create a themed determinate progress bar.
    def progress(self, parent):
        bar = ctk.CTkProgressBar(parent, mode="determinate", height=9,
            corner_radius=5, bg_color=self.colors("bg"), fg_color=self.colors("line"),
            progress_color=self.colors("accent"))
        bar.set(0)
        return bar

    # Load and retain the appropriate branding image.
    def logo(self, parent, small=False):
        # Native Tk PNG support avoids adding a platform-specific Pillow dependency.
        filename = "m1d-import-small.png" if small else "m1d-import.png"
        image = tk.PhotoImage(master=self.root, file=str(BASE / "Assets" / filename))
        label = tk.Label(parent, image=image, bg=self.palettes[self.mode]["bg"],
                         borderwidth=0, highlightthickness=0)
        label.image = image
        self.logos.append(label)
        return label

    # Create a selectable menu card with hover and focus styling.
    def card(self, parent, title, description, symbol, command, primary=False):
        bg = self.colors("selected" if primary else "bg")
        edge = self.colors("accent" if primary else "line")
        frame = ctk.CTkFrame(parent, fg_color=bg, bg_color=self.colors("bg"),
                            border_color=edge, border_width=1, corner_radius=12, height=100)
        frame.columnconfigure(1, weight=1)
        icon = ctk.CTkLabel(frame, text="", image=MenuIcon(self.root, symbol),
                            width=53, height=53, corner_radius=9,
                            fg_color=self.colors("line" if primary else "selected"),
                            bg_color=bg)
        icon.grid(row=0, column=0, rowspan=2, padx=(20, 16), pady=15)
        headline = ctk.CTkLabel(frame, text=title, anchor="w", bg_color=bg,
                               text_color=self.colors("fg"), font=("Segoe UI", 19, "bold"))
        headline.grid(row=0,column=1,sticky="sw",pady=(17,0))
        detail = ctk.CTkLabel(frame,text=description,anchor="w",justify="left",
                             bg_color=bg,text_color=self.colors("muted"),
                             font=("Segoe UI",13),wraplength=490)
        detail.grid(row=1,column=1,sticky="nw",pady=(0,17))
        arrow = ctk.CTkLabel(frame,text="›",bg_color=bg,text_color=self.colors("fg"),
                             font=("Segoe UI",29))
        arrow.grid(row=0,column=2,rowspan=2,padx=(12,18))
        children = (icon, headline, detail, arrow)
        hovered = self.colors("line" if primary else "selected")

        # Refresh the menu card appearance.
        def paint(over=False, focus=False):
            color = hovered if over else bg
            frame.configure(fg_color=color, border_color=self.colors("accent") if over or focus else edge,
                            border_width=2 if focus else 1)
            for label in children:label.configure(bg_color=color)

        # Invoke the selected card action.
        def click(_=None):command()

        # Apply the card's hover appearance.
        def enter(_=None):paint(True,frame.focus_get()==frame)

        # Restore the card appearance after the pointer leaves.
        def leave(_=None):
            # No hover reset when moving between labels inside the same card.
            try:
                w=frame.winfo_containing(frame.winfo_pointerx(),frame.winfo_pointery())
                if w is not None and (w==frame or str(w).startswith(str(frame)+".")):return
            except tk.TclError:pass
            paint(False,frame.focus_get()==frame)
        for w in (frame,*children):
            tk.Frame.configure(w,cursor="hand2")
            w.bind("<Enter>",enter,add="+");w.bind("<Leave>",leave,add="+")
            w.bind("<ButtonRelease-1>",click,add="+")
        tk.Frame.configure(frame,takefocus=1)
        tk.Misc.bind(frame,"<FocusIn>",lambda e:paint(False,True))
        tk.Misc.bind(frame,"<FocusOut>",lambda e:paint(False,False))
        tk.Misc.bind(frame,"<Return>",click);tk.Misc.bind(frame,"<space>",click)
        frame.invoke=command
        return frame


    # ============================================================
    # BUILT-IN HELP WINDOW
    # ============================================================

    # Open a themed help window with topic navigation.
    def guide(self, topics, selected):
        """Modal, scrollable, themed help window with direct topic navigation."""
        from tkinter import ttk
        dialog = tk.Toplevel(self.root)
        dialog.title("M1D Preset Tool — Help & Setup")
        dialog.transient(self.root)
        dialog.geometry("780x560")
        dialog.minsize(600, 400)
        palette = self.palettes[self.mode]
        dialog.configure(background=palette["bg"])
        dialog.columnconfigure(1, weight=1)
        dialog.rowconfigure(1, weight=1)
        ttk.Label(dialog, text="Help & Setup", style="Heading.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w", padx=18, pady=(16, 10))
        nav = ttk.Frame(dialog, padding=(14, 0, 10, 10))
        nav.grid(row=1, column=0, sticky="ns")
        nav.columnconfigure(0, weight=1)
        panel = ttk.Frame(dialog, padding=(8, 0, 14, 10))
        panel.grid(row=1, column=1, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        heading = ttk.Label(panel, style="Section.TLabel")
        heading.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        text = tk.Text(panel, wrap="word", background=palette["bg"],
                       foreground=palette["fg"], font=("Segoe UI", 11),
                       padx=7, pady=5, borderwidth=0, highlightthickness=1,
                       highlightbackground=palette["line"],
                       selectbackground=palette["selected"], selectforeground=palette["fg"],
                       spacing1=2, spacing3=3)
        text.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(panel, orient="vertical", command=text.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        text.configure(yscrollcommand=scroll.set)
        buttons = {}

        # Display the selected help topic.
        def choose(key):
            title, steps = topics[key]
            heading.configure(text=title)
            text.configure(state="normal")
            text.delete("1.0", "end")
            text.insert("1.0", steps)
            text.configure(state="disabled")
            text.yview_moveto(0)
            for name, button in buttons.items():
                button.configure(fg_color=self.colors("selected" if name == key else "line"),
                                 border_color=self.colors("accent" if name == key else "line"))
        for row, (key, (label, _)) in enumerate(topics.items()):
            button = self.button(nav, text=label, command=lambda k=key:choose(k))
            button.configure(width=172)
            button.grid(row=row, column=0, sticky="ew", pady=(0, 6))
            buttons[key] = button
        footer = ttk.Frame(dialog, padding=(15, 0, 15, 14))
        footer.grid(row=2, column=0, columnspan=2, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.button(footer, text="Done", style="Primary.TButton",
                    command=dialog.destroy).grid(row=0, column=1, sticky="e")
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        dialog.bind("<Escape>", lambda e:dialog.destroy())
        choose(selected if selected in topics else next(iter(topics)))
        dialog.wait_visibility()
        dialog.grab_set()
        dialog.focus_set()
        dialog.wait_window()
