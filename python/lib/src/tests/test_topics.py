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


if __name__ == "__main__":
    unittest.main()
