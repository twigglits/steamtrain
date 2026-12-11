"""The GUI's CLI client. Qt-free, so it runs headlessly in CI."""

import json
import unittest
from unittest import mock

from steamtrain_gui import client

from tests.coreproc import CORE, SKIP_REASON


class FakeCompleted:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


def stream(*records):
    return "".join(json.dumps(r) + "\n" for r in records)


def result(**fields):
    base = {"v": 1, "kind": "result", "ok": True, "outcome": "ok"}
    base.update(fields)
    return base


class ParseStreamTest(unittest.TestCase):
    def test_blank_lines_are_ignored(self):
        records = client.parse_stream('\n{"v": 1, "kind": "result"}\n\n')
        self.assertEqual(1, len(records))

    def test_non_json_line_is_a_protocol_error_naming_the_line(self):
        with self.assertRaises(client.ProtocolError) as caught:
            client.parse_stream('{"v": 1}\nnot json\n')
        self.assertIn("line 2", str(caught.exception))

    def test_a_newer_wire_format_is_refused_with_an_actionable_message(self):
        with self.assertRaises(client.ProtocolError) as caught:
            client.parse_stream('{"v": 2, "kind": "result"}\n')
        message = str(caught.exception)
        self.assertIn("v2", message)
        self.assertIn("mismatched", message)

    def test_unknown_kinds_pass_through_rather_than_crashing(self):
        """A newer Core may add record kinds; the client must degrade."""
        records = client.parse_stream('{"v": 1, "kind": "weather", "sunny": true}\n')
        self.assertEqual("weather", records[0]["kind"])

    def test_records_without_a_version_are_accepted(self):
        records = client.parse_stream('{"kind": "result"}\n')
        self.assertEqual(1, len(records))


class RunTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(client, "find_core", return_value="/usr/bin/steamtrain")
        patcher.start()
        self.addCleanup(patcher.stop)

    def invoke(self, text, returncode=0, stderr=""):
        return client.run(["scan"], runner=lambda argv, timeout:
                          FakeCompleted(text, returncode, stderr))

    def test_passes_json_flag_to_the_core(self):
        seen = {}

        def runner(argv, timeout):
            seen["argv"] = argv
            return FakeCompleted(stream(result()))

        client.run(["apply", "--dry-run"], runner=runner)
        self.assertEqual(["/usr/bin/steamtrain", "apply", "--dry-run", "--json"],
                         seen["argv"])

    def test_truncated_stream_is_reported_not_silently_accepted(self):
        with self.assertRaises(client.ProtocolError) as caught:
            self.invoke(stream({"v": 1, "kind": "game", "appid": "1"}))
        self.assertIn("without a result record", str(caught.exception))

    def test_empty_output_surfaces_stderr(self):
        with self.assertRaises(client.ProtocolError) as caught:
            self.invoke("", returncode=1, stderr="boom")
        self.assertIn("boom", str(caught.exception))

    def test_blocked_run_is_recognised_despite_exiting_zero(self):
        run = self.invoke(stream(result(ok=False, outcome="blocked",
                                        guardrail="steam-running",
                                        message="Steam is running")))
        self.assertEqual(0, run.returncode)
        self.assertTrue(run.blocked)
        self.assertFalse(run.ok)
        self.assertEqual("steam-running", run.guardrail)
        self.assertEqual("Steam is running", run.message)

    def test_doctor_exiting_two_is_not_treated_as_a_crash(self):
        run = client.run(["doctor"], runner=lambda argv, timeout: FakeCompleted(
            stream({"v": 1, "kind": "finding", "code": "legacy-install-shadowing"},
                   result(ok=False, outcome="error", findings=1)), 2))
        self.assertEqual(2, run.returncode)
        self.assertEqual(1, len(run.of_kind(client.KIND_FINDING)))

    def test_an_unknown_guardrail_code_is_carried_not_swallowed(self):
        """AD-3: render unknown codes generically, never crash or ignore them."""
        run = self.invoke(stream(result(ok=False, outcome="blocked",
                                        guardrail="something-new",
                                        message="a reason from a newer Core")))
        self.assertTrue(run.blocked)
        self.assertEqual("something-new", run.guardrail)
        self.assertEqual("a reason from a newer Core", run.message)


class JoiningTest(unittest.TestCase):
    """AD-15: state on change records, display metadata on game records."""

    def make(self, *records):
        return client.Run(list(records), 0)

    def test_games_are_keyed_for_joining(self):
        run = self.make({"kind": "game", "appid": "100", "name": "Fixture"},
                        {"kind": "change", "user": "1", "appid": "100",
                         "action": "set"},
                        result())
        games = run.games_by_appid()
        change = run.of_kind(client.KIND_CHANGE)[0]
        self.assertEqual("Fixture", games[change["appid"]]["name"])

    def test_a_change_without_a_game_record_is_expected_after_revert(self):
        run = self.make({"kind": "change", "user": "1", "appid": "999",
                         "action": "set"},
                        result())
        change = run.of_kind(client.KIND_CHANGE)[0]
        self.assertEqual({}, run.games_by_appid())
        # the caller falls back to the appid as the label
        self.assertEqual("999", change["appid"])


class FindCoreTest(unittest.TestCase):
    def test_missing_core_names_the_fix(self):
        with mock.patch.object(client.shutil, "which", return_value=None):
            with self.assertRaises(client.CoreNotFound) as caught:
                client.find_core()
        self.assertIn("Install the steamtrain package", str(caught.exception))

    def test_core_is_located_by_path_not_hardcoded(self):
        with mock.patch.object(client.shutil, "which",
                               return_value="/home/dev/.local/bin/steamtrain") as which:
            self.assertEqual("/home/dev/.local/bin/steamtrain", client.find_core())
        which.assert_called_once_with("steamtrain")


class VersionTest(unittest.TestCase):
    def test_parses_the_version_argparse_prints(self):
        with mock.patch.object(client, "find_core", return_value="/usr/bin/steamtrain"):
            version = client.core_version(
                runner=lambda argv, timeout: FakeCompleted("steamtrain 0.5.0\n"))
        self.assertEqual("0.5.0", version)


@unittest.skipIf(CORE is None, SKIP_REASON)
class RealCoreTest(unittest.TestCase):
    """End-to-end against the actual CLI in this checkout.

    The fakes above pin the client's behaviour; this pins the contract between
    the two halves. It is the test that fails if the Core's wire format drifts
    away from what the GUI expects, which no amount of mocking would catch.
    """

    @classmethod
    def setUpClass(cls):
        import os
        import subprocess
        import tempfile
        from pathlib import Path

        from tests.coreproc import make_bindir, make_manifest, make_steam_root, make_user

        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)

        cls.steam_root = make_steam_root(base)
        make_manifest(cls.steam_root, "100", "Fixture Game", "FixtureGame")
        make_user(cls.steam_root, "111")

        cls.bindir = make_bindir(base)
        cls.base = base
        cls.env_path = os.environ["PATH"]
        cls.subprocess = subprocess

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_core(self, *args):
        import os
        with mock.patch.dict(os.environ, {"PATH": self.bindir}):
            return client.run([
                *args,
                "--steam-root", str(self.steam_root),
                "--state-dir", str(self.base / "state"),
                "--config", str(self.base / "config.json"),
            ])

    def test_scan_round_trips_through_the_client(self):
        run = self.run_core("scan")
        self.assertTrue(run.ok)
        self.assertIsNotNone(run.result)
        self.assertEqual(1, len(run.of_kind(client.KIND_PROFILE)))
        games = run.games_by_appid()
        self.assertIn("100", games)
        self.assertEqual("Fixture Game", games["100"]["name"])

    def test_every_change_joins_to_a_game_record(self):
        run = self.run_core("scan")
        games = run.games_by_appid()
        for change in run.of_kind(client.KIND_CHANGE):
            self.assertIn(change["appid"], games)
            self.assertNotIn("name", change, "AD-15: no display metadata on changes")

    def test_counts_use_the_action_vocabulary_the_client_expects(self):
        run = self.run_core("scan")
        counts = run.result["counts"]
        self.assertEqual({"set", "skip-user-set", "skip-unchanged", "excluded"},
                         set(counts))

    def test_status_reports_config_absence_without_creating_it(self):
        from pathlib import Path
        config = self.base / "config-probe.json"
        import os
        with mock.patch.dict(os.environ, {"PATH": self.bindir}):
            run = client.run(["status", "--steam-root", str(self.steam_root),
                              "--state-dir", str(self.base / "state"),
                              "--config", str(config)])
        self.assertIs(run.result["config_exists"], False)
        self.assertFalse(Path(config).exists())

    def test_core_version_is_readable_for_the_parity_check(self):
        import os
        with mock.patch.dict(os.environ, {"PATH": self.bindir}):
            version = client.core_version()
        self.assertRegex(version, r"^\d+\.\d+\.\d+")


if __name__ == "__main__":
    unittest.main()


@unittest.skipIf(CORE is None, SKIP_REASON)
class SuggestRoundTripTest(unittest.TestCase):
    """`suggest` and `accept` through the client, against the real Core.

    The Core detects this machine's GPU, so the fixture table carries the same
    entries under every GPU key.
    """

    ENTRIES = [
        {"flag": "skip_launcher", "tier": "likely", "p": 0.7, "used": 41, "reports": 58,
         "since": "2024-11", "token": "--launcher-skip"},
        {"flag": "nvapi", "tier": "possible", "p": 0.3, "used": 6, "reports": 58,
         "since": "2024-11", "token": "PROTON_ENABLE_NVAPI=1"},
        {"flag": "gamemode", "tier": "popular", "p": 0.3, "used": 6, "reports": 58,
         "since": "2024-11", "token": "gamemoderun"},
    ]

    def setUp(self):
        import json
        import tempfile
        from pathlib import Path

        from tests.coreproc import make_bindir, make_manifest, make_steam_root, make_user

        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.steam_root = make_steam_root(self.base)
        make_manifest(self.steam_root, "200", "Windows Game", "WindowsGame")
        (self.steam_root / "steamapps" / "compatdata" / "200").mkdir(parents=True)
        make_user(self.steam_root, "111")
        self.bindir = make_bindir(self.base)
        self.data = self.base / "suggestions.json"
        flags = {
            "skip_launcher": {"kind": "fix", "position": "arg", "token": "--launcher-skip",
                              "conflicts": [], "gate": {}},
            "nvapi": {"kind": "fix", "position": "env", "token": "PROTON_ENABLE_NVAPI=1",
                      "conflicts": [], "gate": {"vendor": ["nvidia"]}},
            "gamemode": {"kind": "pref", "position": "wrap", "token": "gamemoderun",
                         "conflicts": [], "gate": {}},
        }
        keys = ["nvidia", "amd", "intel", "steamdeck", "unknown"]
        self.data.write_text(json.dumps({
            "format": 1, "data_through": "2099-01-01", "built": "2026-12-04",
            "attribution": "fixture", "flags": flags,
            "games": {"200": {key: self.ENTRIES for key in keys}}, "cold_start": {}}))

    def tearDown(self):
        self.tmp.cleanup()

    def run_core(self, *args):
        import os
        with mock.patch.dict(os.environ, {"PATH": self.bindir}):
            return client.run([
                *args,
                "--steam-root", str(self.steam_root),
                "--state-dir", str(self.base / "state"),
                "--config", str(self.base / "config.json"),
                "--data", str(self.data),
            ])

    def test_the_panel_rows_come_straight_from_the_core(self):
        try:
            from steamtrain_gui import models
        except ImportError:
            self.skipTest("PyQt6 not installed")
        rows = models.suggestion_rows_from_run(self.run_core("suggest"))
        self.assertTrue(rows)
        self.assertEqual({"Windows Game"}, {row.name for row in rows})
        skip = next(row for row in rows if row.flag == "skip_launcher")
        self.assertEqual("Likely needed", skip.kind_text)
        self.assertTrue(skip.acceptable)
        self.run_core("accept", "200", "skip_launcher")
        rows = models.suggestion_rows_from_run(self.run_core("suggest"))
        skip = next(row for row in rows if row.flag == "skip_launcher")
        self.assertEqual("Accepted", skip.status_text)

    def test_doctor_install_only_is_understood_and_quick(self):
        run = self.run_core_plain("doctor", "--install-only")
        self.assertEqual([], run.of_kind(client.KIND_FINDING))

    def run_core_plain(self, *args):
        import os
        with mock.patch.dict(os.environ, {"PATH": self.bindir}):
            return client.run([*args, "--config", str(self.base / "config.json")])

    def test_suggestions_use_the_vocabulary_the_client_mirrors(self):
        run = self.run_core("suggest")
        self.assertTrue(run.ok)
        self.assertEqual(client.DATA_OK, run.result["data"]["status"])
        suggestions = run.of_kind(client.KIND_SUGGESTION)
        self.assertEqual({"skip_launcher", "nvapi", "gamemode"},
                         {s["flag"] for s in suggestions})
        tiers = {client.TIER_LIKELY, client.TIER_POSSIBLE, client.TIER_POPULAR}
        for suggestion in suggestions:
            self.assertEqual("200", suggestion["appid"])
            self.assertIn(suggestion["tier"], tiers)
            self.assertIn("blocked_by", suggestion)

    def test_models_has_words_for_every_suggestion_code(self):
        try:
            from steamtrain_gui import models
        except ImportError:
            self.skipTest("PyQt6 not installed")
        import re
        from pathlib import Path
        codes = (Path(__file__).resolve().parent.parent / "src" / "codes.rs").read_text()
        blocked = set(re.findall(r'BlockedBy::\w+ => "([a-z-]+)"', codes))
        self.assertTrue(blocked)
        self.assertEqual(blocked, set(models.BLOCKED_TEXT))
        statuses = set(re.findall(r'DataStatus::\w+ => "([a-z-]+)"', codes))
        self.assertEqual(statuses, set(models.DATA_STATUS_TEXT))
        tiers = set(re.findall(r'Tier::\w+ => "([a-z-]+)"', codes))
        self.assertEqual(tiers, set(models.TIER_TEXT))
        self.assertEqual(tiers, set(models.TIER_TOOLTIP))

    def test_a_wrapper_names_its_program_and_is_not_offered_without_it(self):
        """The Core looks the program up on PATH, which here holds only
        `steamtrain`, so GameMode counts as not installed until it is put there."""
        try:
            from steamtrain_gui import models
        except ImportError:
            self.skipTest("PyQt6 not installed")
        from pathlib import Path

        rows = {row.flag: row for row in
                models.suggestion_rows_from_run(self.run_core("suggest"))}
        gamemode = rows["gamemode"]
        self.assertEqual("gamemoderun", gamemode.program)
        self.assertTrue(gamemode.program_missing)
        self.assertEqual(client.BLOCKED_NEEDS_PROGRAM, gamemode.blocked_by)
        self.assertFalse(gamemode.acceptable)
        self.assertEqual("Needs GameMode, which is not installed", gamemode.status_text)
        self.assertIsNone(rows["skip_launcher"].program, "an argument runs no program")

        run = self.run_core("accept", "200", "gamemode")
        self.assertFalse(run.ok)
        self.assertEqual([{"flag": "gamemode", "reason": client.BLOCKED_NEEDS_PROGRAM}],
                         run.result["refused"])

        helper = Path(self.bindir) / "gamemoderun"
        helper.write_text('#!/bin/sh\nexec "$@"\n')
        helper.chmod(0o755)
        rows = {row.flag: row for row in
                models.suggestion_rows_from_run(self.run_core("suggest"))}
        self.assertFalse(rows["gamemode"].program_missing)
        self.assertNotEqual(client.BLOCKED_NEEDS_PROGRAM, rows["gamemode"].blocked_by)

    def test_accept_then_remove_round_trips(self):
        run = self.run_core("accept", "200", "skip_launcher")
        self.assertTrue(run.ok, run.result)
        self.assertEqual(["skip_launcher"], run.result["accepted"])
        scan = self.run_core_plain("scan")
        change = [c for c in scan.of_kind(client.KIND_CHANGE) if c["appid"] == "200"][0]
        self.assertTrue(change["proposed"].endswith("%command% --launcher-skip"), change)

        run = self.run_core("accept", "200", "skip_launcher", "--remove")
        self.assertEqual(["skip_launcher"], run.result["removed"])
        self.assertEqual([], run.result["accepted"])

    def run_core_plain(self, *args):
        import os
        with mock.patch.dict(os.environ, {"PATH": self.bindir}):
            return client.run([
                *args,
                "--steam-root", str(self.steam_root),
                "--state-dir", str(self.base / "state"),
                "--config", str(self.base / "config.json"),
            ])
