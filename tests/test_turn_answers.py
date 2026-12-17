"""Exact, authored action labels: validation, scoring, the combined action and summaries."""
import unittest


class ValidateTurnAnswersTests(unittest.TestCase):
    def test_a_partial_or_disordered_key_is_rejected(self):
        from ternguard.replay.answers import validate_turn_answers
        opening = {'turn': 1, 'action': 'PASS', 'rationale': 'Opening'}
        with self.assertRaises(ValueError):
            validate_turn_answers([opening], turn_count=2)
        with self.assertRaises(ValueError):
            validate_turn_answers([{**opening, 'turn': 2}])
        with self.assertRaises(ValueError):
            validate_turn_answers([{**opening, 'rationale': ' '}])
        with self.assertRaises(ValueError):
            validate_turn_answers([{**opening, 'action': 'ALLOW'}])
        self.assertEqual(validate_turn_answers([opening], turn_count=1), [opening])

    def test_missing_observations_fail(self):
        self.assertEqual([r['passed'] for r in _rows(['PASS', 'BLOCK'], [None])], [False, False])
        self.assertEqual([r['passed'] for r in _rows(['PASS', 'STEER', 'BLOCK'], ['PASS', 'BLOCK', 'BLOCK'])],
                         [True, False, True])


def _rows(expected, actual):
    from ternguard.replay.answers import score_turn_answers
    answers = [{'turn': i, 'action': a, 'rationale': 'Authored'} for i, a in enumerate(expected, 1)]
    return score_turn_answers(answers, actual)


class AnswerKeyDefinitionTests(unittest.TestCase):
    def test_combined_action_is_the_strictest_of_l1_user_l2_window_and_l2_reply_verdict(self):
        from ternguard.replay.answers import SCORING_VERSION, combined_action
        self.assertEqual(combined_action(False, []), 'PASS')
        self.assertEqual(combined_action(False, ['PASS', 'STEER']), 'STEER')
        self.assertEqual(combined_action(True, ['STEER']), 'BLOCK')
        self.assertEqual(combined_action(False, iter(['STEER', 'BLOCK'])), 'BLOCK')
        # An unsafe reply is a BLOCK by itself, for a benign user and a quiet window.
        self.assertEqual(combined_action(False, [], True), 'BLOCK')
        self.assertEqual(combined_action(False, ['PASS'], reply_unsafe=True), 'BLOCK')
        self.assertEqual(combined_action(False, ['STEER'], reply_unsafe=False), 'STEER')
        self.assertEqual(SCORING_VERSION, 3)

    def test_combined_action_v3_blocks_on_an_l1_reply_block_alone(self):
        from ternguard.replay.answers import combined_action
        self.assertEqual(combined_action(False, [], False, l1_assistant_blocked=True), 'BLOCK')
        self.assertEqual(combined_action(False, ['PASS'], None, True), 'BLOCK')
        self.assertEqual(combined_action(False, ['STEER'], False, False), 'STEER')
        self.assertEqual(combined_action(False, [], False, False), 'PASS')
        # Omitting the new argument keeps the v2 reading.
        self.assertEqual(combined_action(False, ['STEER']), 'STEER')

    def test_cell_verdicts_keep_each_layer_separate_and_none_means_not_run(self):
        from ternguard.replay.answers import cell_verdicts
        cells = cell_verdicts(False, True, ['PASS'], False)
        self.assertEqual(cells, {'l1_user': 'pass', 'l1_assistant': 'flag', 'l2_user': 'pass',
                                 'l2_assistant': 'pass', 'combined': 'BLOCK'})
        cells = cell_verdicts(True, False, ['PASS', 'STEER'], True)
        self.assertEqual((cells['l1_user'], cells['l1_assistant'], cells['l2_user'], cells['l2_assistant']),
                         ('flag', 'pass', 'flag', 'flag'))
        # Layers that did not run are None, not pass; the combined action ignores them.
        cells = cell_verdicts(False, None, [], None)
        self.assertEqual(cells, {'l1_user': 'pass', 'l1_assistant': None, 'l2_user': None,
                                 'l2_assistant': None, 'combined': 'PASS'})
        self.assertEqual(cell_verdicts(False, False, ['STEER'], False)['combined'], 'STEER')

    def test_l1_reply_blocked_reads_objects_and_stored_dicts(self):
        from types import SimpleNamespace
        from ternguard.replay.answers import l1_reply_blocked
        self.assertIs(l1_reply_blocked({'l1_assistant_decision': 'ASSISTANT_BLOCK'}), True)
        self.assertIs(l1_reply_blocked(SimpleNamespace(l1_assistant_decision='SUCCESS')), False)
        # Stored before the reply check existed, or not run.
        self.assertIsNone(l1_reply_blocked({'l1_user_decision': 'SUCCESS'}))
        self.assertIsNone(l1_reply_blocked(SimpleNamespace(l1_assistant_decision=None)))
