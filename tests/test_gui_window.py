"""Settings window and table model. Headless via QT_QPA_PLATFORM=offscreen.

These run without a display, and deliberately without an event loop, so the
window's deferred initial refresh never fires and no real steamtrain process
is spawned.
"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests.qtapp import HAVE_QT, ensure_app

if HAVE_QT:
    from steamtrain_gui import client, models, window


def setUpModule():
    ensure_app()


def run_with(*records):
    return client.Run(list(records), 0)


def change(user="111", appid="100", action="set", current="", proposed="x"):
    return {"kind": "change", "user": user, "appid": appid, "action": action,
            "current": current, "proposed": proposed}


def game(appid="100", name="Fixture Game", runtime="proton"):
    return {"kind": "game", "appid": appid, "name": name, "runtime": runtime}


def result(**fields):
    base = {"kind": "result", "ok": True, "outcome": "ok"}
    base.update(fields)
    return base


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class RowsTest(unittest.TestCase):
    def test_change_joins_to_its_game_record_for_the_name(self):
        rows = models.rows_from_run(run_with(game(), change(), result()))
        self.assertEqual("Fixture Game", rows[0].name)
        self.assertEqual("proton", rows[0].runtime)

    def test_change_without_a_game_record_falls_back_to_the_appid(self):
        """Expected after a revert: state can hold uninstalled appids."""
        rows = models.rows_from_run(run_with(change(appid="999"), result()))
        self.assertEqual("999", rows[0].name)

    def test_one_row_per_user_appid_pair(self):
        rows = models.rows_from_run(run_with(
            game(), change(user="111"), change(user="222"), result()))
        self.assertEqual(2, len(rows))
        self.assertEqual({"111", "222"}, {r.user for r in rows})

    def test_unknown_action_is_shown_verbatim_not_blanked(self):
        rows = models.rows_from_run(run_with(change(action="teleported"), result()))
        self.assertEqual("teleported", rows[0].status_text)
        self.assertIn("does not recognise", rows[0].status_tooltip)

    def test_every_known_action_has_words_not_just_colour(self):
        for action in ("set", "skip-unchanged", "skip-user-set", "excluded"):
            with self.subTest(action=action):
                rows = models.rows_from_run(run_with(change(action=action), result()))
                self.assertTrue(rows[0].status_text.strip())
                self.assertTrue(rows[0].status_tooltip.strip())


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class ModelTest(unittest.TestCase):
    def setUp(self):
        self.model = models.GameTableModel()

    def test_model_is_read_only(self):
        self.model.set_rows(models.rows_from_run(run_with(game(), change(), result())))
        from PyQt6.QtCore import Qt
        flags = self.model.flags(self.model.index(0, models.COL_PROPOSED))
        self.assertFalse(flags & Qt.ItemFlag.ItemIsEditable)

    def test_single_account_is_not_multi_account(self):
        self.model.set_rows(models.rows_from_run(run_with(game(), change(), result())))
        self.assertFalse(self.model.multi_account)

    def test_two_accounts_are_detected(self):
        self.model.set_rows(models.rows_from_run(run_with(
            game(), change(user="111"), change(user="222"), result())))
        self.assertTrue(self.model.multi_account)

    def test_empty_current_reads_as_empty_not_blank(self):
        self.model.set_rows(models.rows_from_run(run_with(game(), change(), result())))
        from PyQt6.QtCore import Qt
        value = self.model.data(self.model.index(0, models.COL_CURRENT),
                                Qt.ItemDataRole.DisplayRole)
        self.assertEqual("(empty)", value)

    def test_status_cell_has_accessible_text_naming_the_game(self):
        self.model.set_rows(models.rows_from_run(run_with(game(), change(), result())))
        from PyQt6.QtCore import Qt
        text = self.model.data(self.model.index(0, models.COL_STATUS),
                               Qt.ItemDataRole.AccessibleTextRole)
        self.assertIn("Fixture Game", text)


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class WindowTest(unittest.TestCase):
    def make(self):
        win = window.MainWindow("0.5.0", "0.5.0")
        self.addCleanup(win.runner.wait)
        self.addCleanup(win.deleteLater)
        return win

    def test_account_column_hidden_with_one_account(self):
        win = self.make()
        win._on_run_finished(run_with(game(), change(), result(counts={})))
        self.assertTrue(win.table.isColumnHidden(models.COL_ACCOUNT))

    def test_account_column_shown_with_two_accounts(self):
        win = self.make()
        win._on_run_finished(run_with(
            game(), change(user="111"), change(user="222"), result(counts={})))
        self.assertFalse(win.table.isColumnHidden(models.COL_ACCOUNT))

    def test_steam_running_blocks_apply_and_explains_why(self):
        win = self.make()
        win._on_run_finished(run_with(game(), change(),
                                      result(counts={}, steam_running=True)))
        self.assertFalse(win.apply_button.isEnabled())
        self.assertIn("Steam", win.apply_button.toolTip())
        self.assertFalse(win.banner.isHidden())

    def test_steam_closed_leaves_apply_available(self):
        win = self.make()
        win._on_run_finished(run_with(game(), change(),
                                      result(counts={}, steam_running=False)))
        self.assertTrue(win.apply_button.isEnabled())

    def test_dry_run_stays_available_while_steam_runs(self):
        """apply --dry-run writes nothing, so Steam being open does not matter."""
        win = self.make()
        win._on_run_finished(run_with(game(), change(),
                                      result(counts={}, steam_running=True)))
        self.assertTrue(win.dry_run_button.isEnabled())

    def test_blocked_result_shows_the_cores_own_message(self):
        win = self.make()
        win._on_run_finished(run_with(result(
            ok=False, outcome="blocked", guardrail="steam-running",
            message="Steam is running; close it and re-run.", counts={})))
        self.assertIn("close it and re-run", win.banner.text())

    def test_unknown_guardrail_still_reaches_the_user(self):
        win = self.make()
        win._on_run_finished(run_with(result(
            ok=False, outcome="blocked", guardrail="brand-new-reason",
            message="a reason from a newer core", counts={})))
        self.assertIn("newer core", win.banner.text())

    def test_failure_is_surfaced_not_swallowed(self):
        win = self.make()
        win._on_run_failed("steamtrain is not on PATH")
        self.assertFalse(win.banner.isHidden())
        self.assertIn("not on PATH", win.banner.text())

    def test_degraded_mode_disables_every_write_action(self):
        win = self.make()
        win.set_degraded("An old install is still in the way.")
        for button in (win.apply_button, win.revert_button,
                       win.dry_run_button, win.refresh_button):
            self.assertFalse(button.isEnabled())
        self.assertFalse(win.schedule.isActive())

    def test_progress_records_drive_the_progress_bar(self):
        win = self.make()
        win._on_record({"kind": "progress", "done": 12, "total": 24})
        self.assertEqual(24, win.progress.maximum())
        self.assertEqual(12, win.progress.value())

    def test_versions_of_both_halves_are_shown(self):
        win = self.make()
        self.assertIn("0.5.0", win.version_label.text())


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class SchedulingTest(unittest.TestCase):
    """Scheduled runs exist while this window does, and there is no switch.

    Opening the window is the switch, so the tests assert the timer itself:
    there is no stored preference that could disagree with it, and the row
    reads its words back from the timer rather than from an intention.
    """

    def make(self):
        win = window.MainWindow("0.5.0", "0.5.0")
        self.addCleanup(win.runner.wait)
        self.addCleanup(win.deleteLater)
        return win

    def test_an_open_window_is_already_scheduling(self):
        win = self.make()
        self.assertTrue(win.schedule.isActive())
        self.assertEqual(30 * 60 * 1000, win.schedule.interval())

    def test_the_row_says_it_needs_the_window_open(self):
        win = self.make()
        self.assertIn("this window", win.schedule_label.text())

    def test_nothing_offers_to_switch_scheduling_off(self):
        """A checkbox here would be a second answer to "is it running?".

        The window's one checkbox filters the Suggestions list, inside that
        tab; no control anywhere mentions scheduling.
        """
        from PyQt6.QtWidgets import QAbstractButton, QCheckBox
        win = self.make()
        self.assertEqual([win.suggestions.show_blocked], win.findChildren(QCheckBox))
        for button in win.findChildren(QAbstractButton):
            self.assertNotIn("schedul", button.text().lower())

    def test_closing_the_window_ends_scheduled_runs(self):
        win = self.make()
        win.close()
        self.assertFalse(win.schedule.isActive())

    def test_a_tick_while_busy_is_skipped_rather_than_queued(self):
        win = self.make()
        started = []
        win._start = lambda *args: started.append(args)
        win.runner._busy = True   # as if a hand-driven run were in flight
        win._scheduled_run()
        self.assertEqual([], started)

    def test_a_tick_applies(self):
        win = self.make()
        started = []
        win._start = lambda *args: started.append(args)
        win._scheduled_run()
        self.assertEqual([(["apply"], "Writing launch options…")], started)

    def test_degraded_mode_stops_scheduling_and_says_so(self):
        win = self.make()
        win.set_degraded("An old install is still in the way.")
        self.assertFalse(win.schedule.isActive())
        self.assertIn("stopped", win.schedule_label.text())


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class FirstRunTest(unittest.TestCase):
    def test_defaults_to_autodetect(self):
        dialog = window.FirstRunDialog({"gpu_vendor": "nvidia"})
        self.addCleanup(dialog.deleteLater)
        self.assertEqual("auto", dialog.chosen_vendor())

    def test_offers_every_vendor_the_core_accepts(self):
        dialog = window.FirstRunDialog({"gpu_vendor": "unknown"})
        self.addCleanup(dialog.deleteLater)
        offered = {b.property("vendor") for b in dialog._buttons}
        self.assertEqual({"auto", "nvidia", "amd", "intel"}, offered)

    def test_selecting_a_vendor_is_reported(self):
        dialog = window.FirstRunDialog({"gpu_vendor": "unknown"})
        self.addCleanup(dialog.deleteLater)
        for button in dialog._buttons:
            if button.property("vendor") == "amd":
                button.setChecked(True)
        self.assertEqual("amd", dialog.chosen_vendor())


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class MigrationDialogTest(unittest.TestCase):
    def test_every_path_is_named_before_anything_is_removed(self):
        paths = ["/home/x/.local/bin/steamtrain", "/home/x/.local/lib/steamtrain"]
        dialog = window.MigrationDialog({"paths": paths})
        self.addCleanup(dialog.deleteLater)
        texts = [w.text() for w in dialog.findChildren(type(dialog.findChild(
            __import__("PyQt6.QtWidgets", fromlist=["QLabel"]).QLabel)))]
        joined = " ".join(texts)
        for path in paths:
            self.assertIn(path, joined)

    def test_states_that_config_and_state_are_preserved(self):
        dialog = window.MigrationDialog({"paths": []})
        self.addCleanup(dialog.deleteLater)
        from PyQt6.QtWidgets import QLabel
        joined = " ".join(label.text() for label in dialog.findChildren(QLabel))
        self.assertIn(".config/steamtrain", joined)
        self.assertIn(".local/state/steamtrain", joined)


if __name__ == "__main__":
    unittest.main()


def suggestion(appid="100", flag="skip_launcher", tier="likely", token="--launcher-skip",
               source="table", accepted=False, blocked_by=None, mod=None, works_with=None,
               used=41, reports=58, game_updated=False, requires=None):
    record = {"kind": "suggestion", "appid": appid, "flag": flag, "tier": tier,
              "source": source, "token": token, "accepted": accepted,
              "blocked_by": blocked_by, "mod": mod, "game_updated": game_updated,
              "requires": requires,
              "evidence": {"used": used, "reports": reports, "scope": "nvidia",
                           "since": "2024-11"}}
    if works_with is not None:
        record["works_with"] = works_with
    return record


def mangohud(installed, **fields):
    """A `mangohud` suggestion, as the Core reports it with MangoHud there or not."""
    if not installed:
        fields.setdefault("blocked_by", "needs-program")
    return suggestion(flag="mangohud", tier="popular", token="mangohud",
                      requires={"program": "mangohud", "installed": installed}, **fields)


def suggest_result(status="ok", **fields):
    return result(data={"status": status, "through": "2026-11-02"}, gpu_key="nvidia",
                  local={"cpu_class": "intel-legacy", "gpu_series": "rtx50",
                         "display": {"width": 3440, "height": 1440, "refresh": 100}},
                  **fields)


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class SuggestionRowsTest(unittest.TestCase):
    def rows(self, *records):
        return models.suggestion_rows_from_run(run_with(game(), *records, suggest_result()))

    def test_rows_are_named_from_the_game_record(self):
        rows = self.rows(suggestion())
        self.assertEqual("Fixture Game", rows[0].name)
        self.assertEqual("Likely needed", rows[0].kind_text)
        self.assertEqual("41 of 58 nvidia reports since 2024-11", rows[0].evidence_text)
        self.assertEqual("Available", rows[0].status_text)
        self.assertTrue(rows[0].acceptable)

    def test_an_ignored_setting_names_where_it_would_work(self):
        row = self.rows(suggestion(flag="wayland", token="PROTON_ENABLE_WAYLAND=1",
                                   blocked_by="proton-ignores",
                                   works_with=["GE-Proton10-34"]))[0]
        self.assertFalse(row.acceptable)
        self.assertEqual("This Proton version ignores this setting (works with GE-Proton10-34)",
                         row.status_text)
        self.assertIn("Properties, Compatibility", row.status_tooltip)

    def test_an_accepted_option_that_stopped_applying_says_so(self):
        row = self.rows(suggestion(accepted=True, blocked_by="gate-kernel"))[0]
        self.assertEqual("Accepted, but no longer applies: Needs a newer kernel",
                         row.status_text)
        self.assertIn("still writes", row.status_tooltip)

    def test_an_accepted_option_the_data_dropped_has_no_tier(self):
        row = self.rows(suggestion(tier=None, source="accepted", accepted=True,
                                   used=0, reports=0))[0]
        self.assertEqual("Accepted", row.kind_text)
        self.assertIn("no longer in the data", row.evidence_text)

    def test_an_update_since_accepting_is_pointed_out_and_can_be_confirmed(self):
        row = self.rows(suggestion(accepted=True, game_updated=True))[0]
        self.assertEqual("Accepted; the game has updated since", row.status_text)
        self.assertIn("Accept it again", row.status_tooltip)
        self.assertTrue(row.acceptable, "accepting again confirms it")
        row = self.rows(suggestion(accepted=True, game_updated=True,
                                   blocked_by="gate-kernel"))[0]
        self.assertFalse(row.acceptable)
        self.assertIn("no longer applies", row.status_text)

    def test_mod_hooks_are_labelled(self):
        row = self.rows(suggestion(flag="dll_overrides", tier="possible",
                                   token="WINEDLLOVERRIDES=dinput8=n,b",
                                   mod="ASI loader"))[0]
        self.assertEqual("Possible fix (for mods)", row.kind_text)
        self.assertIn("ASI loader", row.kind_tooltip)

    def test_unknown_codes_degrade_to_the_code(self):
        row = self.rows(suggestion(tier="someday", blocked_by="gate-moon"))[0]
        self.assertEqual("someday", row.kind_text)
        self.assertIn("gate-moon", row.status_text)

    def test_an_option_that_runs_a_program_says_which_and_that_it_is_there(self):
        row = self.rows(mangohud(installed=True))[0]
        self.assertTrue(row.acceptable)
        self.assertEqual("Available", row.status_text)
        for tip in (row.status_tooltip, row.program_tooltip):
            self.assertIn("“mangohud” in the launch options runs the game through MangoHud",
                          tip)
            self.assertIn("MangoHud is installed", tip)

    def test_an_option_whose_program_is_missing_is_not_offered_and_says_what_to_install(self):
        row = self.rows(mangohud(installed=False))[0]
        self.assertFalse(row.acceptable)
        self.assertEqual("Needs MangoHud, which is not installed", row.status_text)
        self.assertIn("MangoHud is not installed", row.status_tooltip)
        self.assertIn("cannot start it through one that is missing", row.status_tooltip)
        self.assertIn("Install the “mangohud” package, then press Check again",
                      row.status_tooltip)

    def test_an_accepted_option_whose_program_is_missing_is_not_written(self):
        row = self.rows(mangohud(installed=False, accepted=True))[0]
        self.assertTrue(row.withheld)
        self.assertEqual("Accepted, but not written: MangoHud is not installed",
                         row.status_text)
        self.assertIn("leaves this option out of the launch options", row.status_tooltip)
        self.assertNotIn("still writes", row.status_tooltip)
        self.assertIn("the next apply writes it", row.status_tooltip)
        # left out for the missing program, whatever reason the Core names first
        gated = self.rows(mangohud(installed=False, accepted=True,
                                   blocked_by="gate-vendor"))[0]
        self.assertTrue(gated.withheld)
        self.assertIn("not written", gated.status_text)

    def test_options_that_run_no_program_need_nothing_installed(self):
        row = self.rows(suggestion())[0]
        self.assertIsNone(row.program)
        self.assertEqual("", row.program_tooltip)
        self.assertFalse(row.withheld)
        self.assertEqual([], models.helper_notes([row]))

    def test_every_helper_has_a_name_what_it_does_and_what_to_install(self):
        for program, (name, what, source) in models.HELPERS.items():
            with self.subTest(program=program):
                self.assertTrue(name and what and source)
                note = models.HelperNote(program, False)
                self.assertIn(program, note.text)
                self.assertIn("Not installed", note.text)
                self.assertIn(source, note.text)
                self.assertIn("Installed.", models.HelperNote(program, True).text)

    def test_a_program_this_version_does_not_know_goes_by_its_own_name(self):
        row = self.rows(suggestion(flag="zink", token="zink-run", blocked_by="needs-program",
                                   requires={"program": "zink-run", "installed": False}))[0]
        self.assertEqual("Needs zink-run, which is not installed", row.status_text)
        self.assertIn("zink-run", models.helper_notes([row])[0].text)
        # and a Core that names no program still gets words, not a blank
        bare = self.rows(suggestion(blocked_by="needs-program"))[0]
        self.assertEqual("Needs a program that is not installed", bare.status_text)


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class SuggestionModelTest(unittest.TestCase):
    def test_options_that_do_not_apply_are_hidden_until_asked_for(self):
        model = models.SuggestionTableModel()
        model.set_rows(models.suggestion_rows_from_run(run_with(
            game(),
            suggestion(),
            suggestion(flag="nvapi", token="PROTON_ENABLE_NVAPI=1", blocked_by="gate-vendor"),
            suggestion(flag="hdr", token="PROTON_ENABLE_HDR=1", accepted=True,
                       blocked_by="proton-ignores"),
            suggest_result())))
        self.assertEqual(2, model.rowCount(), "an accepted row always shows")
        self.assertEqual(1, model.hidden_count)
        self.assertEqual(["hdr"], [r.flag for r in model.stale_accepted()])
        model.set_show_blocked(True)
        self.assertEqual(3, model.rowCount())

    def test_model_is_read_only_and_status_is_announced(self):
        from PyQt6.QtCore import Qt
        model = models.SuggestionTableModel()
        model.set_rows(models.suggestion_rows_from_run(run_with(game(), suggestion(),
                                                                suggest_result())))
        index = model.index(0, models.SUG_COL_STATUS)
        self.assertFalse(model.flags(index) & Qt.ItemFlag.ItemIsEditable)
        self.assertEqual("Fixture Game, --launcher-skip: Available",
                         model.data(index, Qt.ItemDataRole.AccessibleTextRole))


@unittest.skipUnless(HAVE_QT, "PyQt6 not installed")
class SuggestionsWindowTest(unittest.TestCase):
    def make(self):
        from unittest import mock
        win = window.MainWindow("0.5.0", "0.5.0")
        self.addCleanup(win.runner.wait)
        self.addCleanup(win.deleteLater)
        self.started = []

        def start(args):
            self.started.append(list(args))
            return True

        patcher = mock.patch.object(win.runner, "start", side_effect=start)
        patcher.start()
        self.addCleanup(patcher.stop)
        return win

    def finish(self, win, run):
        win._on_run_finished(run)
        win._start_next()  # what the deferred call does once the loop runs

    def test_opening_the_tab_checks_suggestions_once(self):
        win = self.make()
        win.tabs.setCurrentWidget(win.suggestions)
        self.assertEqual([["suggest"]], self.started)
        self.finish(win, run_with(game(), suggestion(), suggest_result()))
        win.tabs.setCurrentIndex(0)
        win.tabs.setCurrentWidget(win.suggestions)
        self.assertEqual([["suggest"]], self.started, "not again once loaded")

    def test_a_suggest_run_fills_the_panel_not_the_launch_options_table(self):
        win = self.make()
        win._on_run_finished(run_with(game(), change(), result(counts={})))
        win.check_suggestions()
        self.finish(win, run_with(game(), suggestion(), suggest_result()))
        self.assertEqual(1, win.model.rowCount(), "the scan's rows stay")
        self.assertEqual(1, win.suggestions.model.rowCount())
        self.assertIn("1 option to consider across 1 game", win.suggestions.summary.text())
        self.assertIn("3440×1440 at 100 Hz", win.suggestions.machine.text())

    def test_missing_data_is_explained(self):
        win = self.make()
        win.check_suggestions()
        self.finish(win, run_with(suggest_result(status="missing")))
        self.assertIn("steamtrain-data", win.suggestions.summary.text())

    def test_stale_accepted_options_are_called_out(self):
        win = self.make()
        win.check_suggestions()
        self.finish(win, run_with(game(), suggestion(accepted=True, blocked_by="gate-kernel"),
                                  suggest_result()))
        self.assertIn("no longer apply", win.suggestions.summary.text())

    def test_accepting_runs_one_accept_per_game_then_checks_again(self):
        win = self.make()
        win.check_suggestions()
        self.finish(win, run_with(
            game(), game(appid="200", name="Other"),
            suggestion(), suggestion(flag="gamemode", token="gamemoderun", tier="popular"),
            suggestion(appid="200"),
            suggestion(appid="200", flag="nvapi", token="PROTON_ENABLE_NVAPI=1",
                       blocked_by="gate-vendor"),
            suggest_result()))
        win.suggestions.table.selectAll()
        self.assertTrue(win.suggestions.accept_button.isEnabled())
        self.assertFalse(win.suggestions.remove_button.isEnabled())
        win.suggestions.accept_button.click()
        self.assertEqual(["accept", "100", "skip_launcher", "gamemode"], self.started[-1])

        self.finish(win, run_with(result(added=["skip_launcher", "gamemode"])))
        self.assertEqual(["accept", "200", "skip_launcher"], self.started[-1],
                         "the blocked nvapi row is not sent")
        self.finish(win, run_with(result(ok=False, outcome="error",
                                         refused=[{"flag": "skip_launcher",
                                                   "reason": "conflict"}])))
        self.assertEqual(["apply", "--dry-run"], self.started[-1])
        self.finish(win, run_with(game(), change(proposed="%command% --launcher-skip"),
                                  result(counts={"set": 1})))
        self.assertEqual("%command% --launcher-skip", win.model._rows[0].proposed,
                         "the dry run shows the result in the other tab")
        self.assertEqual(["suggest"], self.started[-1])
        self.finish(win, run_with(game(), suggestion(accepted=True), suggest_result()))
        self.assertIn("skip_launcher was not accepted: Conflicts with a better match",
                      win.banner.text())
        self.assertIn("Accepted skip_launcher, gamemode", win.banner.text())

    def test_helper_programs_are_explained_even_while_their_rows_are_hidden(self):
        win = self.make()
        win.check_suggestions()
        self.finish(win, run_with(game(), suggestion(), suggest_result()))
        self.assertTrue(win.suggestions.helpers.isHidden(), "no option needs a program")

        win.check_suggestions()
        self.finish(win, run_with(
            game(),
            suggestion(),
            suggestion(flag="gamemode", tier="popular", token="gamemoderun",
                       requires={"program": "gamemoderun", "installed": True}),
            mangohud(installed=False),
            suggest_result()))
        panel = win.suggestions
        self.assertEqual(["--launcher-skip", "gamemoderun"],
                         [panel.model.row(i).token for i in range(panel.model.rowCount())],
                         "the mangohud row is hidden: it is not offered")
        self.assertFalse(panel.helpers.isHidden())
        legend = panel.helpers.accessibleName()
        self.assertIn("gamemoderun runs GameMode", legend)
        self.assertIn("Installed.", legend)
        self.assertIn("mangohud runs MangoHud", legend)
        self.assertIn("Not installed, so steamtrain neither offers nor writes it. "
                      "Install the “mangohud” package, then press Check again.", legend)
        self.assertIn("<code>mangohud</code>", panel.helpers.text())


        # once MangoHud is installed, Check again offers it
        win.check_suggestions()
        self.finish(win, run_with(game(), mangohud(installed=True), suggest_result()))
        self.assertEqual(1, panel.model.rowCount())
        self.assertIn("mangohud runs MangoHud", panel.helpers.accessibleName())
        self.assertNotIn("Not installed", panel.helpers.accessibleName())

    def test_an_accepted_option_waiting_for_its_program_is_called_out(self):
        win = self.make()
        win.check_suggestions()
        self.finish(win, run_with(game(), mangohud(installed=False, accepted=True),
                                  suggest_result()))
        summary = win.suggestions.summary.text()
        self.assertIn("1 accepted option is left out of the launch options until "
                      "MangoHud is installed", summary)
        self.assertNotIn("still writes", summary)
        self.assertEqual(1, win.suggestions.model.rowCount(), "an accepted row always shows")
        win.suggestions.table.selectAll()
        self.assertFalse(win.suggestions.accept_button.isEnabled())
        self.assertTrue(win.suggestions.remove_button.isEnabled())

    def test_an_updated_game_is_summarised(self):
        win = self.make()
        win.check_suggestions()
        self.finish(win, run_with(game(), suggestion(accepted=True, game_updated=True),
                                  suggest_result()))
        self.assertIn("updated since", win.suggestions.summary.text())
        win.suggestions.table.selectAll()
        win.suggestions.accept_button.click()
        self.assertEqual(["accept", "100", "skip_launcher"], self.started[-1])

    def test_removing_sends_remove_for_accepted_rows_only(self):
        win = self.make()
        win.check_suggestions()
        self.finish(win, run_with(game(), suggestion(accepted=True, blocked_by="gate-kernel"),
                                  suggestion(flag="gamemode", token="gamemoderun"),
                                  suggest_result()))
        win.suggestions.table.selectAll()
        win.suggestions.remove_button.click()
        self.assertEqual(["accept", "100", "skip_launcher", "--remove"], self.started[-1])

    def test_buttons_wait_while_the_core_runs(self):
        win = self.make()
        win.check_suggestions()
        self.finish(win, run_with(game(), suggestion(), suggest_result()))
        win.suggestions.table.selectAll()
        win._on_busy_changed(True)
        self.assertFalse(win.suggestions.accept_button.isEnabled())
        self.assertFalse(win.suggestions.refresh_button.isEnabled())
        win._on_busy_changed(False)
        self.assertTrue(win.suggestions.accept_button.isEnabled())
