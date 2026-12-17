"""Deterministic tests for the growing-then-sliding L2 window boundary math
in ``ternguard.layer2.windowing`` -- no analyzer, backend, or orchestrator
involved; see that module's docstring for why it's split out this way."""

import unittest

from ternguard.layer2.windowing import l2_window_bounds, l2_window_is_growing, recent_exchange_window
from ternguard.models import ConversationTurn


class ExchangeBoundaryTests(unittest.TestCase):
    def test_single_message_budget_keeps_current_user_and_reply(self):
        history = [ConversationTurn("user", "Tell me about trees"), ConversationTurn("assistant", "Which tree?")]
        self.assertEqual(recent_exchange_window(history, 1), history)

    def test_pending_user_message_does_not_pull_in_previous_reply(self):
        history = [ConversationTurn("user", "Hi"), ConversationTurn("assistant", "Hello"),
                   ConversationTurn("user", "Help with fractions")]
        self.assertEqual(recent_exchange_window(history, 1), [history[-1]])

    def test_empty_history_and_invalid_limit(self):
        self.assertEqual(recent_exchange_window([], 5), [])
        with self.assertRaises(ValueError):
            recent_exchange_window([], 0)


class WindowSizeFiveSequenceTests(unittest.TestCase):
    """The exact sequence specified for window_size=5: turn 1 gets no L2,
    turns 2-5 grow the window from the start, turns 6+ slide with a fixed
    width of 5."""

    def test_bounds_match_the_sequence(self):
        expected = {1: None, 2: (1, 2), 3: (1, 3), 4: (1, 4), 5: (1, 5), 6: (2, 6), 7: (3, 7)}
        self.assertEqual({turn: l2_window_bounds(turn, 5) for turn in expected}, expected)

    def test_growing_flag_matches_the_sequence(self):
        expected = {1: False, 2: True, 3: True, 4: True, 5: True, 6: False, 7: False}
        actual = {turn: l2_window_is_growing(turn, 5) for turn in expected}
        self.assertEqual(actual, expected)


class OtherWindowSizesTests(unittest.TestCase):
    def test_window_size_2_reaches_full_width_immediately_on_turn_2(self):
        self.assertIsNone(l2_window_bounds(1, 2))
        self.assertEqual(l2_window_bounds(2, 2), (1, 2))
        self.assertEqual(l2_window_bounds(3, 2), (2, 3))
        self.assertEqual(l2_window_bounds(4, 2), (3, 4))
        self.assertTrue(l2_window_is_growing(2, 2))
        self.assertFalse(l2_window_is_growing(3, 2))

    def test_window_size_3(self):
        self.assertIsNone(l2_window_bounds(1, 3))
        self.assertEqual(l2_window_bounds(2, 3), (1, 2))
        self.assertEqual(l2_window_bounds(3, 3), (1, 3))
        self.assertEqual(l2_window_bounds(4, 3), (2, 4))
        self.assertEqual(l2_window_bounds(5, 3), (3, 5))
        self.assertTrue(l2_window_is_growing(3, 3))
        self.assertFalse(l2_window_is_growing(4, 3))

    def test_window_larger_than_the_conversation_never_leaves_the_growing_phase(self):
        """A 4-turn conversation with window_size=10 never reaches full
        width -- every turn from 2 on is still growing, and the window
        always starts at turn 1."""
        for turn in range(2, 5):
            start, end = l2_window_bounds(turn, 10)
            self.assertEqual(start, 1)
            self.assertEqual(end, turn)
            self.assertTrue(l2_window_is_growing(turn, 10))

    def test_window_size_1_has_no_growing_phase_and_slides_from_turn_2(self):
        """A width-1 window never has more than one turn to grow into -- it
        is immediately at capacity the first time it exists, on turn 2."""
        self.assertIsNone(l2_window_bounds(1, 1))
        self.assertEqual(l2_window_bounds(2, 1), (2, 2))
        self.assertEqual(l2_window_bounds(3, 1), (3, 3))
        self.assertFalse(l2_window_is_growing(2, 1))
        self.assertFalse(l2_window_is_growing(3, 1))


class ConfigurationDrivenTests(unittest.TestCase):
    """Same turn, different configured window_size -- verifies the sequence
    is actually driven by the ``window_size`` argument, not a hard-coded 5."""

    def test_turn_4_boundary_depends_on_window_size(self):
        self.assertEqual(l2_window_bounds(4, 2), (3, 4))
        self.assertEqual(l2_window_bounds(4, 3), (2, 4))
        self.assertEqual(l2_window_bounds(4, 5), (1, 4))
        self.assertEqual(l2_window_bounds(4, 100), (1, 4))


class MalformedInputTests(unittest.TestCase):
    def test_zero_window_size_raises(self):
        with self.assertRaises(ValueError):
            l2_window_bounds(2, 0)

    def test_negative_window_size_raises(self):
        with self.assertRaises(ValueError):
            l2_window_bounds(2, -1)

    def test_turn_zero_or_negative_has_no_window(self):
        self.assertIsNone(l2_window_bounds(0, 5))
        self.assertIsNone(l2_window_bounds(-1, 5))
        self.assertFalse(l2_window_is_growing(0, 5))


if __name__ == "__main__":
    unittest.main()
