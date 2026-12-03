"""Take section notes while capture runs, then write the minutes once when it stops."""
from pathlib import Path
from datetime import datetime
import json
import re
import threading
import time
import traceback
from core import SECTIONS, atomic_json, display, empty_minutes, finalize_outputs, read_json, stamp, transcript, write_transcript
from minutes_policy import apply_policy
from speech_quality import merge_minor_speakers

# Newest rows may still lose loudspeaker echo when the other source's chunk lands.
LAG = 15.
BATCH = 60

NOTE = ('이번 구간의 메모를 작성한다. 발언을 한 줄씩 옮기지 말고 같은 주제의 발언을 묶어 요지만 남긴다. '
        'agenda는 이 구간에서 다룬 주제 1~3개다. discussion은 최대 4개 항목이며, 각 항목은 '
        '"주제: 누가 무엇을 어떤 근거로 말했는지" 2~3문장에 원문 시각 [시:분:초]를 붙인다. '
        '인사, 맞장구, 화면·연결 확인 같은 진행 발언, 뜻을 알 수 없는 전사 오류는 뺀다. '
        '숫자·금액·회사명·제품명은 원문 그대로 쓰고 질문·예시·확정값을 구분한다. '
        '실행 과제는 이번에 실제로 맡거나 약속한 일만 기록한다. 권유·가정·기존 일정은 제외한다. '
        '각 actions 객체에 evidence 필드를 추가한다. 예: {"row":12,"quote":"제가 보내 드리겠습니다"}. '
        'row는 실제 R번호이고 quote는 실행 약속 원문 그대로여야 한다.\n')

MERGE = ('아래 JSON 배열은 같은 회의의 연속된 구간 메모다. 주제별로 묶어 하나의 메모로 줄인다. '
         '서로 다른 안건은 항목을 나누고 참석자 번호, 수치, 고유명사, 원문 시각을 보존한다. '
         'actions, follow_up, schedule_evidence는 []로 둔다.\n')

FINAL = ('아래 JSON 배열은 한 회의를 시간순으로 나눈 구간 메모다. 이것을 하나의 완성된 회의록으로 다시 쓴다. '
         '메모에 없는 사실은 쓰지 않는다.\n'
         '- title: 회의의 핵심 주제를 30자 이내로.\n'
         '- agenda: 실제로 다룬 안건 3~6개, 짧은 명사구. 6개를 넘기지 않는다.\n'
         '- discussion: 안건별 한 문단씩 전체 4~8문단. 각 문단은 3~5문장으로 배경과 현황, 참석자별 의견과 근거, '
         '결론 또는 남은 조건 순서로 쓴다. 여러 구간에 흩어진 같은 주제는 한 문단으로 합친다. '
         '발언을 시간순으로 나열하거나 "~라고 언급함"을 반복하지 말고 "~했다", "~이다"로 끝나는 평서문으로 쓴다. '
         '문단 끝에 메모에 적힌 원문 시각으로 근거 범위를 (00:12:30~00:18:10) 형식으로 붙인다.\n'
         '- 누가 한 말인지 참석자 번호로 밝히고, 금액·수치는 확정값인지 질문·예시·추정인지 구분한다. '
         '뜻이 통하지 않는 낱말은 전사 오류이므로 옮기지 않는다.\n'
         '- suggestions: 아직 수용되지 않은 제안을 "누가 무엇을" 한 문장씩, 최대 6개.\n'
         '- decisions: 상대가 수용한 방향과 실행 약속만, 최대 5개. 맞장구만으로는 합의가 아니다.\n'
         '- unresolved: 회의에서 답을 얻지 못한 중요한 질문·조건만, 최대 6개. '
         '"구체적 일정·담당 미정" 같은 일반론, 화면 공유·연락처·로그인 같은 진행상 문제는 넣지 않는다.\n'
         '- actions, follow_up, schedule_evidence는 []로 둔다. 원문 근거 검사로 따로 채운다.\n')

CODE_KEYS = ('actions', 'follow_up', 'schedule_evidence')


def supported_actions(actions, rows):
    supported = []
    for action in actions:
        proof = action.get('evidence', {})
        row, quote = proof.get('row'), proof.get('quote')
        if type(row) is not int or not 0 <= row < len(rows):
            continue
        source = rows[row]
        if not isinstance(quote, str) or quote not in source['text']:
            continue
        promise = re.search(r'(?:[가-힣](?:ㄹ게요|을게요|게요)|겠습니다|하기로 했|하기로 했습니다|제가 맡|'
                            r"\bI(?:'ll| will)\b|\bI agree to\b)", quote, re.IGNORECASE)
        if not promise or '?' in quote or '청취 불명확' in quote:
            continue
        owner = source['speaker'] if re.fullmatch(r'참석자\d+', source['speaker']) else '미정'
        supported.append(dict(task=f'“{quote.strip()}” [{stamp(source["start"])}]',
                              owner=owner, due=action['due'] if action['due'] in quote else '미정'))
    return supported


def settle_speakers(folder, count=0):
    """Fold fragment labels into real speakers; returns {live label: final label}.

    Section notes keep live labels, so the first mapping is saved and composed
    with any later pass (a restarted worker rebuilds the live labels).
    """
    rows, fresh = merge_minor_speakers(transcript(folder), count)
    write_transcript(folder, rows)
    path = folder / 'live_speakers.json'
    saved = read_json(path)
    if saved is None:
        atomic_json(path, fresh)
        return fresh
    return {old: fresh.get(new, new) for old, new in saved.items()}


def combine(llm, parts, brief, limit=9500, reply=4000):
    """One model call when the notes fit; otherwise merge halves first.

    limit + reply must stay inside the server's 16384-token context.
    """
    from summarize import SYSTEM
    prompt = brief + json.dumps(parts, ensure_ascii=False)
    if len(parts) > 1 and llm.tokens(SYSTEM + prompt) > limit:
        mid = len(parts) // 2
        parts = [combine(llm, parts[:mid], MERGE, limit), combine(llm, parts[mid:], MERGE, limit)]
        prompt = brief + json.dumps(parts, ensure_ascii=False)
    return llm.summarize(prompt, max_tokens=reply)


def log_error(folder):
    with (folder / 'live_summary_error.log').open('a', encoding='utf-8') as f:
        f.write(f'[{datetime.now():%H:%M:%S}]\n{traceback.format_exc()}\n')


class Abandoned(Exception):
    pass


class WriteGate:
    """Once closed, the note writer may no longer touch meeting files or status."""

    def __init__(self):
        self._lock = threading.Lock()
        self._closed = False

    def run(self, fn, *args):
        with self._lock:
            if self._closed:
                raise Abandoned
            return fn(*args)

    def close(self):
        with self._lock:
            self._closed = True


def prepare(folder, config, drained, gate):
    from summarize import LocalLLM, summarize_batch, collapse_repeats
    from engine import event
    folder = Path(folder)
    path = folder / 'live_sections.json'
    blocks = [b for b in read_json(path, []) if 'until' in b]
    try:
        with LocalLLM(folder, config) as llm:
            while True:
                final = drained.is_set()
                rows = transcript(folder)
                done = blocks[-1]['until'] if blocks else 0.
                pending = [(i, r) for i, r in enumerate(rows) if r['start'] >= done]
                if final and not pending:
                    break
                horizon = rows[-1]['end'] + 1 if final else (rows[-1]['end'] - LAG if rows else 0.)
                ready = [(i, r) for i, r in pending if r['start'] < horizon]
                until = horizon
                if len(ready) > BATCH:
                    until = ready[BATCH][1]['start']
                    ready = [(i, r) for i, r in ready if r['start'] < until]
                if not ready or (not final and len(ready) < BATCH * 2 // 3
                                 and ready[-1][1]['start'] - ready[0][1]['start'] < 90):
                    time.sleep(1)
                    continue
                if final:
                    gate.run(event, folder, 'summarizing', f'남은 발언 정리 중 · {stamp(ready[0][1]["start"])} 이후')
                source = '\n'.join(f"[R{i}] [{stamp(r['start'])}] {r['speaker']}: {collapse_repeats(r['text'])}"
                                   for i, r in ready)
                try:
                    sections = summarize_batch(llm, NOTE, source)
                    for section in sections:
                        section['actions'] = supported_actions(section['actions'], rows)
                        llm.verify_schedules(section, rows)
                    failed = False
                except (RuntimeError, ValueError, OSError):
                    # One bad section must not end note-taking for the rest of the meeting.
                    log_error(folder)
                    sections, failed = [], True
                blocks.append(dict(start=ready[0][1]['start'], until=until, failed=failed, sections=sections))
                gate.run(atomic_json, path, blocks)
            mapping = gate.run(settle_speakers, folder, int(config.get('speaker_count') or 0))
            parts = [dict({k: v for k, v in part.items() if k not in CODE_KEYS},
                          구간=f"{stamp(block['start'])}~{stamp(block['until'])}")
                     for block in blocks for part in display(block['sections'], mapping)]
            if not parts:
                return
            gate.run(event, folder, 'summarizing', '회의록 최종 작성 중')
            minutes = combine(llm, parts, FINAL, reply=6500)
            gate.run(event, folder, 'summarizing', '결정·제안 분류 검수 중')
            try:
                llm.review_classification(minutes)
            except (RuntimeError, ValueError, OSError):
                log_error(folder)
            gate.run(atomic_json, folder / 'live_final.json', dict(until=blocks[-1]['until'], minutes=minutes))
    except Abandoned:
        pass
    except Exception:
        log_error(folder)


def finish(folder):
    folder = Path(folder)
    meta = read_json(folder / 'meeting.json', {})
    mapping = settle_speakers(folder, int(meta.get('config', {}).get('speaker_count') or 0))
    rows = transcript(folder)
    blocks = [b for b in read_json(folder / 'live_sections.json', []) if 'until' in b]
    covered = blocks[-1]['until'] if blocks else 0.
    result = empty_minutes()
    result['schedule_evidence'] = []
    final = read_json(folder / 'live_final.json', {})
    written = bool(blocks) and final.get('until') == covered
    if written:
        result.update({k: v for k, v in final['minutes'].items() if k not in CODE_KEYS})
    for block in blocks:
        for part in display(block['sections'], mapping):
            if not written and result['title'] == '회의 기록':
                result['title'] = part['title']
            keys = CODE_KEYS if written else CODE_KEYS + tuple(k for k, _ in SECTIONS)
            for key in keys:
                for item in part.get(key, []):
                    if item not in result[key]:
                        result[key].append(item)
    speakers = sorted({r['speaker'] for r in rows if re.fullmatch(r'참석자\d+', r['speaker'])}, key=lambda s: int(s[3:]))
    day = (meta.get('started') or '')[:10]
    note = [f'{day} 회의 · 음성으로 구분한 화자 {len(speakers)}명(번호는 첫 발언 순서). 괄호의 시각은 녹음 시작 기준이다.']
    if not written and blocks:
        note.append('최종 정리를 마치지 못해 구간별 메모를 이어 붙였다.')
    gaps = [f"{stamp(b['start'])}~{stamp(b['until'])}" for b in blocks if b.get('failed')]
    tail = [r for r in rows if r['start'] >= covered]
    if tail:
        gaps.append(f"{stamp(tail[0]['start'])} 이후")
    if gaps:
        note.append('자동 정리하지 못한 구간(' + ', '.join(gaps) + ')은 전체전사.txt에서 확인한다.')
    result['note'] = ' '.join(note) if rows else '인식된 발언이 없어 원음을 보존했습니다.'
    result, audit = apply_policy(result, rows, read_json(folder / 'minutes_review.json', {}))
    atomic_json(folder / 'minutes_policy_audit.json', audit)
    atomic_json(folder / 'minutes.json', result)
    finalize_outputs(folder, allow_delete=False)
