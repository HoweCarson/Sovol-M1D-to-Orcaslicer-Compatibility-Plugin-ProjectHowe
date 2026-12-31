# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Headless callback smoke test. Does not simulate Tk rendering."""
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch
import json
import m1d_filament_migrator as m

# ============================================================
# FAKE UI
# ============================================================

class FakeUI:
    """Minimal widget adapter to execute real GUI callbacks on a fixture."""

    # Initialize the FakeUI state.
    def __init__(self):
        self.widgets=[];self.afters=[];self.errors=[];self.confirmations=[];self.drive=None
        ui=self
        class Var:

            # Initialize the Var state.
            def __init__(self,value="",**_):self.value=value;self.traces=[]

            # Provide the get helper for the regression fixtures.
            def get(self):return self.value

            # Provide the set helper for the regression fixtures.
            def set(self,v):
                self.value=v
                for cb in self.traces:cb(None,None,None)

            # Provide the trace add helper for the regression fixtures.
            def trace_add(self,mode,cb):self.traces.append(cb)
        class Widget:

            # Initialize the Widget state.
            def __init__(self,parent=None,**kwargs):
                self.parent=parent;self.kw=kwargs;self.rows={};self.bindings={};self.destroyed=False
                self.cols=list(kwargs.get("columns",[]));self.idx=-1;self.focus_iid="0";ui.widgets.append(self)

            # Provide the setitem helper for the regression fixtures.
            def __setitem__(self,key,val):self.kw[key]=val

            # Return the value at the requested index.
            def __getitem__(self,key):return self.kw[key]

            # Provide the configure helper for the regression fixtures.
            def configure(self,*args,**kwargs):self.kw.update(kwargs)

            # Provide the current helper for the regression fixtures.
            def current(self,i=None):
                if i is None:return self.idx
                self.idx=i;self.kw["textvariable"].set(self.kw["values"][i])

            # Provide the set helper for the regression fixtures.
            def set(self,*args):
                if len(args)==1:self.idx=-1;self.kw["textvariable"].set(args[0])
                else:
                    iid,col,val=args
                    self.rows[iid][self.cols.index(col)]=val

            # Provide the get children helper for the regression fixtures.
            def get_children(self):return tuple(self.rows)

            # Provide the delete helper for the regression fixtures.
            def delete(self,*ids):
                for i in ids:self.rows.pop(i,None)

            # Provide the insert helper for the regression fixtures.
            def insert(self,parent,index,*args,**kwargs):
                if self.cols:self.rows[kwargs.get("iid",str(len(self.rows)))]=list(kwargs["values"])

            # Provide the bind helper for the regression fixtures.
            def bind(self,event,cb):self.bindings[event]=cb

            # Provide the identify region helper for the regression fixtures.
            def identify_region(self,x,y):return "cell"

            # Provide the identify column helper for the regression fixtures.
            def identify_column(self,x):return "#1"

            # Provide the identify row helper for the regression fixtures.
            def identify_row(self,y):return str(y)

            # Provide the focus helper for the regression fixtures.
            def focus(self,iid=None):
                if iid is not None:self.focus_iid=iid
                return self.focus_iid

            # Provide the yview helper for the regression fixtures.
            def yview(self):return (0.0,1.0)

            # Provide the after helper for the regression fixtures.
            def after(self,ms,fn):ui.afters.append(fn)

            # Provide the mainloop helper for the regression fixtures.
            def mainloop(self):
                for fn in ui.afters:fn()
                ui.drive()

            # Provide the destroy helper for the regression fixtures.
            def destroy(self):self.destroyed=True

            # Provide the getattr helper for the regression fixtures.
            def __getattr__(self,name):return lambda *a,**k:None
        ttk=types.SimpleNamespace(**{s:Widget for s in ("Style","Frame","Label","Button","Combobox","Notebook","Treeview","Scrollbar","Entry","Checkbutton","Separator")})

        # Provide the ask helper for the regression fixtures.
        def ask(title,msg,**kw):self.confirmations.append(title);return True

        # Provide the error helper for the regression fixtures.
        def error(title,msg,**kw):self.errors.append((title,msg))
        msg=types.SimpleNamespace(askyesno=ask,showerror=error,showwarning=error,showinfo=lambda *a,**k:None)
        self.module=types.ModuleType("tkinter")
        for k,v in dict(Tk=Widget,Toplevel=Widget,Text=Widget,StringVar=Var,BooleanVar=Var,ttk=ttk,
                        messagebox=msg,filedialog=types.SimpleNamespace()).items():setattr(self.module,k,v)

    # Create a styled button using the selected theme.
    def button(self,text):
        matches=[w for w in self.widgets if not w.destroyed and str(w.kw.get("text","")).startswith(text) and "command" in w.kw]
        if not matches:raise AssertionError(f"Missing button: {text}")
        return matches[-1]

    # Invoke the selected card action.
    def click(self,text):
        w=self.button(text)
        assert w.kw.get("state")!="disabled",f"Disabled button: {text}"
        w.kw["command"]()

    # Provide the table helper for the regression fixtures.
    def table(self,cols):
        return [w for w in self.widgets if w.cols==cols][-1]

# ============================================================
# GUI FLOW TEST
# ============================================================

class GuiFlowTest(unittest.TestCase):

    # Verify transfer checkbox and review apply flow.
    def test_transfer_checkbox_and_review_apply_flow(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t)
            sovol=root/"SovolSlicer";src=sovol/"user/default/filament";src.mkdir(parents=True)
            orca=root/"OrcaSlicer";account=orca/"user/default";bundle=account/"_local"/m.BUNDLE_ID
            machine=bundle/"machine";machine.mkdir(parents=True)
            printer="Sovol M1D 0.4 nozzle";canonical=f"_local/{m.BUNDLE_ID}/{printer}"
            (machine/(printer+".json")).write_bytes(m.dump({"name":printer,"printer_model":m.MODEL,"nozzle_diameter":["0.4"]*7}))
            saved=account/"machine/base/Renamed M1D.json";saved.parent.mkdir(parents=True)
            saved.write_bytes(m.dump({"name":saved.stem,"printer_model":m.MODEL,"nozzle_diameter":["0.4"]*7}))
            process=bundle/"process/M1D Standard.json";process.parent.mkdir(parents=True)
            process.write_bytes(m.dump({"name":process.stem,"compatible_printers":[canonical]}))
            (src/"M1D custom PLA.json").write_bytes(m.dump({"name":"M1D custom PLA","from":"User","inherits":"M1D PLA","filament_flow_ratio":["0.91"]}))
            (src/"Other profile.json").write_bytes(m.dump({"name":"Other profile","from":"User","inherits":"Generic PLA @System","compatible_printers":["SV08"]}))
            old=account/"filament/M1D PETG FROM TIM.json";old.parent.mkdir(parents=True)
            old_data={"name":old.stem,"from":"User","inherits":"Unavailable old parent","filament_flow_ratio":["0.87"]}
            old.write_bytes(m.dump(old_data))
            fake=FakeUI()

            # Provide the drive helper for the regression fixtures.
            def drive():
                # Auto-detected destination (two machine presets, same account) and default safe selection.
                table=fake.table(["use","name","status","detail"])
                self.assertEqual(fake.errors,[]);self.assertEqual(table.rows["0"][0],"✓")
                self.assertEqual(table.rows["1"][0],"—")
                # Clear/reselect with button and checkbox.
                fake.click("Clear selection")
                self.assertEqual(fake.button("Transfer selected").kw["state"],"disabled")
                table.bindings["<Button-1>"](types.SimpleNamespace(x=0,y=0))
                fake.click("Transfer 1 selected")
                installed=account/"filament/base/M1D custom PLA.json"
                self.assertTrue(installed.is_file())
                self.assertEqual(json.loads(installed.read_text())["filament_flow_ratio"],["0.91"])
                # Preview never mutates the installed process or unmatched user filament.
                fake.click("Preview repair")
                self.assertEqual(json.loads(old.read_text()),old_data)
                self.assertEqual(json.loads(process.read_text())["compatible_printers"],[canonical])
                chooser=fake.table(["use","name","category","action"])
                name_i=next(i for i,row in chooser.rows.items() if row[1]==old.stem)
                self.assertEqual(chooser.rows[name_i][0],"□")
                self.assertEqual(chooser.rows[name_i][3],"Needs review")
                self.assertEqual(next(row[0] for row in chooser.rows.values() if row[1]==process.stem),"Auto")
                self.assertFalse(any(w.kw.get("text","")=="Choose additional filaments…" for w in fake.widgets))
                chooser.bindings["<Button-1>"](types.SimpleNamespace(x=0,y=int(name_i)))
                self.assertEqual(chooser.rows[name_i][0],"✓")
                self.assertEqual(chooser.rows[name_i][3],"Will update")
                fake.button("Apply 2 changes")
                # Keyboard toggles the same inline checkbox off and on.
                chooser.bindings["<space>"](None)
                self.assertEqual(chooser.rows[name_i][0],"□")
                fake.button("Apply 1 change")
                chooser.bindings["<space>"](None)
                self.assertEqual(chooser.rows[name_i][0],"✓")
                self.assertEqual(json.loads(old.read_text()),old_data)
                fake.click("Apply 2 changes")
                self.assertEqual(json.loads(old.read_text()),{**old_data,**m.family_fields()})
                self.assertEqual(json.loads(process.read_text())["compatible_printers"],[])
                self.assertEqual(fake.errors,[])
                self.assertIn("Apply repair",fake.confirmations)
            fake.drive=drive
            with patch.dict(sys.modules,{"tkinter":fake.module}),patch.object(m,"source_auto",return_value=str(sovol)),patch.object(m,"orca_auto",return_value=str(orca)),patch.object(m,"windows_orca_running",return_value=False),patch.object(Path,"home",return_value=root):
                self.assertEqual(m.gui(),0)

if __name__=="__main__":unittest.main(verbosity=2)
