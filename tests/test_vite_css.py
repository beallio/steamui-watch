import gzip
import tempfile
import unittest
from pathlib import Path

import vite_css


class ViteDetectionTest(unittest.TestCase):
    def test_detects_vite_and_rolldown_bundles(self):
        self.assertTrue(vite_css.is_vite_bundle(["const __vite__mapDeps=(i)=>i;"]))
        self.assertTrue(vite_css.is_vite_bundle(["/* https://rolldown.rs/in-depth/bundling-cjs */"]))
        self.assertFalse(vite_css.is_vite_bundle(["(self.webpackChunksteamui||[]).push([[1],{}]);"]))
        self.assertFalse(vite_css.is_vite_bundle(["const __vite__mapDeps=1;", "self.webpackChunksteamui"]))
        self.assertFalse(vite_css.is_vite_bundle(["console.log('plain');"]))

    def test_vite_hash_pattern(self):
        for valid in ("mORFK1ZCuIg-", "_8VNLBL23-Uw-", "-lZeM6FxbKY-", "kg8VJS07NZk-"):
            self.assertTrue(vite_css.is_vite_hash(valid), valid)
        for invalid in ("Launch", "GamepadMode", "fntOoeLPSTpmyXGGmgf99", "short-", "too_long_class_name-"):
            self.assertFalse(vite_css.is_vite_hash(invalid), invalid)


class ExtractViteJsModulesTest(unittest.TestCase):
    def test_extracts_var_backed_objects_and_namespace_exports(self):
        src = (
            'var a=`mORFK1ZCuIg-`,b=`_8VNLBL23-Uw-`,c=`500px`,'
            'obj={narrowWidth:c,"duration-app-launch":`800ms`,Dialog:a,Active:b};'
            'r({Tab:()=>d,Selected:()=>e,default:()=>nsObj});'
            'var d=`ClGEWqq4TSI-`,e=`PCyR5hQQwH4-`,nsObj={Tab:d,Selected:e};'
            'var plain={foo:`bar`,baz:`qux`};'
        )
        hashed = {"mORFK1ZCuIg-", "_8VNLBL23-Uw-", "ClGEWqq4TSI-", "PCyR5hQQwH4-"}
        extracted = vite_css.extract_vite_js_modules([src], hashed)
        self.assertIn(
            {"narrowWidth": "500px", "duration-app-launch": "800ms", "Dialog": "mORFK1ZCuIg-", "Active": "_8VNLBL23-Uw-"},
            extracted,
        )
        self.assertIn({"Tab": "ClGEWqq4TSI-", "Selected": "PCyR5hQQwH4-"}, extracted)
        self.assertEqual(len(extracted), 2)

    def test_decodes_js_escapes_in_backtick_and_quoted_literals(self):
        src = r'var x=`mORFK1ZCuIg-`,y=`\x5f8VNLBL23-Uw-`,o={"T\xF6r":x,Alt:y,Font:`\"Motiva Sans\", sans-serif`};'
        hashed = {"mORFK1ZCuIg-", "_8VNLBL23-Uw-"}
        extracted = vite_css.extract_vite_js_modules([src], hashed)
        self.assertEqual(
            extracted,
            [{"Tör": "mORFK1ZCuIg-", "Alt": "_8VNLBL23-Uw-", "Font": '"Motiva Sans", sans-serif'}],
        )

    def test_rejects_jsx_props_objects_with_class_hashes(self):
        src = (
            'var h=`mORFK1ZCuIg-`,empty=``,loc=`#Login_NoSteamAccount`;'
            'jsx(`div`,{className:h,title:loc,children:empty});'
            'jsx(`div`,{radius:`sm`,background:`dull-8`,className:h});'
        )
        self.assertEqual(vite_css.extract_vite_js_modules([src], {"mORFK1ZCuIg-"}), [])


class CssFingerprintTest(unittest.TestCase):
    def test_webpack_and_lightningcss_normalize_to_identical_hashes(self):
        webpack_css = {
            "sp.css": (
                "/* comment */"
                "@keyframes _oldKf{from{opacity:0px}to{opacity:1}}"
                "._oldA::before{background-color:rgba(0,0,0,.5);color:hsla(0,0%,100%,.15);"
                "transition:color 200ms ease;margin-left:8px;margin-right:-8px;border-left:1px solid #000000;"
                "top:0px;right:0px;bottom:0px;left:0px;font-weight:normal;"
                "background:radial-gradient(ellipse 80px 80px at 60px 12px, #59bf40 0%, #236c39 70%);"
                "width:calc(var(--w)*-1);font-family:\"Motiva Sans\",sans-serif;animation:_oldKf 0.5s}"
            )
        }
        lightning_css = {
            "chunk~1.css": (
                "@keyframes newKf123456-{0%{opacity:0}100%{opacity:1}}"
                ".newClass123-:before{animation:newKf123456- .5s;font-family:Motiva Sans,sans-serif;"
                "width:calc(var(--w) * -1);background:radial-gradient(80px 80px at 60px 12px,#59bf40 0%,#236c39 70%);"
                "font-weight:400;inset:0;border-inline-start:1px solid #000;margin-inline:8px -8px;"
                "transition:color .2s;color:#ffffff26;background-color:#00000080}"
            )
        }
        fp_old = vite_css.build_css_fingerprint(webpack_css, {"_oldA"}, {"_oldKf"}, version="100", bundler="webpack")
        fp_new = vite_css.build_css_fingerprint(
            lightning_css, {"newClass123-"}, {"newKf123456-"}, version="200", bundler="vite"
        )
        self.assertEqual(len(fp_old["rules"]), 1)
        self.assertEqual(len(fp_new["rules"]), 1)
        # Full hash and loose hash both match across Webpack and LightningCSS.
        self.assertEqual(fp_old["rules"][0][0], fp_new["rules"][0][0])
        self.assertEqual(fp_old["rules"][0][1], fp_new["rules"][0][1])
        self.assertEqual(fp_old["keyframes"]["_oldKf"], fp_new["keyframes"]["newKf123456-"])

    def test_saved_fingerprint_contains_no_raw_css_and_is_byte_deterministic(self):
        css = {"sp.css": "._secretClass{background-color:#123456;content:'unique-valve-token';border-radius:19px}"}
        fp = vite_css.build_css_fingerprint(css, {"_secretClass"}, set(), version="100", bundler="webpack")
        with tempfile.TemporaryDirectory() as tmp:
            p1, p2 = Path(tmp) / "a.json.gz", Path(tmp) / "b.json.gz"
            vite_css.save_fingerprint(p1, fp)
            vite_css.save_fingerprint(p2, fp)
            self.assertEqual(p1.read_bytes(), p2.read_bytes())
            raw = gzip.decompress(p1.read_bytes()).decode("utf-8")
            self.assertNotIn("#123456", raw)
            self.assertNotIn("unique-valve-token", raw)
            self.assertNotIn("border-radius", raw)
            self.assertEqual(vite_css.load_fingerprint(p1), fp)


class MatchViteExportRunsTest(unittest.TestCase):
    def match(self, old, current, js, *, other=None):
        old_css = {"a.css": ".Head,.Tail,.A,.B,.C,.D,.E,.F,.G,.Inline{color:red}@keyframes Spin{to{opacity:1}}"}
        new_css = {"a.css": ".newClass001-,.newClass002-,.newClass003-,.newClass004-,.Literal{display:block}"
                            ".newClass001- .newClass005-{display:grid}"}
        old_fp = vite_css.build_css_fingerprint(old_css, *vite_css.css_symbols(old_css), version="1", bundler="webpack")
        new_fp = vite_css.build_css_fingerprint(new_css, *vite_css.css_symbols(new_css), version="2", bundler="vite")
        return vite_css.match_vite_export_runs({"1": old}, old_fp, {"1": current, "2": other or {}}, new_fp, [js])

    def test_identical_constants_anchor_a_class_without_named_exports(self):
        old = {"Width": "168px", "Search": "A", "Padding": "12px"}
        js = r"""let w="168px", s=`newClass002-`, p='\x312px';"""
        self.assertEqual(self.match(old, {}, js), {("1", "Search"): "newClass002-"})

    def test_declaration_edges_bound_leading_and_trailing_slots(self):
        old = {"Duration": "800ms", "Library": "A", "Head": "Head", "Tail": "Tail", "Last": "B"}
        current = {"Head": "newClass002-", "Tail": "newClass003-"}
        js = "const a=`newClass001-`,b=`newClass002-`,c=`newClass003-`,d=`newClass004-`;"
        self.assertEqual(self.match(old, current, js), {("1", "Library"): "newClass001-", ("1", "Last"): "newClass004-"})
        # A nonliteral initializer is not proof of either end of the module.
        self.assertEqual(self.match(old, current, js.replace("const ", "const x=f(),").replace(";", ",y=f();")), {})

    def test_two_adjacent_classes_skip_inlined_matches_and_keyframe_only_names(self):
        old = {"Head": "Head", "Images": "A", "Inline": "Inline", "Background": "B", "Animation": "Spin", "Tail": "Tail"}
        current = {"Head": "newClass001-", "Tail": "newClass004-", "Inline": "otherClass1-"}
        js = "var x=f(),a=`newClass001-`,b=`newClass002-`,c=`newClass003-`,d=`newClass004-`,y=g();"
        self.assertEqual(self.match(old, current, js), {("1", "Images"): "newClass002-", ("1", "Background"): "newClass003-"})

    def test_seven_possible_classes_for_two_slots_are_ambiguous(self):
        old = {name: name for name in ("Head", "A", "B", "C", "D", "E", "F", "G", "Tail")}
        current = {"Head": "newClass001-", "Tail": "newClass004-"}
        js = "var a=`newClass001-`,b=`newClass002-`,c=`newClass003-`,d=`newClass004-`;"
        self.assertEqual(self.match(old, current, js), {})

    def test_disordered_split_or_duplicate_anchors_invalidate_the_module(self):
        old = {"Head": "Head", "Missing": "A", "Tail": "Tail", "Last": "B"}
        current = {"Head": "newClass001-", "Tail": "newClass003-", "Last": "newClass004-"}
        for js in (
            "var d=`newClass004-`,a=`newClass001-`,b=`newClass002-`,c=`newClass003-`;",
            "var a=`newClass001-`,b=`newClass002-`,c=`newClass003-`;let d=`newClass004-`;",
            "var a=`newClass001-`,b=`newClass002-`,x=f(),c=`newClass003-`,d=`newClass004-`;",
            "var a=`newClass001-`,b=`newClass002-`,c=`newClass003-`,d=`newClass004-`;var x=`newClass001-`;",
            "a=`newClass001-`,b=`newClass002-`,c=`newClass003-`,d=`newClass004-`;",
        ):
            with self.subTest(js=js):
                self.assertEqual(self.match(old, current, js), {})

    def test_rejects_used_repeated_or_non_css_slots_and_keeps_existing_bindings(self):
        old = {"Head": "Head", "Missing": "A", "Tail": "Tail"}
        current = {"Head": "newClass001-", "Tail": "newClass003-"}
        js = "var a=`newClass001-`,b=`newClass002-`,c=`newClass003-`;"
        self.assertEqual(self.match(old, current, js, other={"Taken": "newClass002-"}), {})
        self.assertEqual(self.match(old, {**current, "Missing": "newClass004-"}, js), {})
        self.assertEqual(self.match(old, current, js + "const x=`newClass002-`;"), {})
        # A new child selector cannot replace an old standalone class by position alone.
        for invalid in ("Literal", "notInCss001-", "newClass005-"):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.match(old, current, js.replace("newClass002-", invalid)), {})


class MatchViteModulesTest(unittest.TestCase):
    def match_rules(self, old, new):
        def fingerprint(text, bundler):
            css = {"chunk.css": text}
            classes, frames = vite_css.css_symbols(css)
            return vite_css.build_css_fingerprint(css, classes, frames, version="1", bundler=bundler)

        old_fp = fingerprint(old, "webpack")
        new_fp = fingerprint(new, "vite")
        module = {name: name for _, _, names in old_fp["rules"] for name in names}
        # Rolldown kept the hashes as bare bindings, not a named CSS module.
        js = vite_css.extract_vite_js_modules(["var a=`newClass001-`,b=`newClass002-`;"], {"newClass001-", "newClass002-"})
        modules, _ = vite_css.match_vite_modules({"1": module}, old_fp, new_fp, js)
        return modules["1"]

    def test_tied_compound_selectors_follow_the_same_anchored_run(self):
        old = ".Event{width:17px}.Event.A,.Event.B{opacity:1}.Tail{height:12px}"
        new = ".Root{width:17px}.Root.newClass001-,.Root.newClass002-{opacity:1}.End{height:12px}"
        self.assertEqual(self.match_rules(old, new), {
            "Event": "Root", "A": "newClass001-", "B": "newClass002-", "Tail": "End",
        })
        # An insertion, or a different order on the second use, invalidates the correspondence.
        for before, after in (
            (old, new.replace(".Root.newClass002-", ".Root.Added,.Root.newClass002-")),
            (old.replace(".Tail", ".Event.A:hover,.Event.B:hover{color:red}.Tail"),
             new.replace(".End", ".Root.newClass002-:hover,.Root.newClass001-:hover{color:red}.End")),
        ):
            with self.subTest(after=after):
                self.assertEqual(self.match_rules(before, after), {"Event": "Root", "Tail": "End"})

    def test_partly_rewritten_rule_and_ambiguous_shorthand_between_anchors(self):
        old = (".Head{width:7px}.Images .Art{animation:fade 25s;animation-iteration-count:2}"
               ".Images .Art:hover{animation:none}.List{padding:8px 20px 60px 20px;gap:8px}.Tail{height:9px}")
        new = (".Start{width:7px}.Photos .Bg{animation:25s 2 fade}"
               ".Photos .Bg:hover{animation:none}.Rows{padding:8px 20px 60px;gap:8px}.End{height:9px}"
               ".Decoy{padding:9px;gap:4px}")
        result = self.match_rules(old, new)
        self.assertEqual((result["Images"], result["Art"], result["List"]), ("Photos", "Bg", "Rows"))

    def test_physical_and_logical_insets_match_without_changing_primary_hashes(self):
        old = (".Head{width:7px}.Group{top:0;right:0;bottom:0;left:0;position:absolute}"
               ".Focus{left:0;pointer-events:none}.Tail{height:9px}")
        new = (".Start{width:7px}.Box{top:0;inset-inline-end:0;bottom:0;inset-inline-start:0;position:absolute}"
               ".Ring{inset-inline-start:0;pointer-events:none}.End{height:9px}")
        self.assertEqual(self.match_rules(old, new), {"Head": "Start", "Group": "Box", "Focus": "Ring", "Tail": "End"})

    def test_split_property_goes_to_the_substantial_child_not_the_new_sibling(self):
        old = ".Root .Bar{background-color:red;display:flex;height:28px;align-items:center}"
        new = ".Root .Tint{background-color:blue}.Root .Row{height:28px;align-items:center;display:flex}"
        self.assertEqual(self.match_rules(old, new), {"Root": "Root", "Bar": "Row"})
        self.assertEqual(self.match_rules(old, new.replace("background-color", "color")), {"Root": "Root"})

    def test_matches_via_js_anchors_keyframes_exact_cooccurrence_and_loose_neighborhood(self):
        old_mods = {
            "100": {
                "duration-app-launch": "800ms",
                "Root": "_oldRoot",
                "Child": "_oldChild",
                "Edited": "_oldEdited",
                "Removed": "_oldRemoved",
                "Spin": "_oldSpin",
            },
            "200": {
                "Panel": "_oldPanel",
                "Header": "_oldHeader",
                "Title": "_oldTitle",
                "Body": "_oldBody",
                "Footer": "_oldFooter",
            },
        }
        old_css = {
            "sp.css": (
                "@keyframes _oldSpin{0%{transform:rotate(0deg)}100%{transform:rotate(360deg)}}"
                "._oldRoot{display:flex;width:317px;height:41px;animation:_oldSpin 1s}"
                "._oldRoot ._oldChild{color:#fff}"
                "._oldEdited{padding:11px;letter-spacing:3px;border-radius:7px}"
                "._oldRemoved{opacity:0.42;z-index:99}"
                # Duplicate copy of ._oldChild rule elsewhere to prove co-occurrence disambiguates it
                "._unrelated{color:#fff}"
            )
        }
        new_css = {
            "chunk~1.css": (
                "@keyframes newSpin1234-{0%{transform:rotate(0)}100%{transform:rotate(360deg)}}"
                ".newRoot1234-{height:41px;width:317px;display:flex;animation:newSpin1234- 1s}"
                ".newRoot1234- .newChild123-{color:#fff}"
                # Value tweaked (11px -> 14px) so full hash differs, but keys-only hash matches in neighborhood!
                ".newEdited12-{padding:14px;letter-spacing:3px;border-radius:7px}"
                ".otherUnrel1-{color:#fff}"
            )
        }
        # Module 200 survives in JS (anchors all 5 properties directly even with no CSS rules in this fixture)
        new_js_modules = [
            {
                "Panel": "newPanel123-",
                "Header": "newHeader12-",
                "Title": "newTitle123-",
                "Body": "newBody1234-",
                "Footer": "newFooter12-",
            },
            # Brand-new JS module not in old_mods
            {
                "BrandNewA": "brandNewAAA-",
                "BrandNewB": "brandNewBBB-",
                "BrandNewC": "brandNewCCC-",
            },
        ]
        fp_old = vite_css.build_css_fingerprint(
            old_css, {"_oldRoot", "_oldChild", "_oldEdited", "_oldRemoved", "_unrelated"}, {"_oldSpin"},
            version="100", bundler="webpack",
        )
        fp_new = vite_css.build_css_fingerprint(
            new_css, {"newRoot1234-", "newChild123-", "newEdited12-", "otherUnrel1-"}, {"newSpin1234-"},
            version="200", bundler="vite",
        )

        reconstructed, stats = vite_css.match_vite_modules(old_mods, fp_old, fp_new, new_js_modules)

        self.assertEqual(
            reconstructed["100"],
            {
                "duration-app-launch": "800ms",
                "Root": "newRoot1234-",
                "Child": "newChild123-",
                "Edited": "newEdited12-",
                "Spin": "newSpin1234-",
            },
        )
        self.assertNotIn("Removed", reconstructed["100"])
        self.assertEqual(reconstructed["200"], new_js_modules[0])
        # Brand-new JS module receives a deterministic synthetic ID
        new_ids = [mid for mid in reconstructed if mid not in ("100", "200")]
        self.assertEqual(len(new_ids), 1)
        self.assertTrue(new_ids[0].startswith("vite_"))
        self.assertEqual(reconstructed[new_ids[0]], new_js_modules[1])
        self.assertGreaterEqual(stats["matched_symbols"], 9)

    def test_vite_to_vite_identity_pass_preserves_unchanged_hashes(self):
        old_mods = {"100": {"Button": "keepSame123-", "Changed": "oldHash1234-"}}
        old_css = {"a.css": ".keepSame123-{color:#111}.oldHash1234-{padding:13px;margin:7px}"}
        # Suppose keepSame123-'s CSS changed drastically, yet its hash stayed identical; Changed got a new hash.
        new_css = {"a.css": ".keepSame123-{display:grid;gap:9px}.newHash1234-{margin:7px;padding:13px}"}
        fp_old = vite_css.build_css_fingerprint(
            old_css, {"keepSame123-", "oldHash1234-"}, set(), version="200", bundler="vite"
        )
        fp_new = vite_css.build_css_fingerprint(
            new_css, {"keepSame123-", "newHash1234-"}, set(), version="300", bundler="vite"
        )

        reconstructed, _ = vite_css.match_vite_modules(old_mods, fp_old, fp_new, [])
        self.assertEqual(reconstructed["100"], {"Button": "keepSame123-", "Changed": "newHash1234-"})

    def test_ambiguous_classes_without_context_are_omitted_not_guessed(self):
        old_mods = {"1": {"A": "_oldA"}, "2": {"B": "_oldB"}}
        old_css = {"a.css": "._oldA{color:red}._oldB{color:red}"}
        new_css = {"a.css": ".newClass001-{color:red}.newClass002-{color:red}"}
        fp_old = vite_css.build_css_fingerprint(old_css, {"_oldA", "_oldB"}, set(), version="100", bundler="webpack")
        fp_new = vite_css.build_css_fingerprint(
            new_css, {"newClass001-", "newClass002-"}, set(), version="200", bundler="vite"
        )
        reconstructed, _ = vite_css.match_vite_modules(old_mods, fp_old, fp_new, [])
        self.assertEqual(reconstructed, {})

    def test_csstransition_wrappers_are_not_added_as_synthetic_modules(self):
        old_mods = {"1": {"Root": "_oldRoot"}}
        fp_old = vite_css.build_css_fingerprint({"a.css": "._oldRoot{width:19px}"}, {"_oldRoot"}, set(), version="1", bundler="webpack")
        fp_new = vite_css.build_css_fingerprint({"a.css": ".newRoot1234-{width:19px}"}, {"newRoot1234-"}, set(), version="2", bundler="vite")
        transition_obj = {"enter": "trEnter1234-", "enterActive": "trActv12345-", "exit": "trExit12345-"}
        reconstructed, stats = vite_css.match_vite_modules(old_mods, fp_old, fp_new, [transition_obj])
        self.assertEqual(list(reconstructed), ["1"])
        self.assertEqual(stats["new_js_modules"], 0)


class ExportRunComplexInitTest(unittest.TestCase):
    def match(self, old, current, js, *, other=None):
        old_css = {"a.css": ".Head,.Tail,.A,.B,.C,.D,.E,.F,.G,.Inline{color:red}@keyframes Spin{to{opacity:1}}"}
        new_css = {"a.css": ".newClass001-,.newClass002-,.newClass003-,.newClass004-,.Literal{display:block}"
                            ".newClass001- .newClass005-{display:grid}"}
        old_fp = vite_css.build_css_fingerprint(old_css, *vite_css.css_symbols(old_css), version="1", bundler="webpack")
        new_fp = vite_css.build_css_fingerprint(new_css, *vite_css.css_symbols(new_css), version="2", bundler="vite")
        return vite_css.match_vite_export_runs({"1": old}, old_fp, {"1": current, "2": other or {}}, new_fp, [js])

    def test_skips_balanced_complex_initializers_and_resumes_run(self):
        cases = (
            "const a=Object.freeze({x:1}), b=`newClass001-`;",
            "const a=(0,y.z)(1,2), b=`newClass001-`;",
            "const a=[1,{x:2}], b=`newClass001-`;",
            "const a=e=>{var x=1,y=2;return x}, b=`newClass001-`;",
            "const a=`x${a,b}y`, b=`newClass001-`;",
            'const a=foo("x,y;z"), b=`newClass001-`;',
            "const a=/[,;]/.test(x), b=`newClass001-`;",
        )
        for js in cases:
            with self.subTest(js=js):
                self.assertEqual(list(vite_css._export_runs([js])), [(["newClass001-"], False, True)])

    def test_complex_initializer_after_run_keeps_trailing_bound_closed(self):
        js = "const a=Object.freeze({x:1}), b=`newClass001-`, c=(0,y.z)(1,2);"
        self.assertEqual(list(vite_css._export_runs([js])), [(["newClass001-"], False, False)])

    def test_nested_declarations_and_unbalanced_input_stop_safely(self):
        js = "const a=function(){var x=1,y=2;return x+y}, b=`newClass001-`;"
        self.assertEqual(list(vite_css._export_runs([js])), [(["newClass001-"], False, True)])
        for bad in (
            "var a=foo(1, b=`newClass001-`;",
            "var a={b:1, c=`newClass001-`;",
            "var a=[1,b=`newClass001-`;",
            "var a=`x${b,c=`;",
            'var a="unterminated, b=`newClass001-`;',
        ):
            with self.subTest(bad=bad):
                self.assertEqual(list(vite_css._export_runs([bad])), [])

    def test_export_order_fill_after_a_complex_initializer(self):
        old = {"Head": "Head", "Search": "A", "Tail": "Tail"}
        current = {"Head": "newClass001-", "Tail": "newClass003-"}
        js = "var x=Object.freeze({a:1}),h=`newClass001-`,s=`newClass002-`,t=`newClass003-`;"
        self.assertEqual(self.match(old, current, js), {("1", "Search"): "newClass002-"})


if __name__ == "__main__":
    unittest.main()
