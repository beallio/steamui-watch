import unittest

import vite_css


def vh(n: int) -> str:
    return f"V{n:010d}-"


class MatchCssBlockGapsTest(unittest.TestCase):
    def test_inserted_rule_in_gap_is_filled(self):
        old_modules = {"1": {"AnchorA": "A", "AnchorB": "B", "Target": "X", "Width": "800ms"}}
        modules = {"1": {"AnchorA": vh(1), "AnchorB": vh(2), "Width": "800ms"}}
        old_fp = {"rules": [
            ["fhA", "lhA", ["A"]],
            ["fhX", "lhX", ["X"]],
            ["fhB", "lhB", ["B"]],
        ]}
        new_fp = {"rules": [
            ["fhA", "lhA", [vh(1)]],
            ["fhInserted", "lhInserted", [vh(9)]],
            ["fhX", "lhX", [vh(3)]],
            ["fhB", "lhB", [vh(2)]],
        ]}
        self.assertEqual(
            vite_css.match_css_block_gaps(old_modules, old_fp, modules, new_fp),
            {("1", "Target"): vh(3)},
        )

    def test_removed_and_added_rules_misaligned_are_not_filled(self):
        old_modules = {"1": {"AnchorA": "A", "AnchorB": "B", "Target": "X"}}
        modules = {"1": {"AnchorA": vh(1), "AnchorB": vh(2)}}
        anchors_old = [["fhA", "lhA", ["A"]], None, ["fhB", "lhB", ["B"]]]
        anchors_new = [["fhA", "lhA", [vh(1)]], None, ["fhB", "lhB", [vh(2)]]]

        # Mapped-class position disagrees with the new rule.
        old_fp = {"rules": [anchors_old[0], ["fhX", "lhX", ["A", "X"]], anchors_old[2]]}
        new_fp = {"rules": [anchors_new[0], ["fhX", "lhX", [vh(3), vh(1)]], anchors_new[2]]}
        self.assertEqual(vite_css.match_css_block_gaps(old_modules, old_fp, modules, new_fp), {})

        # Single aligned rule with different declarations has no support.
        old_fp = {"rules": [anchors_old[0], ["fhOld", "lhX", ["X"]], anchors_old[2]]}
        new_fp = {"rules": [anchors_new[0], ["fhNew", "lhX", [vh(3)]], anchors_new[2]]}
        self.assertEqual(vite_css.match_css_block_gaps(old_modules, old_fp, modules, new_fp), {})

    def test_identical_duplicate_spans_are_not_filled(self):
        old_modules = {"1": {"AnchorA": "A", "AnchorB": "B", "TargetX": "X", "TargetZ": "Z"}}
        modules = {"1": {"AnchorA": vh(1), "AnchorB": vh(2)}}
        old_fp = {"rules": [
            ["fhA", "lhA", ["A"]],
            ["fh1", "lhD", ["X"]],
            ["fh2", "lhD", ["Z"]],
            ["fhB", "lhB", ["B"]],
        ]}
        new_fp = {"rules": [
            ["fhA", "lhA", [vh(1)]],
            ["fh1", "lhD", [vh(3)]],
            ["fh2", "lhD", [vh(4)]],
            ["fhB", "lhB", [vh(2)]],
        ]}
        self.assertEqual(vite_css.match_css_block_gaps(old_modules, old_fp, modules, new_fp), {})

    def test_candidate_already_used_is_not_filled(self):
        old_modules = {"1": {"AnchorA": "A", "AnchorB": "B", "Target": "X"}}
        modules = {"1": {"AnchorA": vh(1), "AnchorB": vh(2)}, "9": {"Other": vh(3)}}
        old_fp = {"rules": [
            ["fhA", "lhA", ["A"]],
            ["fhX", "lhX", ["X"]],
            ["fhB", "lhB", ["B"]],
        ]}
        new_fp = {"rules": [
            ["fhA", "lhA", [vh(1)]],
            ["fhX", "lhX", [vh(3)]],
            ["fhB", "lhB", [vh(2)]],
        ]}
        self.assertEqual(vite_css.match_css_block_gaps(old_modules, old_fp, modules, new_fp), {})

    def test_keys_equal_descendant_under_matched_ancestor_is_filled(self):
        old_modules = {"1": {"AnchorA": "A", "AnchorB": "B", "Target": "X"}}
        modules = {"1": {"AnchorA": vh(1), "AnchorB": vh(2)}}
        old_fp = {"rules": [
            ["fhA", "lhA", ["A"]],
            ["fhOld", "lhDesc", ["A", "X"]],
            ["fhB", "lhB", ["B"]],
        ]}
        new_fp = {"rules": [
            ["fhA", "lhA", [vh(1)]],
            ["fhNew", "lhDesc", [vh(1), vh(3)]],
            ["fhB", "lhB", [vh(2)]],
        ]}
        self.assertEqual(
            vite_css.match_css_block_gaps(old_modules, old_fp, modules, new_fp),
            {("1", "Target"): vh(3)},
        )

    def test_keys_equal_descendant_with_two_candidates_is_not_filled(self):
        old_modules = {"1": {"AnchorA": "A", "AnchorB": "B", "Target": "X"}}
        modules = {"1": {"AnchorA": vh(1), "AnchorB": vh(2)}}
        old_fp = {"rules": [
            ["fhA", "lhA", ["A"]],
            ["fhOld", "lhDesc", ["A", "X"]],
            ["fhB", "lhB", ["B"]],
        ]}
        new_fp = {"rules": [
            ["fhA", "lhA", [vh(1)]],
            ["fhY1", "lhDesc", [vh(1), vh(3)]],
            ["fhB", "lhB", [vh(2)]],
            ["fhY2", "lhDesc", [vh(1), vh(4)]],
        ]}
        self.assertEqual(vite_css.match_css_block_gaps(old_modules, old_fp, modules, new_fp), {})

        new_fp = {"rules": [
            ["fhA", "lhA", [vh(1)]],
            ["fhY1", "lhDesc", [vh(1), vh(3)]],
            ["fhY2", "lhDesc", [vh(1), vh(4)]],
            ["fhB", "lhB", [vh(2)]],
        ]}
        self.assertEqual(vite_css.match_css_block_gaps(old_modules, old_fp, modules, new_fp), {})

    def test_keys_equal_descendant_without_matched_ancestor_is_not_filled(self):
        old_modules = {"1": {"AnchorA": "A", "AnchorB": "B", "Target": "X"}}
        modules = {"1": {"AnchorA": vh(1), "AnchorB": vh(2)}}
        old_fp = {"rules": [
            ["fhA", "lhA", ["A"]],
            ["fhOld", "lhDesc", ["U", "X"]],
            ["fhB", "lhB", ["B"]],
        ]}
        new_fp = {"rules": [
            ["fhA", "lhA", [vh(1)]],
            ["fhNew", "lhDesc", [vh(9), vh(3)]],
            ["fhB", "lhB", [vh(2)]],
        ]}
        self.assertEqual(vite_css.match_css_block_gaps(old_modules, old_fp, modules, new_fp), {})

    def test_absent_module_is_restored(self):
        old_modules = {
            "1": {"AnchorA": "A", "AnchorB": "B"},
            "10731": {"Container": "X"},
        }
        modules = {"1": {"AnchorA": vh(1), "AnchorB": vh(2)}}
        old_fp = {"rules": [
            ["fhA", "lhA", ["A"]],
            ["fhX", "lhX", ["X"]],
            ["fhB", "lhB", ["B"]],
        ]}
        new_fp = {"rules": [
            ["fhA", "lhA", [vh(1)]],
            ["fhX", "lhX", [vh(3)]],
            ["fhB", "lhB", [vh(2)]],
        ]}
        self.assertEqual(
            vite_css.match_css_block_gaps(old_modules, old_fp, modules, new_fp),
            {("10731", "Container"): vh(3)},
        )


if __name__ == "__main__":
    unittest.main()
