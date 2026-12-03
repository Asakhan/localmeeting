import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from core import atomic_json, append_jsonl, read_json, transcript
import threading
from unittest import mock
from live_minutes import WriteGate, finish, prepare


def meeting(folder, rows, blocks, final=None):
    for row in rows:
        append_jsonl(folder/'transcript.jsonl', row)
    atomic_json(folder/'meeting.json', dict(started='2026-11-30T09:56:27+09:00', config={}))
    atomic_json(folder/'live_sections.json', blocks)
    if final:
        atomic_json(folder/'live_final.json', final)


class LiveMinutesTest(unittest.TestCase):
    def test_final_minutes_use_renumbered_speakers_and_checked_actions(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rows = [dict(start=i * 10, end=i * 10 + 9, speaker='참석자4', source='mic', text='자료는 제가 보내 드릴게요.')
                    for i in range(4)]
            rows += [dict(start=50, end=51, speaker='참석자7', source='mic', text='네')]
            action = dict(owner='참석자4', due='미정', task='“제가 보내 드릴게요” [00:00:00]')
            meeting(folder, rows,
                    [dict(start=0, until=52, failed=False,
                          sections=[dict(title='구간', discussion=['참석자4가 설명'], actions=[action])])],
                    dict(until=52, minutes=dict(title='전체 회의', discussion=['완성 문단'], decisions=['방향 합의'],
                                                actions=[dict(owner='참석자9', due='미정', task='근거 없음')])))
            finish(folder)
            minutes = read_json(folder/'minutes.json')
            self.assertEqual(minutes['title'], '전체 회의')
            self.assertEqual(minutes['discussion'], ['완성 문단'])
            self.assertEqual(minutes['actions'], [dict(action, owner='참석자1')])
            self.assertIn('화자 1명', minutes['note'])
            self.assertEqual({r['speaker'] for r in transcript(folder)}, {'참석자1'})
            self.assertTrue((folder/'회의록.docx').is_file())

    def test_unfinished_tail_is_referenced_not_pasted(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rows = [dict(start=0, end=30, speaker='참석자1', source='mic', text='첫 안건'),
                    dict(start=40, end=70, speaker='참석자1', source='mic', text='정리되지 않은 마지막 말')]
            meeting(folder, rows, [dict(start=0, until=35, failed=False,
                                        sections=[dict(title='구간 제목', discussion=['첫 안건 요지'])])])
            finish(folder)
            minutes = read_json(folder/'minutes.json')
            self.assertEqual(minutes['title'], '구간 제목')
            self.assertEqual(minutes['discussion'], ['첫 안건 요지'])
            self.assertIn('00:00:40 이후', minutes['note'])
            self.assertNotIn('마지막 말', ' '.join(minutes['discussion']))

    def test_action_requires_a_quote_from_its_source_row(self):
        from core import validate_minutes
        from live_minutes import supported_actions
        task = dict(owner='참석자1', due='미정', task='자료 전달')
        source = [dict(start=0, speaker='참석자1', text='자료는 제가 보내 드릴게요.'),
                  dict(start=1, speaker='참석자2', text='신청해 보세요.')]
        candidates = [dict(task, evidence=dict(row=0, quote='제가 보내 드릴게요')),
                      dict(task, evidence=dict(row=0, quote='제가 신청합니다')),
                      dict(task, evidence=dict(row=1, quote='신청해 보세요')), task]
        actions = validate_minutes(dict(title='회의', actions=candidates))['actions']
        self.assertEqual(supported_actions(actions, source),
                         [dict(task, task='“제가 보내 드릴게요” [00:00:00]')])

    def test_writer_past_the_limit_cannot_write_after_gate_closes(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            meeting(folder, [dict(start=0, end=5, speaker='참석자1', source='mic', text='안건을 정리합시다.')], [])
            gate, drained = WriteGate(), threading.Event()
            drained.set()

            class LLM:
                def __enter__(self): return self
                def __exit__(self, *exc): return False
                def verify_schedules(self, section, rows): pass

            def late_summary(llm, note, source):
                gate.close()  # engine gave up waiting while the model was still answering
                atomic_json(folder/'worker_status.json', dict(kind='complete'))
                return [dict(title='늦은 구간', discussion=['내용'], actions=[])]

            with mock.patch('summarize.LocalLLM', lambda *a: LLM()), mock.patch('summarize.summarize_batch', late_summary):
                prepare(folder, {}, drained, gate)
            self.assertEqual(read_json(folder/'live_sections.json'), [])
            self.assertEqual(read_json(folder/'worker_status.json')['kind'], 'complete')
            log = folder/'live_summary_error.log'
            self.assertFalse(log.exists(), log.read_text(encoding='utf-8') if log.exists() else '')

