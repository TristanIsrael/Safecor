"""Unit tests for the Topics topic-name helpers.

Copyright (c) 2024-2026, Tristan Israël
Safecor Licence — see python/lib/LICENCE.md

.. author:: Tristan Israël
"""

import unittest

from safecor import Topics


class TestComponentStateTopic(unittest.TestCase):
    """The dedicated retained per-component state topic."""

    def test_lowercases_the_component_id(self):
        # The topic segment is the component id lowercased (naming frozen).
        self.assertEqual(
            Topics.component_state_topic("ClamAV"), "system/components/clamav/state"
        )
        self.assertEqual(
            Topics.component_state_topic("ESET"), "system/components/eset/state"
        )

    def test_keeps_lowercase_ids(self):
        self.assertEqual(
            Topics.component_state_topic("safecor_direct_mount"),
            "system/components/safecor_direct_mount/state",
        )

    def test_distinct_components_get_distinct_topics(self):
        self.assertNotEqual(
            Topics.component_state_topic("ClamAV"),
            Topics.component_state_topic("ESET"),
        )

    def test_group_topic_is_the_parent(self):
        # The COMPONENTS group is the parent of every component state topic
        # (a wildcard subscription on COMPONENTS/# collects them all).
        self.assertTrue(
            Topics.component_state_topic("ClamAV").startswith(f"{Topics.COMPONENTS}/")
        )

    def test_accepts_valid_ids(self):
        # Lowercase letters, digits, underscore and hyphen are accepted.
        self.assertEqual(
            Topics.component_state_topic("my-comp_1"),
            "system/components/my-comp_1/state",
        )

    def test_rejects_invalid_ids(self):
        # Wildcards, hierarchy separator, spaces, dots and empty strings
        # cannot be topic segments: fail fast (programming error).
        for bad in ("a+b", "a/b", "a#b", "a b", "a.b", "", "+", "#", "a$b"):
            with self.subTest(component_id=bad):
                with self.assertRaises(ValueError):
                    Topics.component_state_topic(bad)

    def test_case_variants_share_the_same_topic(self):
        # Naming rule: the topic segment is the id lowercased, so two ids
        # differing only by case map to the same retained slot.
        self.assertEqual(
            Topics.component_state_topic("ClamAV"),
            Topics.component_state_topic("clamav"),
        )


if __name__ == "__main__":
    unittest.main()
