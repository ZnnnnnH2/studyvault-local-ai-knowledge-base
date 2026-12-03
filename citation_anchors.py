"""Locate a saved quote in the current plain text of a personal learning source."""
from array import array
from bisect import bisect_right
from difflib import SequenceMatcher
import re

import regex


CONTEXT = 32
GRAPHEME = regex.compile(r"\X")
LINE_BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")


def passage_ranges(text):
    """Offsets use Unicode code points in the exact stored text, including its line breaks."""
    offset = 0
    for raw in text.splitlines(keepends=True):
        line = raw.strip()
        first = offset + len(raw) - len(raw.lstrip())
        offset += len(raw)
        if not line:
            continue
        if len(line) <= 360:
            yield first,first+len(line)
            continue
        boundaries = array("I",[0])
        boundaries.extend(m.end() for m in GRAPHEME.finditer(line))
        at = 0
        while at < len(boundaries)-1:
            start = boundaries[at]
            last = bisect_right(boundaries,start+360)-1
            if last > at:
                yield first+start,first+boundaries[last]
                if last == len(boundaries)-1:
                    break
            # A single unusually long cluster can exceed the entire evidence
            # budget. Continue after it without cutting or repeatedly emitting it.
            at = max(at+1,bisect_right(boundaries,start+280)-1)


def whole_graphemes(text,positions):
    """Check only the lines containing chosen boundaries. Input for sharing uses LF."""
    by_line = {}
    for pos in set(positions) - {0,len(text)}:
        line = text.rfind("\n",0,pos)+1
        if pos != line:
            by_line.setdefault(line,set()).add(pos)
    for line, wanted in by_line.items():
        last = max(wanted)
        for match in GRAPHEME.finditer(text,pos=line):
            wanted.discard(match.end())
            if match.end() >= last:
                break
        if wanted:
            return False
    return True


def save(text, start, end):
    exact, prefix, suffix = text[start:end], text[max(0,start-CONTEXT):start], text[end:end+CONTEXT]
    surrounded = prefix + exact + suffix
    first = text.find(surrounded)
    repeated = text.find(surrounded,first+1) >= 0
    return {"selectors":[{"type":"TextQuoteSelector","exact":exact,"prefix":prefix,"suffix":suffix},
                         {"type":"TextPositionSelector","start":start,"end":end}],
            "repeated_context":repeated}


def selectors(citation):
    values = {s.get("type"):s for s in citation.get("selectors",[]) if isinstance(s,dict)}
    quote = values.get("TextQuoteSelector",{})
    if quote.get("exact") != citation["quote"]:
        return {}, {}
    return quote, values.get("TextPositionSelector",{})


def occurrences(text, term):
    pos = text.find(term)
    while pos >= 0:
        yield pos
        pos = text.find(term,pos+1)


def common_length(left, right):
    for i, (a,b) in enumerate(zip(left,right)):
        if a != b:
            return i
    return min(len(left),len(right))


def context_strength(text, start, end, prefix, suffix):
    before, after = text[max(0,start-len(prefix)):start], text[end:end+len(suffix)]
    left_full = before == prefix and (bool(prefix) or start == 0)
    right_full = after == suffix and (bool(suffix) or end == len(text))
    if not (left_full or right_full):
        return 0
    reversed_text = before[::-1]
    left = common_length(reversed_text, prefix[::-1])
    right = common_length(after,suffix)
    left_words = sum(c.isalnum() for c in reversed_text[:left])
    right_words = sum(c.isalnum() for c in after[:right])
    if left_full and right_full and left_words + right_words:
        return 2
    if ((left_full and left_words >= 8 and (right_words >= 2 or end == len(text))) or
            (right_full and right_words >= 8 and (left_words >= 2 or start == 0))):
        return 1
    return 0


def nearby_occurrences(text, term, pivot):
    """Check unchanged flanks nearest the old position first, including overlapping matches."""
    pivot=max(0,min(len(text),pivot))
    left=text.rfind(term,0,pivot+len(term)-1)
    right=text.find(term,pivot)
    while left>=0 or right>=0:
        if right<0 or (left>=0 and pivot-left<=right-pivot):
            yield left
            left=text.rfind(term,0,left+len(term)-1)
        else:
            yield right
            right=text.find(term,right+1)


def changed_ranges(text, exact, prefix, suffix, saved_start):
    """Suggest bounded edits for manual review. Report when more flanks remain to be compared."""
    if len(exact) < 6:
        return [],False
    left, right = prefix[-20:], suffix[:20]
    margin = min(80,max(5,len(exact)//3))
    pivot=(saved_start if type(saved_start) is int else 0)-len(left)
    starts = (pos+len(left) for pos in nearby_occurrences(text,left,pivot)) if left.strip() else (0,)
    edits,compared = [],0
    for start in starts:
        expected = start+len(exact)
        lo, hi = max(start+1,expected-margin), min(len(text),expected+margin)
        if lo > hi:
            continue
        if right.strip():
            end = text.find(right,lo,hi+len(right))
        else:
            end = len(text) if lo <= len(text) <= hi else -1
        if end < lo:
            continue
        current = text[start:end]
        if exact in current:
            continue
        if compared>=64:
            return edits,True
        compared+=1
        similarity=SequenceMatcher(None,exact,current,autojunk=False)
        if similarity.quick_ratio()>=.68 and similarity.ratio()>=.68:
            edits.append((start,end,"edited"))
    return edits,False


def candidate(text, location):
    start, end, kind = location
    return {"start":start,"end":end,"kind":kind,"exact":text[start:end],
            "prefix":text[max(0,start-240):start],"suffix":text[end:end+240],
            "line":1+sum(1 for _ in LINE_BREAK.finditer(text,0,start)),
            "clipped_before":start>240,"clipped_after":end+240<len(text)}


def resolve(citation, text, fingerprint, offset=0, limit=6, can_verify=True):
    exact = citation.get("quote","")
    if not exact:
        return {"state":"missing","candidates":[],"total":0,"offset":0}
    quote, position = selectors(citation)
    prefix, suffix = quote.get("prefix",""), quote.get("suffix","")
    saved_start, saved_end = position.get("start"),position.get("end")
    unchanged = can_verify and citation.get("source_fingerprint") == fingerprint

    def verified(state, start, end):
        return {"state":state,"match":candidate(text,(start,end,"exact")),"candidates":[],"total":1,"offset":0}

    if (unchanged and type(saved_start) is int and type(saved_end) is int and
            0 <= saved_start < saved_end <= len(text) and text[saved_start:saved_end] == exact):
        return verified("position",saved_start,saved_end)

    count, best, best_count = 0, 0, 0
    found = None
    page = []
    for start in occurrences(text,exact):
        end = start+len(exact)
        if offset <= count < offset+limit:
            page.append((start,end,"exact"))
        count += 1
        if count == 1:
            found = (start,end)
        if can_verify and quote and not unchanged and not citation.get("repeated_context"):
            strength = context_strength(text,start,end,prefix,suffix)
            if strength > best:
                best, best_count, found = strength,1,(start,end)
            elif strength == best:
                best_count += 1
    if unchanged and count == 1:
        return verified("unique",*found)
    limited = False
    if quote and not unchanged:
        edits,limited = changed_ranges(text,exact,prefix,suffix,saved_start)
        # A copied paragraph can preserve the exact old quote while the original
        # was lightly rewritten. Neither location is authoritative in that case.
        if best and best_count == 1 and not edits and not limited:
            return verified("relocated",*found)
        for edited in edits:
            if offset <= count < offset+limit:
                page.append(edited)
            count += 1
    return {"state":"review" if count else "missing","candidates":[candidate(text,p) for p in page],
            "total":count,"offset":offset,"partial":limited}
