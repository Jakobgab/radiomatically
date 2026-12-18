"""Tests fuer den directorctl-CLI-Parser (M0.5.2c7).

Bug-Basis: Dem 'show'-Subkommando fehlten die Standard-Argumente
(--date/--config-dir/--state-dir), cmd_show greift aber darueber auf
_paths(args) und args.date zu -> AttributeError. Der Parser-Test baut
alle Subkommandos und prueft die Namespaces, ohne die Befehle selbst
auszufuehren (kein State, kein Netz, keine Configs).
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "director"))

import directorctl  # noqa: E402


class CliParserTest(unittest.TestCase):
    def _parse(self, argv):
        return directorctl.build_parser().parse_args(argv)

    def test_show_hat_standard_args(self):
        args = self._parse(["show"])
        self.assertEqual(args.cmd, "show")
        self.assertIsNone(args.config_dir)
        self.assertIsNone(args.state_dir)
        self.assertIsNone(args.date)

    def test_show_mit_flags(self):
        args = self._parse(["show", "--date", "2026-12-18",
                            "--state-dir", "/tmp/x"])
        self.assertEqual(args.date, "2026-12-18")
        self.assertEqual(args.state_dir, "/tmp/x")

    def test_alle_befehle_parsen_und_haben_pfad_args(self):
        # Jeder Befehl, der _paths(args) aufruft, muss config_dir und
        # state_dir im Namespace haben (selftest braucht keine Pfade).
        # 'slots' MIT dabei: 22aa8dd hat gezeigt, dass ein Befehl im
        # Parser existieren und im fn-Dispatch fehlen kann.
        for cmd in ["simulate", "plan", "build", "scan", "simfetch",
                    "diag", "show", "news", "slots", "truth",
                    "truth-jump"]:
            args = self._parse([cmd])
            self.assertEqual(args.cmd, cmd)
            self.assertTrue(hasattr(args, "config_dir"), cmd)
            self.assertTrue(hasattr(args, "state_dir"), cmd)

    def test_slots_defaults_und_flags(self):
        args = self._parse(["slots"])
        self.assertEqual(args.hours, 3)
        self.assertIsNone(args.at)
        self.assertFalse(args.json)
        self.assertFalse(args.no_songs)
        self.assertIsNone(args.onair_dir)
        args = self._parse(["slots", "--hours", "6", "--json",
                            "--no-songs", "--at", "2026-12-18T21:30"])
        self.assertEqual(args.hours, 6)
        self.assertTrue(args.json)
        self.assertTrue(args.no_songs)
        self.assertEqual(args.at, "2026-12-18T21:30")

    def test_selftest_und_truth_jump_defaults(self):
        self.assertEqual(self._parse(["selftest"]).cmd, "selftest")
        jump = self._parse(["truth-jump"])
        self.assertIsNone(jump.position)
        self.assertFalse(jump.no_skip)


if __name__ == "__main__":
    unittest.main()
