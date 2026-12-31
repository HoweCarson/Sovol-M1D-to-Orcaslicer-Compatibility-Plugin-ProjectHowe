# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Project Howe

"""Dock state machine tests with a mocked Orca API, not native Windows runtime tests."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
from test_adapter import Result

# ============================================================
# DOCK
# ============================================================

class Dock:

    # Initialize the Dock state.
    def __init__(self, **kwargs):
        self.kwargs=kwargs; self.open=True; self.visible=False; self.messages=[]; self.show_calls=0

    # Provide the is open helper for the regression fixtures.
    def is_open(self): return self.open

    # Provide the post helper for the regression fixtures.
    def post(self, state): self.messages.append(state)

    # Provide the hide helper for the regression fixtures.
    def hide(self): self.visible=False

    # Navigate to the selected Preset Tool page.
    def show(self): self.visible=True; self.show_calls+=1

    # Provide the close helper for the regression fixtures.
    def close(self):
        self.open=False; self.visible=False; self.kwargs["on_close"]()

# ============================================================
# PANEL TESTS
# ============================================================

class PanelTests(unittest.TestCase):

    # Prepare isolated fixtures for each regression test.
    def setUp(self):
        self.profile="Sovol M1D"
        self.docks=[]
        self.notices=[]
        self.ready=True
        self.dock_ready=True
        self.filaments_ready=True

        # Provide the filaments helper for the regression fixtures.
        def filaments():
            if not self.filaments_ready: raise RuntimeError("filaments not ready")
            return ["PLA"]*7

        # Provide the preset bundle helper for the regression fixtures.
        def preset_bundle():
            if not self.ready: raise RuntimeError("not ready")
            return types.SimpleNamespace(current_printer_preset=lambda:types.SimpleNamespace(name=self.profile),
                                         current_filament_preset_names=filaments)

        # Provide the create helper for the regression fixtures.
        def create(**kwargs):
            if not self.dock_ready: raise RuntimeError("dock not ready")
            dock=Dock(**kwargs); self.docks.append(dock); return dock
        self.mock=types.SimpleNamespace(base=object,plugin=lambda cls:cls,register_capability=lambda x:None,
            script=types.SimpleNamespace(ScriptPluginCapabilityBase=object),
            slicing=types.SimpleNamespace(SlicingPipelineCapabilityBase=object),
            host=types.SimpleNamespace(preset_bundle=preset_bundle,ui=types.SimpleNamespace(create_dock_panel=create,
                NotificationLevel=types.SimpleNamespace(ImportantNotificationLevel="important"),
                push_notification=lambda level,message,**kwargs:self.notices.append((level,message,kwargs)))),
            ExecutionResult=Result,PluginResult=types.SimpleNamespace(RecoverableError="recoverable"))
        name="test_m1d_panel_mock"
        spec=importlib.util.spec_from_file_location(name,Path(__file__).resolve().parents[1]/"OrcaSlicer_M1D_Compatibility.py")
        self.mod=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{"orca":self.mock,name:self.mod}):
            spec.loader.exec_module(self.mod)
        self.temp=tempfile.TemporaryDirectory()
        self.mod.LOGGER=self.mod.SessionLog(Path(self.temp.name))
        self.mod.PREF_PATH=Path(self.temp.name)/"settings.json"
        self.mod.save_preferences(self.mod.PREF_PATH,managed_geometry=False)
        self.panel=self.mod.ModePanel()

    # Clean up the temporary regression fixtures.
    def tearDown(self):
        self.panel.on_unload();self.temp.cleanup()

    # Provide the select helper for the regression fixtures.
    def select(self, name):
        self.profile=name
        self.panel.on_lifecycle_event("PresetSelected",types.SimpleNamespace(msg="printer",name=name))

    # Verify pipeline readback and manual recheck.
    def test_pipeline_readback_and_manual_recheck(self):
        m=self.mod
        self.panel.on_load()
        bundle=self.mock.host.preset_bundle()
        process=types.SimpleNamespace(name="Test process",config_value=lambda key:self.own_pipeline)
        bundle.current_process_preset=lambda:process
        bundle.full_config_value=lambda key:self.effective_pipeline
        self.mock.host.preset_bundle=lambda:bundle
        for own,effective,expected in (
            ([],[],"missing"),
            ([m.PIPELINE_NAME],[m.PIPELINE_NAME],"selected"),
            ([m.PIPELINE_NAME]*2,[m.PIPELINE_NAME]*2,"duplicate/obsolete"),
            ([m.PIPELINE_NAME],[],"unknown"),
            (None,None,"unknown"),
        ):
            self.own_pipeline=own;self.effective_pipeline=effective
            self.panel.on_message({"action":"refresh"})
            self.assertEqual(m.STATE.pipeline_status,expected)
            self.assertEqual(bool(m.STATE.pipeline_warning),expected!="selected")
            self.assertIn("Manual pipeline recheck: status="+expected,m.LOGGER.file.read_text())
        self.assertIn("network send",m.STATE.pipeline_warning)

    # Verify notification preferences independent log always.
    def test_notification_preferences_independent_log_always(self):
        self.panel.on_load()
        self.panel.on_message({"action":"diagnostic_notifications","value":False})
        self.panel.on_message({"action":"slicing_notifications","value":True})
        m=self.mod

        # Perform the requested native preset update in the background.
        def worker():
            m.record_advisory("diagnostic",self.profile,"Unimportant flag")
            m.record_advisory("slicing",self.profile,"Profile matched heater")
            m.record_advisory("slicing",self.profile,"Profile matched heater")
        t=threading.Thread(target=worker);t.start();t.join()
        # Worker has no direct UI calls; one deduplicated notice delivered on UI poll.
        self.assertEqual(self.notices,[])
        self.panel.on_message({"action":"poll"})
        self.assertEqual(len(self.notices),1)
        self.assertIn("Profile matched heater",self.notices[0][1])
        self.assertIn("Unimportant flag",m.LOGGER.file.read_text())
        self.panel.on_message({"action":"slicing_notifications","value":False})
        m.record_advisory("slicing",self.profile,"New warning still logged")
        self.panel.on_message({"action":"poll"})
        self.assertEqual(len(self.notices),1)
        self.assertIn("New warning still logged",m.LOGGER.file.read_text())
        self.panel.load_preferences()
        self.assertFalse(m.STATE.diagnostic_notifications)
        self.assertFalse(m.STATE.slicing_notifications)
        self.assertFalse(self.panel.snapshot()["slicing_notifications"])

    # Verify notification preference does not invalidate.
    def test_notification_preference_does_not_invalidate(self):
        self.panel.on_load();m=self.mod
        revision=m.STATE.revision;m.STATE.slice_revision=revision
        self.panel.on_message({"action":"slicing_notifications","value":False})
        self.assertEqual(m.STATE.slice_revision,revision)
        self.assertEqual(m.STATE.revision,revision)

    # Verify startup M1D.
    def test_startup_m1d(self):
        self.panel.on_load()
        self.assertEqual(len(self.docks),1)
        self.assertTrue(self.docks[0].visible)
        self.assertEqual(self.docks[0].messages[-1]["mode"],"Multi")
        self.assertFalse(self.mod.LOGGER.started)

    # Verify other profile switch and reset.
    def test_other_profile_switch_and_reset(self):
        self.profile="Other"; self.panel.on_load()
        self.assertEqual(self.docks,[])
        self.select("Sovol M1D")
        self.assertTrue(self.docks[0].visible)
        self.mod.STATE.set_mode("Mirror")
        self.select("Other")
        self.assertFalse(self.docks[0].visible)
        self.select("Sovol M1D")
        self.assertEqual(len(self.docks),1)
        self.assertTrue(self.docks[0].visible)
        self.assertEqual(self.mod.STATE.selection.mode,"Multi")

    # Verify manual hide and run.
    def test_manual_hide_and_run(self):
        self.panel.on_load()
        self.panel.on_message({"action":"hide"})
        self.assertFalse(self.docks[0].visible)
        self.panel.on_message({"action":"poll"})
        self.assertFalse(self.docks[0].visible)
        self.assertEqual(self.panel.execute()[0],"success")
        self.assertTrue(self.docks[0].visible)

    # Verify hide notification reopens without reset.
    def test_hide_notification_reopens_without_reset(self):
        self.panel.on_load()
        self.mod.STATE.set_mode("Copy");self.mod.STATE.set_tool(3)
        rev=self.mod.STATE.revision
        self.panel.on_message({"action":"hide"})
        self.assertEqual(len(self.notices),1)
        self.assertIn("Copy",self.notices[0][1])
        self.assertEqual(self.notices[0][2]["hyper_text"],"Show M1D controls")
        self.assertTrue(self.notices[0][2]["on_click"]())
        self.assertTrue(self.docks[0].visible)
        self.assertEqual(self.mod.STATE.selection,self.mod.Selection("Copy",3))
        self.assertEqual(self.mod.STATE.revision,rev)
        self.assertEqual(self.docks[0].kwargs["title"],"M1D Controls")

    # Verify auto hide no notification and stale link.
    def test_auto_hide_no_notification_and_stale_link(self):
        self.panel.on_load()
        self.panel.on_message({"action":"hide"})
        stale=self.notices[0][2]["on_click"]
        self.select("Other")
        self.assertEqual(len(self.notices),1)
        self.assertTrue(stale())
        self.assertFalse(self.docks[0].visible)
        self.select("Sovol M1D")
        self.panel.on_message({"action":"hide"})
        self.assertTrue(stale())
        self.assertFalse(self.docks[0].visible)
        self.assertTrue(self.notices[-1][2]["on_click"]())
        self.assertTrue(self.docks[0].visible)

    # Verify notification api missing fallback.
    def test_notification_api_missing_fallback(self):
        self.panel.on_load()
        del self.mock.host.ui.push_notification
        self.panel.on_message({"action":"hide"})
        self.assertFalse(self.docks[0].visible)
        self.assertEqual(self.panel.execute()[0],"success")
        self.assertTrue(self.docks[0].visible)

    # Verify native close notification recreates panel.
    def test_native_close_notification_recreates_panel(self):
        self.panel.on_load()
        self.docks[0].close()
        self.assertEqual(len(self.notices),1)
        self.assertTrue(self.notices[0][2]["on_click"]())
        self.assertEqual(len(self.docks),2)
        self.assertTrue(self.docks[-1].visible)

    # Verify old link after unload.
    def test_old_link_after_unload(self):
        self.panel.on_load()
        self.panel.on_message({"action":"hide"})
        self.panel.on_unload()
        self.assertTrue(self.notices[0][2]["on_click"]())
        self.assertFalse(self.docks[0].visible)

    # Verify shared reminder persistence.
    def test_shared_reminder_persistence(self):
        self.panel.on_load()
        ui=self.mock.host.ui
        ui.show_dialog=lambda **kwargs:{"ok":True,"skip":True}
        self.assertTrue(self.panel.confirm_mode("Single"))
        self.assertFalse(self.panel.reminders)
        ui.show_dialog=lambda **kw:self.fail("suppressed reminder appeared")
        self.assertTrue(self.panel.confirm_mode("Mirror"))
        p=self.mod.ModePanel();p.on_load()
        self.assertFalse(p.reminders)
        p.set_reminders(True);self.assertTrue(self.mod.load_reminders(self.mod.PREF_PATH))

    # Verify cancel does not suppress reminders.
    def test_cancel_does_not_suppress_reminders(self):
        self.panel.on_load()
        self.mock.host.ui.show_dialog=lambda **kwargs:{"ok":False,"skip":True}
        self.assertFalse(self.panel.confirm_mode("Copy"))
        self.assertTrue(self.panel.reminders)

    # Verify manual close and return.
    def test_manual_close_and_return(self):
        self.panel.on_load()
        self.docks[0].close()
        self.select(self.profile)
        self.assertEqual(len(self.docks),1)
        self.select("Other"); self.select("Sovol M1D")
        self.assertEqual(len(self.docks),2)
        self.assertTrue(self.docks[-1].visible)

    # Verify deferred startup.
    def test_deferred_startup(self):
        self.ready=False; self.panel.on_load()
        self.assertEqual(len(self.docks),1)
        self.assertFalse(self.docks[0].messages[-1]["profile_ready"])
        self.assertFalse(self.docks[0].messages[-1]["m1d"])
        self.panel.on_message({"action":"poll"})  # no modal for unavailable presets
        self.ready=True
        self.panel.on_message({"action":"poll"})
        self.assertTrue(self.docks[0].visible)
        self.assertTrue(self.docks[0].messages[-1]["m1d"])
        self.assertEqual(len(self.docks),1)

    # Verify late non M1D profile hides bootstrap.
    def test_late_non_m1d_profile_hides_bootstrap(self):
        self.ready=False; self.profile="Other"; self.panel.on_load()
        self.ready=True; self.panel.on_message({"action":"poll"})
        self.assertFalse(self.docks[0].visible)

    # Verify late dock retries on plate event.
    def test_late_dock_retries_on_plate_event(self):
        self.ready=False; self.dock_ready=False; self.panel.on_load()
        self.assertEqual(self.docks,[])
        self.ready=True; self.dock_ready=True
        self.panel.on_lifecycle_event("PlateSelected",types.SimpleNamespace())
        self.assertTrue(self.docks[0].visible)

    # Verify empty startup profile.
    def test_empty_startup_profile(self):
        self.profile=""; self.panel.on_load()
        self.assertFalse(self.docks[0].messages[-1]["profile_ready"])
        self.profile="Sovol M1D";self.panel.on_message({"action":"poll"})
        self.assertTrue(self.docks[0].messages[-1]["profile_ready"])

    # Verify late filament list does not prevent dock.
    def test_late_filament_list_does_not_prevent_dock(self):
        self.filaments_ready=False;self.panel.on_load()
        self.assertTrue(self.docks[0].visible)
        self.assertIsNone(self.docks[0].messages[-1]["count"])
        self.filaments_ready=True;self.panel.on_message({"action":"poll"})
        self.assertEqual(self.docks[0].messages[-1]["count"],7)

    # Verify preference failure does not prevent dock.
    def test_preference_failure_does_not_prevent_dock(self):
        self.mod.STATE.managed_geometry=False
        with patch.object(self.mod,"load_reminders",side_effect=RuntimeError("access denied")):
            self.panel.on_load()
        self.assertTrue(self.docks[0].visible)
        self.assertTrue(self.panel.reminders)
        self.assertTrue(any("Preference read deferred" in msg for msg in self.panel.startup_messages))

    # Verify manual run missing on load.
    def test_manual_run_missing_on_load(self):
        self.assertEqual(self.panel.execute()[0],"success")
        self.assertTrue(self.docks[0].visible)
        self.assertIn("Manual Run without observed on_load",self.mod.LOGGER.file.read_text())

    # Verify startup trace after dock message.
    def test_startup_trace_after_dock_message(self):
        self.panel.on_load();self.panel.on_message({"action":"refresh"})
        log=self.mod.LOGGER.file.read_text()
        self.assertIn("on_load entered",log)
        self.assertIn("Dock show requested",log)
        self.assertEqual(self.docks[0].show_calls,2)

    # Verify failed startup logging does not hide controls.
    def test_failed_startup_logging_does_not_hide_controls(self):
        self.panel.on_load()
        with patch.object(self.mod.LOGGER,"write",side_effect=RuntimeError("lock unavailable")):
            self.panel.on_message({"action":"refresh"})
        self.assertTrue(self.docks[0].visible)

    # Verify host layout hides after on load.
    def test_host_layout_hides_after_on_load(self):
        self.panel.on_load()
        dock=self.docks[0]
        dock.visible=False  # host restores a hidden layout; plugin still believes it visible
        self.panel.on_message({"action":"refresh"})
        self.assertTrue(dock.visible)
        dock.visible=False  # a later layout restoration
        self.panel.on_message({"action":"poll"})
        self.assertTrue(dock.visible)
        self.assertEqual(len(self.docks),1)
        self.assertIn("Deferred dock show #2 (poll) requested",self.mod.LOGGER.file.read_text())

    # Verify startup retry is bounded.
    def test_startup_retry_is_bounded(self):
        self.panel.on_load()
        for i in range(20):self.panel.on_message({"action":"poll"})
        self.assertEqual(self.docks[0].show_calls,5) # 1 initial show + 4 callback retries
        self.docks[0].visible=False
        self.panel.on_message({"action":"poll"})
        self.assertFalse(self.docks[0].visible)

    # Verify startup retry expires.
    def test_startup_retry_expires(self):
        self.panel.on_load()
        with patch.object(self.mod.time,"monotonic",return_value=self.panel.startup_show_deadline+1):
            self.panel.on_message({"action":"poll"})
        self.assertEqual(self.docks[0].show_calls,1)

    # Verify startup retry respects hide.
    def test_startup_retry_respects_hide(self):
        self.panel.on_load()
        self.panel.on_message({"action":"hide"})
        for i in range(5):self.panel.on_message({"action":"poll"})
        self.panel.on_lifecycle_event("NewProject",types.SimpleNamespace())
        self.assertFalse(self.docks[0].visible)
        self.assertEqual(self.docks[0].show_calls,1)

    # Verify startup retry stops after manual run.
    def test_startup_retry_stops_after_manual_run(self):
        self.panel.on_load()
        self.panel.execute()
        self.panel.on_message({"action":"poll"})
        self.assertEqual(self.docks[0].show_calls,2)

    # Verify startup retry cancels on other printer.
    def test_startup_retry_cancels_on_other_printer(self):
        self.panel.on_load();self.select("Other")
        self.panel.on_message({"action":"poll"})
        self.assertFalse(self.docks[0].visible)
        self.select("Sovol M1D")
        self.panel.on_message({"action":"poll"})
        self.assertEqual(self.docks[0].show_calls,2)

    # Verify startup project retry is once.
    def test_startup_project_retry_is_once(self):
        self.panel.on_load()
        self.docks[0].visible=False
        self.panel.on_lifecycle_event("ProjectOpened",types.SimpleNamespace())
        self.assertTrue(self.docks[0].visible)
        self.panel.on_lifecycle_event("NewProject",types.SimpleNamespace())
        self.assertEqual(self.docks[0].show_calls,2)

    # Verify startup retry cancels on native close.
    def test_startup_retry_cancels_on_native_close(self):
        self.panel.on_load(); self.docks[0].close()
        self.panel.on_message({"action":"poll"})
        self.assertFalse(self.docks[0].visible)
        self.assertEqual(len(self.docks),1)

    # Verify worker event does not open UI.
    def test_worker_event_does_not_open_ui(self):
        self.profile="Other";self.panel.on_load()
        t=threading.Thread(target=lambda:self.select("Sovol M1D"));t.start();t.join()
        self.assertEqual(self.docks,[])
        self.select("Sovol M1D")
        self.assertTrue(self.docks[0].visible)

    # Verify unload releases log.
    def test_unload_releases_log(self):
        self.panel.on_load()
        self.mod.LOGGER.start()
        self.assertTrue(self.mod.LOGGER.started)
        self.panel.on_unload()
        self.assertFalse(self.mod.LOGGER.started)
        self.assertIsNone(self.mod.LOGGER.lockfile)
        second=self.mod.SessionLog(Path(self.temp.name))
        second.start();second.close()
