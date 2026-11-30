import json
import unittest
from summarize import LocalLLM


class FakeLLM(LocalLLM):
    def __init__(self, reply):
        self.reply = reply
    def tokens(self, text):
        return 1
    def request(self, path, payload=None, timeout=300):
        return dict(choices=[dict(finish_reason='stop', message=dict(content=json.dumps(self.reply, ensure_ascii=False)))])


class ReviewGuardTest(unittest.TestCase):
    minutes = dict(discussion=[], actions=[], suggestions=['교육 제안'], decisions=['롯데 공동 제안'], unresolved=['일정'])

    def test_appended_lists_are_rejected_and_minutes_kept(self):
        minutes = dict(self.minutes)
        bad = dict(suggestions=['교육 제안', '롯데 공동 제안', '일정'], decisions=['롯데 공동 제안'], unresolved=['일정'])
        with self.assertRaises(ValueError):
            FakeLLM(bad).review_classification(minutes)
        self.assertEqual(minutes, self.minutes)

    def test_moving_an_item_is_applied(self):
        minutes = dict(self.minutes)
        good = dict(suggestions=[], decisions=['롯데 공동 제안', '교육 제안'], unresolved=['일정'])
        FakeLLM(good).review_classification(minutes)
        self.assertEqual(minutes['decisions'], ['롯데 공동 제안', '교육 제안'])
