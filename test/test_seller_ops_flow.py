"""Flow-domain graph validation tests."""

import unittest
from seller_ops.flows import condition_matches, validate


class FlowValidationTest(unittest.TestCase):
    """Verify branch predicates, targets, and cycles."""

    def test_condition_then_else_predicates(self):
        case = {"message_bodies": ["shipping sample"], "product_ids": ["p1"]}
        config = {
            "when": {
                "keywords": ["shipping"],
                "country": "KR",
                "product_id": "p1",
                "field_present": ["country"],
                "field_absent": ["phone"],
            }
        }
        self.assertTrue(condition_matches(config, case, {"country": "KR"}))
        self.assertFalse(condition_matches(config, case, {"country": "US"}))

    def test_missing_target_and_cycle(self):
        missing = {
            "steps": [{"id": "a", "kind": "condition", "config": {"then": "missing"}}]
        }
        self.assertFalse(validate(missing)["valid"])
        cycle = {
            "steps": [
                {"id": "a", "kind": "condition", "config": {"then": "b"}},
                {"id": "b", "kind": "condition", "config": {"then": "a"}},
            ]
        }
        self.assertFalse(validate(cycle)["valid"])
