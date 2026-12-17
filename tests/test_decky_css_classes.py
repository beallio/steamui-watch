"""Unit tests for decky_css_classes.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import decky_css_classes as mod


def _seed_mappings(
    root: Path,
    *,
    stable: dict[str, list[str]],
    beta: dict[str, list[str]],
    stable_ver: str = "1797451042",
    beta_ver: str = "1797451042",
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "stable.json").write_text(json.dumps(stable), encoding="utf-8")
    (root / "beta.json").write_text(json.dumps(beta), encoding="utf-8")
    webpack = root / "webpack"
    webpack.mkdir(parents=True, exist_ok=True)
    (webpack / f"{stable_ver}.stable.json").write_text("{}", encoding="utf-8")
    (webpack / f"{beta_ver}.beta.json").write_text("{}", encoding="utf-8")
    return root


class DeckyCssClassesTest(unittest.TestCase):
    def test_repo_keys_file_is_valid_and_sorted(self):
        keys_path = Path(mod.__file__).resolve().with_name("decky_css_classes_keys.json")
        keys = mod.load_keys(keys_path)
        self.assertEqual(len(keys), 50)
        self.assertEqual(keys, sorted(keys))

    def test_merges_beta_and_stable_latest_only_without_legacy_aliases(self):
        with tempfile.TemporaryDirectory() as td:
            root = _seed_mappings(
                Path(td),
                stable={
                    "ELzXGJn8_BoxSizer": [
                        "_ELzXGJn8_BoxSizer",
                        "BoxSizer",
                        "appdetails_BoxSizer_2Eh7S",
                        "_2Eh7Soh97QONu_grMi2m66",
                    ],
                    "cuOVbdpY_GameStatsSection": [
                        "GameStatsSection",
                        "_1mDAVT4sTzFRwJtlKCw2Ws",
                    ],
                },
                beta={
                    "ELzXGJn8_BoxSizer": [
                        "BoxSizer",
                        "qmSsmzf9b4E-",
                    ],
                    "cuOVbdpY_GameStatsSection": [
                        "GameStatsSection",
                        "DX26wbzR1iU-",
                    ],
                },
                stable_ver="1794536281",
                beta_ver="1797451042",
            )
            manifest = mod.build_manifest(
                root,
                ["ELzXGJn8_BoxSizer", "cuOVbdpY_GameStatsSection", "missing_Key"],
                now=1797452000,
            )
            self.assertEqual(manifest["schema"], 1)
            self.assertEqual(manifest["revision"], 1797452000)
            self.assertEqual(
                manifest["versions"],
                {"stable": "1794536281", "beta": "1797451042"},
            )
            self.assertEqual(
                manifest["classes"],
                {
                    "ELzXGJn8_BoxSizer": ["qmSsmzf9b4E-", "_2Eh7Soh97QONu_grMi2m66"],
                    "cuOVbdpY_GameStatsSection": ["DX26wbzR1iU-", "_1mDAVT4sTzFRwJtlKCw2Ws"],
                },
            )

    def test_preserves_previous_candidates_and_revision_stability(self):
        with tempfile.TemporaryDirectory() as td:
            root = _seed_mappings(
                Path(td),
                stable={"cuOVbdpY_GameStatsSection": ["GameStatsSection", "DX26wbzR1iU-"]},
                beta={"cuOVbdpY_GameStatsSection": ["GameStatsSection", "DX26wbzR1iU-"]},
            )
            previous = {
                "schema": 1,
                "revision": 1797452000,
                "versions": {"stable": "1794536281", "beta": "1797451042"},
                "classes": {
                    "cuOVbdpY_GameStatsSection": ["DX26wbzR1iU-", "_1mDAVT4sTzFRwJtlKCw2Ws"],
                },
            }
            # Same merged classes -> keeps previous revision even when versions/now advance.
            unchanged = mod.build_manifest(
                root,
                ["cuOVbdpY_GameStatsSection"],
                previous=previous,
                now=1797500000,
            )
            self.assertEqual(unchanged["revision"], 1797452000)
            self.assertEqual(
                unchanged["classes"],
                {"cuOVbdpY_GameStatsSection": ["DX26wbzR1iU-", "_1mDAVT4sTzFRwJtlKCw2Ws"]},
            )

            # New beta hash -> bumps revision and prepends new hash, capping at 6.
            _seed_mappings(
                Path(td),
                stable={"cuOVbdpY_GameStatsSection": ["DX26wbzR1iU-"]},
                beta={"cuOVbdpY_GameStatsSection": ["NewBetaHash-"]},
            )
            previous_full = {
                "schema": 1,
                "revision": 1797452000,
                "versions": {"stable": "1797451042", "beta": "1797451042"},
                "classes": {
                    "cuOVbdpY_GameStatsSection": ["DX26wbzR1iU-", "h2", "h3", "h4", "h5", "h6"],
                },
            }
            updated = mod.build_manifest(
                root,
                ["cuOVbdpY_GameStatsSection"],
                previous=previous_full,
                now=1797451000,  # even if clock is behind prev_revision, revision must strictly rise
            )
            self.assertEqual(updated["revision"], 1797452001)
            self.assertEqual(
                updated["classes"],
                {"cuOVbdpY_GameStatsSection": ["NewBetaHash-", "DX26wbzR1iU-", "h2", "h3", "h4", "h5"]},
            )

    def test_identifier_validation_rejects_leading_hyphen_digit_and_selectors(self):
        self.assertTrue(mod.is_valid_css_identifier("DX26wbzR1iU-"))
        self.assertTrue(mod.is_valid_css_identifier("-gmqfyWnoYk-"))
        self.assertTrue(mod.is_valid_css_identifier("_1mDAVT4sTzFRwJtlKCw2Ws"))
        for bad in ("-1abc", "1abc", "", "a b", "a.b", "--custom", "a;color:red"):
            with self.subTest(bad=bad):
                self.assertFalse(mod.is_valid_css_identifier(bad))

    def test_validate_manifest_rejects_invalid_payloads_and_oversized_files(self):
        valid = {
            "schema": 1,
            "revision": 1797451042,
            "versions": {"stable": "1797451042", "beta": "1797451042"},
            "classes": {"cuOVbdpY_GameStatsSection": ["DX26wbzR1iU-"]},
        }
        mod.validate_manifest(valid)

        bad_cases = [
            {**valid, "schema": 2},
            {**valid, "revision": 0},
            {**valid, "revision": True},
            {**valid, "classes": {}},
            {**valid, "classes": {"cuOVbdpY_GameStatsSection": []}},
            {**valid, "classes": {"cuOVbdpY_GameStatsSection": ["-1bad"]}},
            {**valid, "classes": {"cuOVbdpY_GameStatsSection": ["dup", "dup"]}},
            {**valid, "classes": {"cuOVbdpY_GameStatsSection": ["a", "b", "c", "d", "e", "f", "g"]}},
        ]
        for payload in bad_cases:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    mod.validate_manifest(payload)

        with self.assertRaises(ValueError):
            mod.validate_manifest(valid, raw_bytes=mod.MAX_MANIFEST_BYTES + 1)

    def test_cli_generates_and_validates_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mappings = _seed_mappings(
                root / "mappings",
                stable={"cuOVbdpY_GameStatsSection": ["DX26wbzR1iU-"]},
                beta={"cuOVbdpY_GameStatsSection": ["DX26wbzR1iU-"]},
            )
            keys_file = root / "keys.json"
            keys_file.write_text('["cuOVbdpY_GameStatsSection"]', encoding="utf-8")
            out = root / "site" / "decky-css-classes.json"
            self.assertEqual(
                mod.main([str(mappings), "--keys", str(keys_file), "--output", str(out)]),
                0,
            )
            self.assertEqual(mod.main(["--validate", str(out)]), 0)


if __name__ == "__main__":
    unittest.main()
