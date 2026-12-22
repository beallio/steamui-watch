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
        applied, active, skipped = vite_css.apply_reviewed_pairs(
            modules, old_modules, entries, self.fingerprint()
        )
        self.assertEqual(applied, [("10", "Lost", None, "lostHash123-")])
        self.assertEqual(active, {"10": {"Lost": "lostHash123-"}})
        self.assertEqual(skipped, [])
        self.assertEqual(modules["10"]["Lost"], "lostHash123-")

    def test_skips_wrong_old_missing_css_and_used_hash(self):
        modules = {"10": {"Button": "newButton12-"}, "30": {"Else": "usedHash123-"}}
        old_modules = {"10": {"Lost": "_deadOld", "Gone": "_oldGone", "Used": "_oldUsed"}}
        entries = {"10": {
            "Lost": {"old": "_differentOld", "new": "lostHash123-"},
            "Gone": {"old": "_oldGone", "new": "absentHash1-"},
            "Used": {"old": "_oldUsed", "new": "usedHash123-"},
        }}
        fp = {"rules": [[10, 20, ["lostHash123-"]], [11, 21, ["usedHash123-"]]], "keyframes": {}}
        applied, active, skipped = vite_css.apply_reviewed_pairs(modules, old_modules, entries, fp)
        self.assertEqual(applied, [])
        self.assertEqual(active, {})
        self.assertEqual([reason for _, _, reason in skipped],
                         ["new hash not in CSS", "old value differs", "new hash already used"])
        self.assertNotIn("Lost", modules["10"])

    def test_skips_slot_conflict_and_duplicate_new_hash(self):
        modules = {"10": {"Lost": "matcherWrong1-"}}
        old_modules = {"10": {"Lost": "_deadOld"}}
        entries = {"10": {"Lost": {"old": "_deadOld", "new": "lostHash123-"}}}
        applied, active, skipped = vite_css.apply_reviewed_pairs(
            modules, old_modules, entries, self.fingerprint()
        )
        self.assertEqual(applied, [])
        self.assertEqual(active, {})
        self.assertEqual([reason for _, _, reason in skipped], ["slot already assigned"])
        self.assertEqual(modules["10"]["Lost"], "matcherWrong1-")

        modules = {"10": {}, "20": {}}
        old_modules = {"10": {"Lost": "_deadOld"}, "20": {"Other": "_oldOther"}}
        entries = {"10": {"Lost": {"old": "_deadOld", "new": "lostHash123-"}},
                   "20": {"Other": {"old": "_oldOther", "new": "lostHash123-"}}}
        applied, active, skipped = vite_css.apply_reviewed_pairs(
            modules, old_modules, entries, self.fingerprint()
        )
        self.assertEqual(applied, [])
        self.assertEqual(active, {})
        self.assertEqual([reason for _, _, reason in skipped],
                         ["duplicate reviewed claim", "duplicate reviewed claim"])

    def test_existing_matcher_value_is_not_recorded_as_reviewed(self):
        modules = {"10": {"Lost": "lostHash123-"}}
        old_modules = {"10": {"Lost": "_deadOld"}}
        entries = {"10": {"Lost": {"old": "_deadOld", "new": "lostHash123-"}}}
        applied, active, skipped = vite_css.apply_reviewed_pairs(
            modules, old_modules, entries, self.fingerprint()
        )
        self.assertEqual((applied, active, skipped), ([], {}, []))
        self.assertEqual(vite_css.revert_reviewed_pairs(modules, active), [])
        self.assertEqual(modules["10"]["Lost"], "lostHash123-")

    def test_entry_order_does_not_change_result(self):
        fp = {"rules": [[10, 20, ["lostHash123-"]], [11, 21, ["otherHash12-"]]], "keyframes": {}}
        old_modules = {"10": {"Lost": "_deadOld"}, "20": {"Other": "_oldOther"}}
        entries = {"10": {"Lost": {"old": "_deadOld", "new": "lostHash123-"}},
                   "20": {"Other": {"old": "_oldOther", "new": "otherHash12-"}}}
        results = []
        for ordered in (entries, dict(reversed(list(entries.items())))):
            modules = {"10": {}, "20": {}}
            results.append(vite_css.apply_reviewed_pairs(modules, old_modules, ordered, fp))
        self.assertEqual(results[0], results[1])
        self.assertEqual([entry[:2] for entry in results[0][0]], [("10", "Lost"), ("20", "Other")])

    def test_revert_removes_only_matching_reviewed_values(self):
        modules = {"10": {"Lost": "lostHash123-", "Keep": "newButton12-"}, "20": {"Lost": "otherValue1-"}}
        previous = {"10": {"Lost": "lostHash123-", "Keep": "someOther1-"}, "20": {"Lost": "lostHash123-"}}
        removed = vite_css.revert_reviewed_pairs(modules, previous)
        self.assertEqual(removed, [("10", "Lost", "lostHash123-")])
        self.assertEqual(modules, {"10": {"Keep": "newButton12-"}, "20": {"Lost": "otherValue1-"}})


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
            {"a.css": "._oldButton{width:123px}"}, old, "100"
        ))
        vite_css.save_fingerprint(fps / "stable.json.gz", {
            "schema": 1, "version": "100", "bundler": "webpack", "rules": [], "keyframes": {},
        })
        (repo / "webpack-literals").mkdir()
        (repo / "webpack-literals" / "200.stable.json").write_text("[]")
        (repo / "webpack-mappings").mkdir()
        (repo / "webpack-mappings" / "100to200.json").write_text('{"new":[],"mapped":{}}')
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

    def test_applies_then_reprocesses_and_reverts_when_reviewed_file_changes(self):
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
            self.assertEqual(fp["reviewed_applied"], {"10": {"Lost": "lostHash123-"}})

            # Unchanged reviewed input: retained dump is skipped without downloading.
            with (
                mock.patch.object(css_mappings, "REVIEWED_PAIRS", reviewed_path),
                mock.patch.object(css_mappings, "fetch_manifest", return_value=("200", {})),
                mock.patch.object(css_mappings, "download_bundle",
                                  side_effect=AssertionError("should skip")) as dl,
            ):
                css_mappings.main([str(repo), "--branch", "stable", "--no-pipeline"])
            dl.assert_not_called()

            # Changed reviewed value: marker mismatch reverts old value, then applies the new one.
            reviewed_path.write_text(json.dumps(
                {"200": {"10": {"Lost": {"old": "_deadOld", "new": "secondLost1-"}}}}))
            self.run_main(repo, reviewed_path, {
                "a.js": "const __vite__mapDeps=()=>[];var a=`newButton12-`;",
                "a.css": ".newButton12-{width:123px}.secondLost1-{height:4px}",
            })
            dump = json.loads((repo / "webpack" / "200.stable.json").read_text())
            self.assertEqual(dump, {"10": {"Button": "newButton12-", "Lost": "secondLost1-"}})

    def test_removing_reviewed_entry_reverts_retained_dump(self):
        bundle = {
            "a.js": "const __vite__mapDeps=()=>[];var a=`newButton12-`;",
            "a.css": ".newButton12-{width:123px}.lostHash123-{height:4px}",
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            reviewed_path = self.seed(repo, {"200": {"10": {"Lost": {"old": "_deadOld", "new": "lostHash123-"}}}})
            self.run_main(repo, reviewed_path, bundle)
            self.assertIn("Lost", json.loads((repo / "webpack" / "200.stable.json").read_text())["10"])
            reviewed_path.write_text("{}")
            self.run_main(repo, reviewed_path, bundle)
            dump = json.loads((repo / "webpack" / "200.stable.json").read_text())
            self.assertEqual(dump, {"10": {"Button": "newButton12-"}})
            fp = vite_css.load_fingerprint(repo / "css-fingerprints" / "stable.json.gz")
            self.assertEqual(fp["reviewed_pairs"], "")
            self.assertEqual(fp["reviewed_applied"], {})

    def test_reviewed_created_module_is_recorded_as_restored(self):
        old = {"10": {"Button": "_oldButton"}, "20": {"Lost2": "_deadLost2"}}
        bundle = {
            "a.js": "const __vite__mapDeps=()=>[];var a=`newButton12-`;",
            "a.css": ".newButton12-{width:123px}.lostOther12-{height:4px}",
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            seed_repo = repo
            reviewed_path = self.seed(seed_repo, {"200": {"20": {"Lost2": {"old": "_deadLost2", "new": "lostOther12-"}}}})
            (repo / "webpack" / "100.stable.json").write_text(json.dumps(old))
            vite_css.save_fingerprint(repo / "css-fingerprints" / "webpack.json.gz",
                                      css_mappings._build_webpack_fingerprint(
                                          {"a.css": "._oldButton{width:123px}"}, old, "100"))
            (repo / "webpack" / "150.stable.json").write_text(json.dumps({"10": {"Button": "oldVite"}}))
            (repo / "webpack-mappings" / "150to200.json").write_text('{"new":[],"mapped":{}}')
            # The next build already had the module back; 10 moved to 11 there and its ID was reused.
            (repo / "webpack-mappings" / "200to250.json").write_text(json.dumps({
                "new": [{"new": mid, "possible_mappings": {}} for mid in ("10", "20", "30")],
                "mapped": {"10": {"new": "11", "possible_mappings": {}}},
            }))
            self.run_main(repo, reviewed_path, bundle)
            dump = json.loads((repo / "webpack" / "200.stable.json").read_text())
            self.assertEqual(dump["20"], {"Lost2": "lostOther12-"})
            following = json.loads((repo / "webpack-mappings" / "200to250.json").read_text())
            self.assertEqual([e["new"] for e in following["new"]], ["10", "30"])
            doc = json.loads((repo / "webpack-mappings" / "150to200.json").read_text())
            self.assertIn("20", [e["new"] for e in doc["new"]])

            # Withdrawing the only reviewed property removes the module and its transition entry.
            (repo / "webpack-mappings" / "200to300.json").write_text(
                '{"new":[],"mapped":{"20":{"new":"target0","possible_mappings":{}}}}')
            (repo / "webpack" / "301.stable.json").write_text(json.dumps({"20": {"X": "y"}}))
            (repo / "webpack-mappings" / "200to301.json").write_text('{"new":[],"mapped":{}}')
            reviewed_path.write_text("{}")
            self.run_main(repo, reviewed_path, bundle)
            dump = json.loads((repo / "webpack" / "200.stable.json").read_text())
            self.assertNotIn("20", dump)
            doc = json.loads((repo / "webpack-mappings" / "150to200.json").read_text())
            self.assertNotIn("20", [e["new"] for e in doc["new"]])
            outgoing = json.loads((repo / "webpack-mappings" / "200to300.json").read_text())
            self.assertNotIn("20", outgoing["mapped"])
            self.assertIn("target0", [entry["new"] for entry in outgoing["new"]])
            same_id = json.loads((repo / "webpack-mappings" / "200to301.json").read_text())
            self.assertIn("20", [entry["new"] for entry in same_id["new"]])

    def test_shared_reuse_copies_reviewed_dump_and_skips_matchers(self):
        bundle = {
            "a.js": "const __vite__mapDeps=()=>[];var a=`newButton12-`;",
            "a.css": ".newButton12-{width:123px}.lostHash123-{height:4px}",
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            dumps = repo / "webpack"
            dumps.mkdir()
            for script in css_mappings.PIPELINE:
                (repo / script).touch()
            old = {"10": {"Button": "_oldButton", "Lost": "_deadOld"}}
            (dumps / "100.stable.json").write_text(json.dumps(old))
            stale = {"10": {"Button": "newButton12-", "Lost": "firstLost12-"}}
            (dumps / "200.stable.json").write_text(json.dumps(stale))
            stable = {"10": {"Button": "newButton12-", "Lost": "lostHash123-"}}
            fps = repo / "css-fingerprints"
            fps.mkdir()
            vite_css.save_fingerprint(fps / "webpack.json.gz", css_mappings._build_webpack_fingerprint(
                {"a.css": "._oldButton{width:123px}"}, old, "100"))
            vfp = css_mappings._build_vite_fingerprint({"a.css": bundle["a.css"]}, "200")
            vfp.update({"webpack_version": "100", "js_run_matches": 5, "block_matches": 7,
                        "reviewed_pairs": css_mappings._reviewed_marker(
                            {"200": {"10": {"Lost": {"old": "_deadOld", "new": "firstLost12-"}}}}, "200"),
                        "reviewed_applied": {"10": {"Lost": "firstLost12-"}}})
            vite_css.save_fingerprint(fps / "stable.json.gz", vfp)
            (repo / "webpack-literals").mkdir()
            (repo / "webpack-literals" / "200.stable.json").write_text("[]")
            reviewed_path = repo / "reviewed.json"
            reviewed_path.write_text(json.dumps(
                {"200": {"10": {"Lost": {"old": "_deadOld", "new": "lostHash123-"}}}}))
            with (
                mock.patch.object(css_mappings, "REVIEWED_PAIRS", reviewed_path),
                mock.patch.object(css_mappings, "fetch_manifest", return_value=("200", {})),
                mock.patch.object(css_mappings, "download_bundle", return_value=bundle),
                mock.patch.object(css_mappings, "MIN_MODULES", 1),
                mock.patch.object(vite_css, "match_css_block_gaps",
                                  side_effect=AssertionError("should not rerun matchers")),
                mock.patch.object(vite_css, "match_vite_export_runs",
                                  side_effect=AssertionError("should not rerun matchers")),
                mock.patch.object(css_mappings, "_record_restored_modules") as record,
            ):
                self.assertEqual(css_mappings.main([str(repo), "--branch", "publicbeta", "--no-pipeline"]), 0)
            self.assertEqual(json.loads((dumps / "200.beta.json").read_text()), stable)
            self.assertEqual(json.loads((dumps / "200.stable.json").read_text()), stable)
            bfp = vite_css.load_fingerprint(fps / "beta.json.gz")
            self.assertEqual((bfp["js_run_matches"], bfp["block_matches"]), (5, 7))
            self.assertEqual(bfp["reviewed_applied"], {"10": {"Lost": "lostHash123-"}})
            ownership = json.loads((fps / "reviewed-applied.json").read_text())
            self.assertEqual(ownership["200.beta"], {"10": {"Lost": "lostHash123-"}})
            self.assertEqual(ownership["200.stable"], {"10": {"Lost": "lostHash123-"}})
            beta_calls = [c for c in record.call_args_list if c[0][2] == "beta"]
            self.assertEqual(len(beta_calls), 1)
            call_args, call_kwargs = beta_calls[0]
            _, _, suffix, restored = call_args
            self.assertEqual(suffix, "beta")
            self.assertEqual(restored, set(stable))
            self.assertEqual(call_kwargs["present"], set(stable))

            # Shared reuse withdraws a reviewed value the source dump still contains.
            (dumps / "200.beta.json").unlink()
            (fps / "beta.json.gz").unlink()
            reviewed_path.write_text("{}")
            with (
                mock.patch.object(css_mappings, "REVIEWED_PAIRS", reviewed_path),
                mock.patch.object(css_mappings, "fetch_manifest", return_value=("200", {})),
                mock.patch.object(css_mappings, "download_bundle", return_value=bundle),
                mock.patch.object(css_mappings, "MIN_MODULES", 1),
                mock.patch.object(vite_css, "match_css_block_gaps",
                                  side_effect=AssertionError("should not rerun matchers")),
                mock.patch.object(vite_css, "match_vite_export_runs",
                                  side_effect=AssertionError("should not rerun matchers")),
                mock.patch.object(css_mappings, "_record_restored_modules"),
            ):
                self.assertEqual(css_mappings.main([str(repo), "--branch", "publicbeta", "--no-pipeline"]), 0)
            self.assertEqual(json.loads((dumps / "200.beta.json").read_text()),
                             {"10": {"Button": "newButton12-"}})
            bfp = vite_css.load_fingerprint(fps / "beta.json.gz")
            self.assertEqual(bfp["reviewed_applied"], {})
            self.assertFalse((fps / "reviewed-applied.json").exists())

    def test_withdrawal_repairs_companion_dump_after_branch_advances(self):
        bundle = {
            "a.js": "const __vite__mapDeps=()=>[];var a=`newButton12-`;",
            "a.css": ".newButton12-{width:123px}.lostHash123-{height:4px}",
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            dumps = repo / "webpack"
            dumps.mkdir()
            for script in css_mappings.PIPELINE:
                (repo / script).touch()
            old = {"10": {"Button": "_oldButton", "Lost": "_deadOld"}}
            (dumps / "100.stable.json").write_text(json.dumps(old))
            stale = {"10": {"Button": "newButton12-", "Lost": "lostHash123-"}}
            (dumps / "200.stable.json").write_text(json.dumps(stale))
            (dumps / "200.beta.json").write_text(json.dumps(stale))
            fps = repo / "css-fingerprints"
            fps.mkdir()
            vite_css.save_fingerprint(fps / "webpack.json.gz", css_mappings._build_webpack_fingerprint(
                {"a.css": "._oldButton{width:123px}"}, old, "100"))
            old_marker = css_mappings._reviewed_marker(
                {"200": {"10": {"Lost": {"old": "_deadOld", "new": "lostHash123-"}}}}, "200")
            sfp = css_mappings._build_vite_fingerprint({"a.css": bundle["a.css"]}, "200")
            sfp.update({"webpack_version": "100", "js_run_matches": 0, "block_matches": 0,
                        "reviewed_pairs": old_marker})
            vite_css.save_fingerprint(fps / "stable.json.gz", sfp)
            beta_fp = css_mappings._build_vite_fingerprint({"a.css": bundle["a.css"]}, "300")
            vite_css.save_fingerprint(fps / "beta.json.gz", beta_fp)
            (repo / "webpack-literals").mkdir()
            (repo / "webpack-literals" / "200.stable.json").write_text("[]")
            (repo / "webpack-literals" / "200.beta.json").write_text("[]")
            (fps / "reviewed-applied.json").write_text(json.dumps({
                "200.stable": {"10": {"Lost": "lostHash123-"}},
                "200.beta": {"10": {"Lost": "lostHash123-"}},
            }))
            reviewed_path = repo / "reviewed.json"
            reviewed_path.write_text("{}")
            with (
                mock.patch.object(css_mappings, "REVIEWED_PAIRS", reviewed_path),
                mock.patch.object(css_mappings, "fetch_manifest", return_value=("200", {})),
                mock.patch.object(css_mappings, "download_bundle", return_value=bundle),
                mock.patch.object(css_mappings, "MIN_MODULES", 1),
            ):
                self.assertEqual(css_mappings.main([str(repo), "--branch", "stable", "--no-pipeline"]), 0)
            expected = {"10": {"Button": "newButton12-"}}
            self.assertEqual(json.loads((dumps / "200.stable.json").read_text()), expected)
            self.assertEqual(json.loads((dumps / "200.beta.json").read_text()), expected)
            self.assertFalse((fps / "reviewed-applied.json").exists())

    def test_new_version_reconciles_reviewed_reference_before_matching(self):
        bundle = {
            "a.js": "const __vite__mapDeps=()=>[];var a=`newButton12-`;",
            "a.css": ".newButton12-{width:123px}.lostHash123-{height:4px}.extraHash12-{top:1px}",
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            dumps = repo / "webpack"
            dumps.mkdir()
            for script in css_mappings.PIPELINE:
                (repo / script).touch()
            old = {"10": {"Button": "_oldButton", "Lost": "_deadOld"},
                   "20": {"Extra": "_oldExtra"}}
            (dumps / "100.stable.json").write_text(json.dumps(old))
            (dumps / "100.beta.json").write_text(json.dumps({"10": {"Button": "_oldButton"}}))
            (repo / "webpack-mappings").mkdir()
            (repo / "webpack-mappings" / "100to200.json").write_text('{"new":[],"mapped":{}}')
            ref = {"10": {"Button": "newButton12-"}}
            (dumps / "200.beta.json").write_text(json.dumps(ref))
            fps = repo / "css-fingerprints"
            fps.mkdir()
            vite_css.save_fingerprint(fps / "webpack.json.gz", css_mappings._build_webpack_fingerprint(
                {"a.css": "._oldButton{width:123px}"}, old, "100"))
            ref_fp = css_mappings._build_vite_fingerprint({"a.css": bundle["a.css"]}, "200")
            vite_css.save_fingerprint(fps / "beta.json.gz", ref_fp)
            (repo / "webpack-literals").mkdir()
            (repo / "webpack-literals" / "300.beta.json").write_text("[]")
            reviewed_path = repo / "reviewed.json"
            reviewed_path.write_text(json.dumps({"200": {
                "10": {"Lost": {"old": "_deadOld", "new": "lostHash123-"}},
                "20": {"Extra": {"old": "_oldExtra", "new": "extraHash12-"}},
            }}))
            with (
                mock.patch.object(css_mappings, "REVIEWED_PAIRS", reviewed_path),
                mock.patch.object(css_mappings, "fetch_manifest", return_value=("300", {})),
                mock.patch.object(css_mappings, "download_bundle", return_value=bundle),
                mock.patch.object(css_mappings, "MIN_MODULES", 1),
            ):
                self.assertEqual(css_mappings.main([str(repo), "--branch", "publicbeta", "--no-pipeline"]), 0)
            historical = json.loads((dumps / "200.beta.json").read_text())
            self.assertEqual(historical["10"]["Lost"], "lostHash123-")
            self.assertEqual(historical["20"], {"Extra": "extraHash12-"})
            transition = json.loads((repo / "webpack-mappings" / "100to200.json").read_text())
            self.assertIn("20", [entry["new"] for entry in transition["new"]])
            ownership = json.loads((fps / "reviewed-applied.json").read_text())
            self.assertEqual(ownership["200.beta"], {
                "10": {"Lost": "lostHash123-"}, "20": {"Extra": "extraHash12-"},
            })
            dump = json.loads((dumps / "300.beta.json").read_text())
            self.assertEqual(dump["10"]["Lost"], "lostHash123-")
            self.assertEqual(dump["20"]["Extra"], "extraHash12-")

    def test_invalid_reviewed_file_fails_with_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "reviewed.json"
            with self.assertRaisesRegex(SystemExit, "cannot read reviewed pairs"):
                css_mappings._load_reviewed_pairs(path)
            path.write_text('{"200": {"10": {"Lost": {"old": "_old", "new": 1}}}}')
            with self.assertRaisesRegex(SystemExit, "invalid pair"):
                css_mappings._load_reviewed_pairs(path)


if __name__ == "__main__":
    unittest.main()
