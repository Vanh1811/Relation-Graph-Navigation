from __future__ import annotations

import unittest

from evaluation.cwq50_id_scorer import ExactAnswerIdError, normalize_entity_id, score_answer_ids


class ExactAnswerIdScorerTests(unittest.TestCase):
    def test_known_entity_id_spellings_normalize_without_label_matching(self):
        forms = (
            "m.alpha_1",
            "/m/alpha_1",
            "ns:m.alpha_1",
            "http://rdf.freebase.com/ns/m.alpha_1",
            "https://rdf.freebase.com/ns/m.alpha_1",
        )
        self.assertEqual({normalize_entity_id(value) for value in forms}, {"m.alpha_1"})
        self.assertEqual(normalize_entity_id(" g.beta "), "g.beta")

    def test_labels_and_unknown_uri_forms_are_rejected(self):
        for value in ("Alpha", "M.alpha", "http://example.org/m.alpha", "m.alpha/extra"):
            with self.subTest(value=value), self.assertRaises(ExactAnswerIdError):
                normalize_entity_id(value)

    def test_multi_answer_f1_uses_deduplicated_exact_sets_and_explicit_ranking(self):
        score = score_answer_ids(
            ["m.alpha", "/m/beta"],
            ["http://rdf.freebase.com/ns/m.alpha", "ns:m.alpha", "m.extra"],
            ranked_answer_ids=["m.extra", "m.alpha"],
        )
        self.assertEqual(score, {
            "exact_match": False,
            "precision": 0.5,
            "recall": 0.5,
            "f1": 0.5,
            "hits_at_1": 0.0,
        })

    def test_empty_set_contract_and_unavailable_hits_at_one(self):
        self.assertEqual(
            score_answer_ids([], []),
            {"exact_match": True, "precision": 1.0, "recall": 1.0, "f1": 1.0, "hits_at_1": None},
        )
        self.assertEqual(
            score_answer_ids([], ["m.alpha"], ranked_answer_ids=["m.alpha"]),
            {"exact_match": False, "precision": 0.0, "recall": 0.0, "f1": 0.0, "hits_at_1": None},
        )
        self.assertEqual(score_answer_ids(["m.alpha"], [], ranked_answer_ids=[])["hits_at_1"], 0.0)
        self.assertEqual(score_answer_ids(["m.alpha"], ["m.alpha"], ranked_answer_ids=["m.alpha"])["hits_at_1"], 1.0)


if __name__ == "__main__":
    unittest.main()
