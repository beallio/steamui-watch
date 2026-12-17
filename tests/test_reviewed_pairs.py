import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import css_mappings
import vite_css


class ApplyReviewedPairsTest(unittest.TestCase):
    def fingerprint(self):
        return {"rules": [[10, 20, ["lostHash123-"]]], "keyframes": {}}

    def test_applies_valid_reviewed_pair(self):
        modules = {"10": {"Button": "newButton12-"}}
        old_modules = {"10": {"Button": "_oldButton", "Lost": "_deadOld"}}
        entries = {"10": {"Lost": {"old": "_deadOld", "new": "lostHash123-"}}}
        applied = vite_css.apply_reviewed_pairs(modules, old_modules, entries, self.fingerprint())
        self.assertEqual(applied, [("10", "Lost", None, "lostHash123-")])
        self.assertEqual(modules["10"]["Lost"], "lostHash123-")

    def test_skips_wrong_old_value_missing_css_and_used_hash(self):
        modules = {"10": {"Button": "newButton12-"}, "20": {"Other": "usedHash12-"}}
        old_modules = {"10": {"Lost": "_deadOld", "Gone": "_oldGone"}}
        entries = {"10": {
            "Lost": {"old": "_differentOld", "new": "lostHash123-"},
            "Gone": {"old": "_oldGone", "new": "absentHash1-"},
            "Used": {"old": "_oldUsed", "new": "usedHash12-"},
        }}
        fp = {"rules": [[10, 20, ["lostHash123-"]]], "keyframes": {}}
        self.assertEqual(vite_css.apply_reviewed_pairs(modules, old_modules, entries, fp), [])
        self.assertNotIn("Lost", modules["10"])


class ReviewedPairsPipelineTest(unittest.TestCase):
    def seed(self, repo, reviewed):
        dumps = repo / "webpack"
        dumps.mkdir()
        for script in css_mappings.PIPELINE:
            (repo / script).touch()
        old = {"10": {"Button": "_oldButton", "Lost": "_deadOld"}}
        (dumps / "100.stable.json").write_text(json.dumps(old))
        (dumps / "200.stable.json").write_text(json.dumps({"10": {"Button": "newButton12-"}}))
        fps = repo / "css-fingerprints"
        fps.mkdir()
        vite_css.save_fingerprint(fps / "webpack.json.gz", css_mappings._build_webpack_fingerprint(
            {"a.css": "._oldButton{width:123px}._deadOld{height:4px}"}, old, "100"
        ))
        vite_css.save_fingerprint(fps / "stable.json.gz", {
            "schema": 1, "version": "100", "bundler": "webpack", "rules": [], "keyframes": {},
        })
        (repo / "webpack-literals").mkdir()
        (repo / "webpack-literals" / "200.stable.json").write_text("[]")
        reviewed_path = repo / "reviewed.json"
        reviewed_path.write_text(json.dumps(reviewed))
        return reviewed_path

    def run_main(self, repo, reviewed_path, bundle):
        with (
            mock.patch.object(css_mappings, "REVIEWED_PAIRS", reviewed_path),
            mock.patch.object(css_mappings, "fetch_manifest", return_value=("200", {})),
            mock.patch.object(css_mappings, "download_bundle", return_value=bundle),
            mock.patch.object(css_mappings, "MIN_MODULES", 1),
        ):
            self.assertEqual(css_mappings.main([str(repo), "--branch", "stable", "--no-pipeline"]), 0)

    def test_applies_then_reprocesses_when_reviewed_file_changes(self):
        bundle = {
            "a.js": "const __vite__mapDeps=()=>[];var a=`newButton12-`;",
            "a.css": ".newButton12-{width:123px}.lostHash123-{height:4px}",
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            reviewed_path = self.seed(repo, {"200": {"10": {"Lost": {"old": "_deadOld", "new": "lostHash123-"}}}})
            self.run_main(repo, reviewed_path, bundle)
            dump = json.loads((repo / "webpack" / "200.stable.json").read_text())
            self.assertEqual(dump, {"10": {"Button": "newButton12-", "Lost": "lostHash123-"}})
            fp_path = repo / "css-fingerprints" / "stable.json.gz"
            fp = vite_css.load_fingerprint(fp_path)
            self.assertEqual(fp["reviewed_pairs"], css_mappings._reviewed_marker(
                json.loads(reviewed_path.read_text()), "200"))

            # Unchanged reviewed input: retained dump is skipped without downloading.
            with (
                mock.patch.object(css_mappings, "REVIEWED_PAIRS", reviewed_path),
                mock.patch.object(css_mappings, "fetch_manifest", return_value=("200", {})),
                mock.patch.object(css_mappings, "download_bundle",
                                  side_effect=AssertionError("should skip")) as dl,
            ):
                css_mappings.main([str(repo), "--branch", "stable", "--no-pipeline"])
            dl.assert_not_called()

            # Changed reviewed value: marker mismatch reprocesses and updates the retained dump.
            reviewed_path.write_text(json.dumps(
                {"200": {"10": {"Lost": {"old": "_deadOld", "new": "secondLost1-"}}}}))
            self.run_main(repo, reviewed_path, {
                "a.js": "const __vite__mapDeps=()=>[];var a=`newButton12-`;",
                "a.css": ".newButton12-{width:123px}.secondLost1-{height:4px}",
            })
            dump = json.loads((repo / "webpack" / "200.stable.json").read_text())
            self.assertEqual(dump, {"10": {"Button": "newButton12-", "Lost": "secondLost1-"}})


if __name__ == "__main__":
    unittest.main()
