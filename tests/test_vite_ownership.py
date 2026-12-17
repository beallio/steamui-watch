import unittest

import vite_css


def h(n: int) -> str:
    return f"{n:011d}-"


def fp(*selectors):
    rules = [[str(i), str(i), list(sel)] for i, sel in enumerate(selectors)]
    return {"rules": rules}


class OwnershipCorrectionTest(unittest.TestCase):
    def test_reciprocal_swap_is_corrected(self):
        h1, h2 = h(1), h(2)
        m_support = [h(11), h(12), h(13)]
        n_support = [h(21), h(22), h(23)]
        modules = {
            "M": {"p": h1, "a": m_support[0], "b": m_support[1], "c": m_support[2]},
            "N": {"p": h2, "a": n_support[0], "b": n_support[1], "c": n_support[2]},
        }
        rules = [[h1, *n_support]] * 5 + [[h2, *m_support]] * 5
        changes = vite_css.correct_block_ownership(modules, fp(*rules))
        self.assertEqual(modules["M"]["p"], h2)
        self.assertEqual(modules["N"]["p"], h1)
        self.assertEqual(changes, [
            ("M", "p", h1, h2),
            ("N", "p", h2, h1),
        ])

    def test_move_to_free_slot_moves_and_deletes(self):
        h1 = h(1)
        n_support = [h(21), h(22), h(23)]
        for old in (None, "legacy-hash"):
            with self.subTest(old=old):
                n_props = {f"s{i}": value for i, value in enumerate(n_support, 1)}
                if old is not None:
                    n_props["p"] = old
                modules = {
                    "M": {"p": h1},
                    "N": n_props,
                }
                rules = [[h1, *n_support]] * 5
                changes = vite_css.correct_block_ownership(modules, fp(*rules))
                self.assertNotIn("p", modules["M"])
                self.assertEqual(modules["N"]["p"], h1)
                self.assertEqual(changes, [
                    ("M", "p", h1, None),
                    ("N", "p", old or "", h1),
                ])

    def test_minority_conflict_below_threshold_is_unchanged(self):
        h1 = h(1)
        m_peer = h(11)
        n_support = [h(21), h(22), h(23)]
        # 15 votes for N, 2 for M: N share is below 0.9.
        modules = {
            "M": {"p": h1, "a": m_peer},
            "N": {f"s{i}": v for i, v in enumerate(n_support, 1)},
        }
        rules = [[h1, *n_support]] * 5 + [[h1, m_peer]] * 2
        self.assertEqual(vite_css.correct_block_ownership(modules, fp(*rules)), [])
        self.assertEqual(modules["M"]["p"], h1)
        self.assertNotIn("p", modules["N"])

        # 9 votes total: below min_votes=10 even with 100% share.
        modules = {
            "M": {"p": h1},
            "N": {f"s{i}": v for i, v in enumerate(n_support, 1)},
        }
        rules = [[h1, *n_support]] * 3
        self.assertEqual(vite_css.correct_block_ownership(modules, fp(*rules)), [])
        self.assertEqual(modules["M"]["p"], h1)

    def test_occupied_target_with_correct_owner_is_unchanged(self):
        h1, h2 = h(1), h(2)
        n_support = [h(21), h(22), h(23)]
        modules = {
            "M": {"p": h1},
            "N": {"p": h2, "a": n_support[0], "b": n_support[1], "c": n_support[2]},
        }
        rules = [[h1, *n_support]] * 5 + [[h2, *n_support]] * 5
        self.assertEqual(vite_css.correct_block_ownership(modules, fp(*rules)), [])
        self.assertEqual(modules["M"]["p"], h1)
        self.assertEqual(modules["N"]["p"], h2)

    def test_conflicting_corrections_are_skipped(self):
        h1, h2 = h(1), h(2)
        n_support = [h(21), h(22), h(23)]
        modules = {
            "M1": {"p": h1},
            "M2": {"p": h2},
            "N": {f"s{i}": v for i, v in enumerate(n_support, 1)},
        }
        rules = [[h1, *n_support]] * 5 + [[h2, *n_support]] * 5
        self.assertEqual(vite_css.correct_block_ownership(modules, fp(*rules)), [])
        self.assertEqual(modules["M1"]["p"], h1)
        self.assertEqual(modules["M2"]["p"], h2)
        self.assertNotIn("p", modules["N"])

    def test_ancestor_move_after_parent_swap_in_second_round(self):
        h1, h2, child = h(1), h(2), h(3)
        m_support = [h(11), h(12), h(13)]
        n_support = [h(21), h(22), h(23)]
        modules = {
            "M": {"p": h1, "child": child, "a": m_support[0], "b": m_support[1], "c": m_support[2]},
            "N": {"p": h2, "a": n_support[0], "b": n_support[1], "c": n_support[2]},
        }
        rules = [[h1, *n_support]] * 5 + [[h2, *m_support]] * 5 + [[h1, child]]
        changes = vite_css.correct_block_ownership(modules, fp(*rules))
        self.assertEqual(modules["M"]["p"], h2)
        self.assertEqual(modules["N"]["p"], h1)
        self.assertNotIn("child", modules["M"])
        self.assertEqual(modules["N"]["child"], child)
        self.assertEqual(changes, [
            ("M", "p", h1, h2),
            ("N", "p", h2, h1),
            ("M", "child", child, None),
            ("N", "child", "", child),
        ])

    def test_block_window_reciprocal_swap(self):
        x, y = h(1), h(2)
        m_support = [h(11), h(12)]
        n_support = [h(21), h(22)]
        modules = {
            "M": {"p": x, "a": m_support[0], "b": m_support[1]},
            "N": {"p": y, "a": n_support[0], "b": n_support[1]},
        }
        n_block = [[n_support[0], n_support[1]]] * 3
        m_block = [[m_support[0], m_support[1]]] * 3
        rules = [*n_block, [x], *n_block, *m_block, [y], *m_block]
        changes = vite_css.correct_block_ownership(modules, fp(*rules))
        self.assertEqual(modules["M"]["p"], y)
        self.assertEqual(modules["N"]["p"], x)
        self.assertEqual(changes, [
            ("M", "p", x, y),
            ("N", "p", y, x),
        ])

    def test_interleaved_module_block_is_unchanged(self):
        h1 = h(1)
        m_support = [h(11), h(12)]
        n_support = [h(21), h(22)]
        modules = {
            "M": {"p": h1, "a": m_support[0], "b": m_support[1]},
            "N": {"a": n_support[0], "b": n_support[1]},
        }
        rules = [
            [*m_support],
            [*n_support],
            [*m_support],
            [*n_support],
            [h1],
            [*m_support],
            [*n_support],
            [*m_support],
            [*n_support],
        ]
        self.assertEqual(vite_css.correct_block_ownership(modules, fp(*rules)), [])
        self.assertEqual(modules["M"]["p"], h1)
        self.assertNotIn("p", modules["N"])


if __name__ == "__main__":
    unittest.main()
