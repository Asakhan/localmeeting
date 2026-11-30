import unittest
from speech_quality import drop_echo, merge_minor_speakers


def row(start, speaker, text, source, length=4):
    return dict(start=start, end=start + length, speaker=speaker, text=text, source=source)


class EchoTest(unittest.TestCase):
    def test_loudspeaker_echo_is_removed_and_echo_voice_gaps_go_to_remote(self):
        remote = ['교육은 부서에서 만들기가 쉬운데', '도입은 생각보다 되기 어렵거든요', '프로세스를 건드리기 때문에',
                  '교육도 한번 생각해 보시죠', '고객을 먼저 찾아야 됩니다', '돈을 받아야 진지하게 씁니다']
        rows = []
        for i, text in enumerate(remote):
            rows.append(row(i * 10, '참석자2', text, 'system'))
            rows.append(row(i * 10 + .3, '참석자5', text.replace('는', '은'), 'mic'))
        rows.append(row(70, '참석자5', '시스템 전사에서 빠진 원격 발언입니다', 'mic'))
        rows.append(row(80, '참석자4', '저는 POC부터 하겠습니다', 'mic'))
        rows.append(row(90.5, '참석자4', '맞습니다 좋네요', 'mic', 1))
        rows.append(row(90, '참석자2', '그러면 다음 주에 다시 보시죠', 'system'))
        rows.sort(key=lambda r: r['start'])
        result = drop_echo(rows)
        self.assertFalse(any(r['speaker'] == '참석자5' for r in result))
        self.assertIn(dict(rows[-4], speaker='참석자2'), result)
        self.assertEqual([r['text'] for r in result if r['speaker'] == '참석자4'],
                         ['저는 POC부터 하겠습니다', '맞습니다 좋네요'])
        self.assertEqual(sum(r['source'] == 'system' for r in result), 7)

    def test_without_system_audio_nothing_changes(self):
        rows = [row(0, '참석자1', '안녕하세요', 'mic')]
        self.assertIs(drop_echo(rows), rows)


class MergeSpeakersTest(unittest.TestCase):
    def test_fragments_join_the_nearest_real_speaker_of_their_source(self):
        rows = [row(0, '참석자1', '어', 'mic', .5), row(1, '참석자4', '설명', 'mic', 60),
                row(62, '참석자2', '질문', 'system', 60), row(123, '참석자3', '음음', 'system', 1),
                row(125, '겹침 발화', '네', 'mic', .5), row(130, '참석자4', '답변', 'mic', 40)]
        result, mapping = merge_minor_speakers(rows)
        self.assertEqual([r['speaker'] for r in result], ['참석자1', '참석자1', '참석자2', '참석자2', '참석자1', '참석자1'])
        self.assertEqual(mapping, {'참석자1': '참석자1', '참석자4': '참석자1', '참석자2': '참석자2', '참석자3': '참석자2'})
        again, same = merge_minor_speakers(result)
        self.assertEqual(again, result)
        self.assertEqual(set(same.values()), {'참석자1', '참석자2'})

    def test_known_head_count_keeps_the_longest_speakers(self):
        rows = [row(0, '참석자1', '가', 'mic', 100), row(100, '참석자2', '나', 'mic', 60),
                row(160, '참석자3', '다', 'mic', 30)]
        result, _ = merge_minor_speakers(rows, count=2)
        self.assertEqual([r['speaker'] for r in result], ['참석자1', '참석자2', '참석자2'])
