"""Check acoustic/timing evidence, never blacklist particular Korean words."""
import bisect, math, re

def speech_overlap(start,end,regions,padding=0.08):
    spans=sorted((max(start,a-padding),min(end,b+padding)) for a,b in regions
                 if min(end,b+padding)>max(start,a-padding))
    total=0.;right=start
    for a,b in spans:
        total+=max(0.,b-max(right,a));right=max(right,b)
    return total

def word_rejection(word,regions,audio_duration):
    start,end=float(word.start),float(word.end)
    if not math.isfinite(start+end) or start<-.02 or end>audio_duration+.1:
        return 'outside_audio'
    lexical=re.sub(r'\W','',word.word,flags=re.UNICODE)
    duration=end-start
    if lexical and duration<.015:return 'zero_duration'
    if duration<0:return 'reversed_time'
    if lexical and len(lexical)>=3:
        hangul=len(re.findall(r'[가-힣]',lexical))
        if (hangul>=2 and hangul/max(duration,.001)>30) or len(lexical)/max(duration,.001)>65:
            return 'implausible_alignment'
    if lexical and speech_overlap(start,end,regions)<min(.04,duration*.25):
        return 'outside_speech'
    probability=float(getattr(word,'probability',1.))
    if lexical and (not math.isfinite(probability) or probability<.15):return 'low_confidence'
    return None

def speaker_for_word(word,turns,mapping):
    """Adjacent turns from the same voice are not overlapping speakers."""
    overlaps={}
    for turn in turns:
        speaker=mapping[turn.speaker]
        overlap=max(0.,min(word.end,turn.end)-max(word.start,turn.start))
        overlaps[speaker]=overlaps.get(speaker,0.)+overlap
    if not overlaps or max(overlaps.values())<=0:return '화자 미확인'
    candidates=[s for s,o in overlaps.items() if o>max(.04,(word.end-word.start)*.4)]
    # Require actually simultaneous intervals belonging to different voices.
    if len(candidates)>1:
        for i,a in enumerate(turns):
            for b in turns[i+1:]:
                if mapping[a.speaker]!=mapping[b.speaker] and min(word.end,a.end,b.end)-max(word.start,a.start,b.start)>.08:
                    return '겹침 발화'
    return max(overlaps,key=overlaps.get)


def _bigrams(text):
    text = re.sub(r'[^가-힣A-Za-z0-9]', '', text.replace('[청취 불명확]', ''))
    return {text[i:i+2] for i in range(len(text) - 1)}


def _talk(rows, start, end):
    return sum(max(0., min(r['end'], end) - max(r['start'], start)) for r in rows)


def drop_echo(rows, window=3., similarity=.35, echo_share=.5):
    """Remove the remote voice that loudspeakers leak back into the microphone.

    Without headphones, every remote sentence is transcribed twice: once from
    system audio and once, garbled, from the mic, under extra speaker labels
    (2026-11-30: 2 people became 13 labels, 224 duplicated mic rows). A mic row
    is an echo when most of its character bigrams occur in system speech within
    `window` seconds. A mic voice cluster that is mostly echo is the remote
    voice: its rows during system speech are dropped, the rest (system ASR
    gaps) are attributed to the nearest system speaker.
    """
    system = [r for r in rows if r.get('source') == 'system']
    if not system:
        return rows
    starts = [s['start'] for s in system]
    longest = max(s['end'] - s['start'] for s in system)
    verdict = {}
    stats = {}
    for i, row in enumerate(rows):
        if row.get('source') != 'mic':
            continue
        lo = bisect.bisect_left(starts, row['start'] - window - longest)
        hi = bisect.bisect_right(starts, row['end'] + window)
        near = [s for s in system[lo:hi] if s['end'] > row['start'] - window]
        grams = _bigrams(row['text'])
        heard = set().union(*(_bigrams(s['text']) for s in near)) if near else set()
        echo = len(grams) >= 3 and len(grams & heard) / len(grams) >= similarity
        overlap = _talk(near, row['start'], row['end']) / max(.3, row['end'] - row['start'])
        verdict[i] = (echo, overlap, bool(grams))
        if len(grams) >= 3:
            count = stats.setdefault(row['speaker'], [0, 0])
            count[0] += 1
            count[1] += echo
    remote = {s for s, (n, e) in stats.items() if s.startswith('참석자') and n >= 5 and e / n >= echo_share}
    result = []
    for i, row in enumerate(rows):
        if i in verdict:
            echo, overlap, content = verdict[i]
            if echo or (not content and overlap > 0):
                continue
            if row['speaker'] in remote:
                if overlap >= .5:
                    continue
                k = bisect.bisect_left(starts, row['start'])
                nearest = min(system[max(0, k - 1):k + 1], key=lambda s: abs(s['start'] - row['start']))
                row = dict(row, speaker=nearest['speaker'])
        result.append(row)
    return result


def merge_minor_speakers(rows, count=0, min_seconds=20., min_share=.03):
    """Fold clustering fragments into the speakers who actually held the floor.

    A label is kept when it spoke at least max(min_seconds, min_share of that
    source's speech) on some source; with a known head count only the longest
    `count` are kept. Every other row (minor labels, '겹침 발화', '화자 미확인')
    goes to the time-nearest kept speaker on the same source. Labels are then
    renumbered by first appearance. Returns (rows, {old label: new label}).
    """
    per_source = {}
    totals = {}
    for r in rows:
        seconds = max(0., r['end'] - r['start'])
        source = per_source.setdefault(r.get('source', 'mic'), {})
        source[r['speaker']] = source.get(r['speaker'], 0.) + seconds
        totals[r['speaker']] = totals.get(r['speaker'], 0.) + seconds
    major = {}
    for name, speakers in per_source.items():
        floor = max(min_seconds, sum(speakers.values()) * min_share)
        major[name] = {s for s, v in speakers.items() if v >= floor and re.fullmatch(r'참석자\d+', s)}
    kept = set().union(*major.values()) if major else set()
    if count and len(kept) > count:
        kept = set(sorted(kept, key=totals.get, reverse=True)[:count])
    anchors = {}
    for r in rows:
        source = r.get('source', 'mic')
        if r['speaker'] in kept and r['speaker'] in major[source]:
            anchors.setdefault(source, []).append(r)
    starts = {source: [x['start'] for x in near] for source, near in anchors.items()}
    result = []
    votes = {}
    for r in rows:
        speaker = r['speaker']
        source = r.get('source', 'mic')
        if speaker not in kept and source in anchors:
            k = bisect.bisect_left(starts[source], r['start'])
            near = anchors[source][max(0, k - 1):k + 1]
            speaker = min(near, key=lambda x: abs(x['start'] - r['start']))['speaker']
            choice = votes.setdefault(r['speaker'], {})
            choice[speaker] = choice.get(speaker, 0) + 1
        result.append(dict(r, speaker=speaker))
    order = {}
    for r in result:
        if r['speaker'] in kept:
            order.setdefault(r['speaker'], f'참석자{len(order) + 1}')
    mapping = {old: order[new] for old, choice in votes.items() for new in [max(choice, key=choice.get)]
               if re.fullmatch(r'참석자\d+', old)}
    mapping.update(order)
    for r in result:
        r['speaker'] = order.get(r['speaker'], r['speaker'])
    return result, mapping
