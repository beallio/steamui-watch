import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import css_mappings
from css_mappings import extract_class_modules

MINIFIED = (
    '(self.webpackChunksteamui||[]).push([[7462],{11995:(X=>{X.exports={ClipUploadStatus:"_3rMEP"}}),'
    '25025:(X=>{X.exports={"duration-app-launch":"800ms",Clip:"_1fyr",}}),'
    '300:(X=>{X.exports={version:"3"}}),'
    '301:(X=>{X.exports={a:"x",b:Y.c}}),'
    '302:(X=>{X.exports={}}),'
    'foo.303:(X=>{X.exports={a:"x"}}),'
    '304:(X,Y,Z)=>{Z.d(Y,{a:()=>"x"})}}]);'
)

PRETTIER = """
      67512: (ye) => {
        ye.exports = {
          BreakNarrow: "1158px",
          "duration-app-launch": "800ms",
          Esc: "a\\"b",
        };
      },
"""


class ExtractClassModulesTest(unittest.TestCase):
    def test_minified_bundle(self):
        self.assertEqual(
            extract_class_modules([MINIFIED]),
            {
                "11995": {"ClipUploadStatus": "_3rMEP"},
                "25025": {"duration-app-launch": "800ms", "Clip": "_1fyr"},
            },
        )

    def test_prettier_bundle(self):
        self.assertEqual(
            extract_class_modules([PRETTIER]),
            {"67512": {"BreakNarrow": "1158px", "duration-app-launch": "800ms", "Esc": 'a"b'}},
        )

    def test_decodes_js_escapes(self):
        src = r'7:(e=>{e.exports={"T\xF6r":"T\xF6rl\xE9s",q:"\"\u00e9\u{1F600}\uD83D\uDE00\n"}})'
        self.assertEqual(
            extract_class_modules([src]),
            {"7": {"Tör": "Törlés", "q": '"é\U0001F600\U0001F600\n'}},
        )

    def test_skips_large_localization_module(self):
        body = ",".join(f'k{i}:"v"' for i in range(1001)) + ',AboutSettings:"About"'
        self.assertEqual(extract_class_modules([f"5:(e=>{{e.exports={{{body}}}}})"]), {})


class PipelineOutputTest(unittest.TestCase):
    def _run_pipeline(self, repo, outputs):
        (repo / "webpack").mkdir()
        (repo / "webpack-literals").mkdir()
        (repo / "css-fingerprints").mkdir()
        for script in css_mappings.PIPELINE:
            (repo / script).touch()
        for suffix in css_mappings.BRANCHES.values():
            (repo / "webpack" / f"100.{suffix}.json").write_text("{}")
            (repo / "webpack-literals" / f"100.{suffix}.json").write_text("[]")
            css_mappings.vite_css.save_fingerprint(
                repo / "css-fingerprints" / f"{suffix}.json.gz",
                {"schema": 1, "version": "100", "bundler": "webpack", "rules": [], "keyframes": {}},
            )
        generator = "from pathlib import Path\n"
        for name, payload in outputs.items():
            content = payload if isinstance(payload, str) else json.dumps(payload)
            generator += f"Path({name!r}).write_text({content!r}, encoding='utf-8')\n"
        (repo / css_mappings.PIPELINE[-1]).write_text(generator)
        with mock.patch.object(css_mappings, "fetch_manifest", return_value=("100", {})):
            return css_mappings.main([str(repo)])

    def test_pipeline_rejects_incompatible_outputs(self):
        for outputs in (
            {},
            {"stable.json": {"module": ["ok"]}},
            {"beta.json": {"module": ["ok"]}},
            {"beta.json": "not json", "stable.json": {"module": ["ok"]}},
            {"beta.json": {}, "stable.json": {"module": ["ok"]}},
            {"beta.json": [], "stable.json": {"module": ["ok"]}},
            {"beta.json": {"module": []}, "stable.json": {"module": ["ok"]}},
            {"beta.json": {"module": "not a list"}, "stable.json": {"module": ["ok"]}},
            {"beta.json": {"module": ["ok", 1]}, "stable.json": {"module": ["ok"]}},
            {"beta.json": {"module": ["ok"]}, "stable.json": {"module": ["ok", None]}},
        ):
            with self.subTest(outputs=outputs), tempfile.TemporaryDirectory() as tmp, self.assertRaises(SystemExit):
                self._run_pipeline(Path(tmp), outputs)

    def test_optional_history_keeps_only_fresh_valid_output(self):
        outputs = {"stable.json": {"id": ["stable"]}, "beta.json": {"id": ["beta"]}}
        module = {"name": None, "ids": {"100": "1"}, "classname_mappings": {"Button": {"100": "_new"}},
                  "ignore_webpack_keys": []}
        history = {"versions": {"100": ["stable", "beta"]}, "module_mappings": {"id": module}}
        write = "from pathlib import Path\nPath('mappings.json').write_text({!r})\n"
        valid = write.format(json.dumps(history))
        for case, script in (
            ("success", valid),
            ("missing", None),
            ("no output", ""),
            ("failed after writing", valid + "raise SystemExit(1)\n"),
            ("invalid JSON", write.format("{")),
            ("empty branches", write.format(json.dumps({**history, "versions": {"100": []}}))),
            ("unknown branch", write.format(json.dumps({**history, "versions": {"100": ["publicbeta"]}}))),
            ("incomplete module", write.format(json.dumps({**history, "module_mappings": {"id": {"ids": {}}}}))),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                repo = Path(tmp)
                output = repo / "mappings.json"
                output.write_text(json.dumps({**history, "versions": {"99": ["stable"]}}))
                if script is not None:
                    (repo / "emit_mappings.py").write_text(script)
                with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    self.assertEqual(self._run_pipeline(repo, outputs), 0)
                for name, contents in outputs.items():
                    self.assertEqual(json.loads((repo / name).read_text()), contents)
                if case == "success":
                    self.assertEqual(json.loads(output.read_text()), history)
                else:
                    self.assertFalse(output.exists())
                    self.assertIn("warning: skipping mappings.json", stderr.getvalue())

    def test_no_pipeline_writes_the_dump_without_requiring_final_outputs(self):
        bundle = {"sp.js": '1:(e=>{e.exports={Button:"_hashed"}})',
                  "sp.css": "/* .Commented{} */ ._hashed.Launch:not(.Off){color:red;background:url(a.png)}"
                            "@media (max-width: 1.5em){.SliderTrack{height:4px}}"}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "webpack").mkdir()
            for script in css_mappings.PIPELINE:
                (repo / script).touch()
            with (
                mock.patch.object(css_mappings, "fetch_manifest", return_value=("100", {})),
                mock.patch.object(css_mappings, "download_bundle", return_value=bundle),
                mock.patch.object(css_mappings, "MIN_MODULES", 1),
            ):
                self.assertEqual(css_mappings.main([str(repo), "--branch", "stable", "--no-pipeline"]), 0)
            self.assertEqual(
                json.loads((repo / "webpack" / "100.stable.json").read_text()),
                {"1": {"Button": "_hashed"}},
            )
            self.assertEqual(json.loads((repo / "webpack-literals" / "100.stable.json").read_text()),
                             ["Launch", "Off", "SliderTrack"])

    def test_retained_dump_gets_its_literal_list_without_being_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "webpack").mkdir()
            for script in css_mappings.PIPELINE:
                (repo / script).touch()
            retained = '{"1": {"Button": "_retained"}}'
            (repo / "webpack" / "100.stable.json").write_text(retained)
            bundle = {"sp.js": '1:(e=>{e.exports={Button:"_other"}})', "sp.css": "._retained.Launch{}"}
            with (
                mock.patch.object(css_mappings, "fetch_manifest", return_value=("100", {})),
                mock.patch.object(css_mappings, "download_bundle", return_value=bundle),
            ):
                self.assertEqual(css_mappings.main([str(repo), "--branch", "stable", "--no-pipeline"]), 0)
            self.assertEqual((repo / "webpack" / "100.stable.json").read_text(), retained)
            self.assertEqual(json.loads((repo / "webpack-literals" / "100.stable.json").read_text()), ["Launch"])
            fp = css_mappings.vite_css.load_fingerprint(repo / "css-fingerprints" / "stable.json.gz")
            self.assertEqual(fp["version"], "100")

    def test_vite_publicbeta_bootstraps_from_stable_fingerprint_and_excludes_vite_hashes_from_literals(self):
        stable_bundle = {
            "sp.js": '10:(e=>{e.exports={Button:"_oldButton",Label:"_oldLabel","duration-app-launch":"800ms"}})',
            "sp.css": "._oldButton{display:flex;width:123px}._oldButton ._oldLabel{color:#fff}.Launch{opacity:1}",
        }
        beta_bundle = {
            "library.js": 'const __vite__mapDeps=()=>[];var a=`newButton12-`,b=`newLabel123-`;',
            "css/chunk~1.css": (
                ".newButton12-{width:123px;display:flex}"
                ".newButton12- .newLabel123-{color:#fff}"
                ".unmatched12-{margin:4px}.Launch{opacity:1}"
            ),
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "webpack").mkdir()
            for script in css_mappings.PIPELINE:
                (repo / script).touch()
            # Stable 100 dump and literals already retained; fingerprint missing (first-run bootstrap!).
            (repo / "webpack" / "100.stable.json").write_text(
                json.dumps({"10": {"Button": "_oldButton", "Label": "_oldLabel", "duration-app-launch": "800ms"}})
            )
            (repo / "webpack" / "100.beta.json").write_text(
                json.dumps({"10": {"Button": "_oldButton", "Label": "_oldLabel", "duration-app-launch": "800ms"}})
            )
            (repo / "webpack-literals").mkdir()
            (repo / "webpack-literals" / "100.stable.json").write_text('["Launch"]')
            (repo / "webpack-literals" / "100.beta.json").write_text('["Launch"]')

            def fake_manifest(branch):
                return ("100", {"b": "stable"}) if branch == "stable" else ("200", {"b": "beta"})

            def fake_download(fields):
                return stable_bundle if fields["b"] == "stable" else beta_bundle

            with (
                mock.patch.object(css_mappings, "fetch_manifest", side_effect=fake_manifest),
                mock.patch.object(css_mappings, "download_bundle", side_effect=fake_download),
                mock.patch.object(css_mappings, "MIN_MODULES", 1),
            ):
                self.assertEqual(css_mappings.main([str(repo), "--no-pipeline"]), 0)

            self.assertEqual(
                json.loads((repo / "webpack" / "200.beta.json").read_text()),
                {"10": {"Button": "newButton12-", "Label": "newLabel123-", "duration-app-launch": "800ms"}},
            )
            # Unmatched Vite hash `unmatched12-` must NOT leak into webpack-literals!
            self.assertEqual(json.loads((repo / "webpack-literals" / "200.beta.json").read_text()), ["Launch"])
            self.assertEqual(
                css_mappings.vite_css.load_fingerprint(repo / "css-fingerprints" / "beta.json.gz")["version"],
                "200",
            )

    def test_vite_recovers_missing_webpack_exports_on_current_and_next_build_without_stealing(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            dumps = repo / "webpack"
            dumps.mkdir()
            for script in css_mappings.PIPELINE:
                (repo / script).touch()
            old = {"10": {"Button": "_button", "Art": "_art", "Label": "_label", "Taken": "_taken", "Later": "_later"},
                   "20": {"Wrapper": "_wrap"}}
            (dumps / "100.stable.json").write_text(json.dumps(old))
            fps = repo / "css-fingerprints"
            css_mappings.vite_css.save_fingerprint(fps / "webpack.json.gz", css_mappings._build_webpack_fingerprint(
                {"a.css": "._button{padding:3px}._label{width:41px}._taken{color:blue}._later{height:21px}"
                          "._wrap{position:absolute}._art{float:left}"}, old, "100"
            ))
            retained = {"10": {"Button": "keptButton1-", "Other": "claimedKey1-"}}
            (dumps / "150.stable.json").write_text(json.dumps(retained))
            transition = repo / "webpack-mappings" / "150to200.json"
            transition.parent.mkdir()
            transition.write_text('{"new":[],"mapped":{}}')
            (dumps / "200.stable.json").write_text(json.dumps(retained))
            (repo / "webpack-literals").mkdir()
            (repo / "webpack-literals" / "200.stable.json").write_text("[]")
            css = (".newButton12-{padding:3px}.newLabel123-{width:41px}"
                   ".claimedKey1-{color:blue}.keptButton1-{top:9px}.newWrapper1-{position:absolute}.newArtClass-{left:4px}")
            # An existing dump from before the JS order pass must get this pass once.
            fp = css_mappings._build_vite_fingerprint({"a.css": css}, "200")
            fp["webpack_version"] = "100"
            css_mappings.vite_css.save_fingerprint(fps / "stable.json.gz", fp)
            for version, extra in (("200", ""), ("300", ".laterClass1-{height:21px}")):
                bundle = {"a.js": "const __vite__mapDeps=()=>[];var a=`keptButton1-`,b=`newArtClass-`,c=`newLabel123-`;",
                          "a.css": css + extra}
                with (
                    mock.patch.object(css_mappings, "fetch_manifest", return_value=(version, {})),
                    mock.patch.object(css_mappings, "download_bundle", return_value=bundle),
                    mock.patch.object(css_mappings, "MIN_MODULES", 1),
                ):
                    css_mappings.main([str(repo), "--branch", "stable", "--no-pipeline"])
                expected = {**retained["10"], "Label": "newLabel123-", "Art": "newArtClass-"}
                if extra:
                    expected["Later"] = "laterClass1-"
                self.assertEqual(json.loads((dumps / f"{version}.stable.json").read_text()),
                                 {"10": expected, "20": {"Wrapper": "newWrapper1-"}})
            self.assertEqual(json.loads(transition.read_text())["new"], [{"new": "20", "possible_mappings": {}}])

    def test_vite_shared_version_reuses_other_branch_dump(self):
        beta_dump = {"10": {"Button": "newButton12-"}}
        vite_bundle = {
            "library.js": "const __vite__mapDeps=()=>[];",
            "css/chunk~1.css": ".newButton12-{width:123px}.Launch{opacity:1}",
        }
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "webpack").mkdir()
            for script in css_mappings.PIPELINE:
                (repo / script).touch()
            (repo / "webpack" / "200.beta.json").write_text(json.dumps(beta_dump))
            with (
                mock.patch.object(css_mappings, "fetch_manifest", return_value=("200", {})),
                mock.patch.object(css_mappings, "download_bundle", return_value=vite_bundle),
                mock.patch.object(css_mappings, "MIN_MODULES", 1),
            ):
                self.assertEqual(css_mappings.main([str(repo), "--branch", "stable", "--no-pipeline"]), 0)
            self.assertEqual(json.loads((repo / "webpack" / "200.stable.json").read_text()), beta_dump)

    def test_broken_vite_bundle_below_min_modules_still_fails(self):
        vite_bundle = {"library.js": "const __vite__mapDeps=()=>[];", "css/chunk~1.css": ".otherHash12-{color:red}"}
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "webpack").mkdir()
            (repo / "css-fingerprints").mkdir()
            for script in css_mappings.PIPELINE:
                (repo / script).touch()
            (repo / "webpack" / "100.beta.json").write_text('{"10": {"Button": "_old"}}')
            css_mappings.vite_css.save_fingerprint(
                repo / "css-fingerprints" / "beta.json.gz",
                {"schema": 1, "version": "100", "bundler": "webpack", "rules": [], "keyframes": {}},
            )
            with (
                mock.patch.object(css_mappings, "fetch_manifest", return_value=("200", {})),
                mock.patch.object(css_mappings, "download_bundle", return_value=vite_bundle),
                mock.patch.object(css_mappings, "MIN_MODULES", 1),
                self.assertRaisesRegex(SystemExit, "only 0 class modules"),
            ):
                css_mappings.main([str(repo), "--branch", "publicbeta", "--no-pipeline"])

class ValidateMatchesTest(unittest.TestCase):
    """Old 1 and 2 exist in version 100; 1 survives into 200, and 3 and 4 are new there."""

    def check(self, mapped, new=()):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "webpack").mkdir()
            (repo / "webpack-mappings").mkdir()
            (repo / "webpack" / "100.beta.json").write_text(json.dumps({"1": {"a": "x"}, "2": {"b": "y"}}))
            (repo / "webpack" / "200.beta.json").write_text(json.dumps({"1": {"a": "x"}, "3": {"b": "z"}, "4": {"c": "w"}}))
            doc = {"new": [{"new": n, "possible_mappings": {}} for n in new],
                   "mapped": {old: {"new": target, "possible_mappings": {old: 0.5}} for old, target in mapped.items()}}
            (repo / "webpack-mappings" / "100to200.json").write_text(json.dumps(doc))
            css_mappings.validate_matches(repo)

    def test_accepts_a_match_onto_a_new_module(self):
        self.check({"2": "3"}, new=["4"])

    def test_accepts_an_explicit_new_identity_for_a_reused_source_id(self):
        self.check({"1": "3"}, new=["1", "4"])

    def test_rejects_unsafe_matches(self):
        for mapped, new, reason in (
            ({"1": "3"}, [], "still exists"),
            ({"2": "1"}, [], "already existed"),  # target keeps its own history: merging crashes the pipeline
            ({"2": "3"}, ["3"], "used twice"),  # still listed as a brand-new module
            ({"2": "9"}, [], "not in version 200"),
            ({"9": "3"}, [], "not in version 100"),
        ):
            with self.subTest(mapped=mapped, new=new), self.assertRaisesRegex(SystemExit, reason):
                self.check(mapped, new)


if __name__ == "__main__":
    unittest.main()
