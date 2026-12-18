"""Combine local evidence for review. Scores are ordering weights, not probabilities."""
from collections import defaultdict
import re

from tools.inline_glyphs import is_han


def split_context(text):
    left, sep, right = text.partition("【□】")
    if not sep or "【□】" in right:
        return "", ""
    # Punctuation, other unknowns and paragraph breaks are hard boundaries.
    a, b = "", ""
    for c in reversed(left[-5:]):
        if not is_han(c):
            break
        a = c + a
    for c in right[:5]:
        if not is_han(c):
            break
        b += c
    return a, b


def shape_context(text):
    """A quoted diagram in a shape description needs visual review."""
    left, sep, right = text.partition("【□】")
    return bool(sep and re.search(r'[“「『"]\s*$', left)
                and re.match(r'^\s*[”」』"]\s*(形|状)', right))


def context_votes(snippets, corpus):
    """Count matching flanks in ordinary text, never read a gloss as the missing glyph."""
    if not corpus:
        return {}
    votes = {}
    for text in sorted(set(snippets)):
        a, b = split_context(text)
        # At least two other characters. Do not reward a common isolated neighbour.
        windows = [(a[-i:] if i else "", b[:j]) for i in range(len(a)+1)
                   for j in range(len(b)+1) if i+j >= 2]
        for left, right in sorted(windows, key=lambda pair: -len(''.join(pair))):
            strength = len(left) + len(right) + bool(left and right)
            if a and b and not (left and right) and strength < 3:
                continue
            # Use literal search. Limit the effect of common contexts.
            word = left or right
            i = corpus.find(word)
            hits = set()
            while i >= 0 and len(hits) < 5:
                p = i + len(left) if left else i - 1
                if (0 <= p < len(corpus) and is_han(corpus[p])
                        and corpus.startswith(right, p+1)):
                    hits.add(corpus[p])
                i = corpus.find(word, i+1)
            if len(hits) == 1:
                char = hits.pop()
                votes[char] = max(strength, votes.get(char, 0))
    strongest = max(votes.values(), default=0)
    winners = {c: n for c, n in votes.items() if n == strongest}
    return winners if len(winners) == 1 else {}


def rank(font_lists, references, snippets=(), corpus="", limit=3):
    """Keep font agreement separate from reference scores and local text."""
    evidence = defaultdict(dict)
    for face, scores in enumerate(font_lists):
        for i, (char, sim) in enumerate(scores):
            evidence[char][face] = (i, sim)
    known = {}
    for char, sim in references:
        if sim >= .84:
            known[char] = max(sim, known.get(char, 0))
    context = context_votes(snippets, corpus)
    ranked = []
    best = max([s for scores in font_lists for _, s in scores] + list(known.values()), default=0)
    for char in sorted(set(evidence) | set(known)):
        fonts = evidence[char]
        ref = known.get(char, 0)
        visual = max([s for _, s in fonts.values()] + [ref])
        if visual < .8 or visual < best - .09:
            continue
        support = sum(i < 3 and sim >= best-.045 for i, sim in fonts.values())
        rank1 = sum(i == 0 and sim >= best-.045 for i, sim in fonts.values())
        # Do not punish an extension character present in only one font.
        agreement = min(.003, .0012 * max(0, support-1) + .0004 * max(0, rank1-1))
        # A single lookalike from a different book must not overturn stronger
        # font evidence merely because it was once reviewed.
        verified_shape = ref >= .965 or (ref >= .85 and support > 0)
        bonus = min(.035, (ref-.84)*.23) if verified_shape else 0
        contextual = context.get(char, 0)
        score = visual + agreement + bonus + min(.055, .013 * contextual)
        ranked.append(dict(char=char, codepoint=f"U+{ord(char):04X}", similarity=round(visual, 5),
                           source="reference" if ref and (verified_shape or not fonts) else "font", reference_similarity=round(ref, 5),
                           font_votes=support, context_strength=contextual, score=round(score, 5)))
    ranked.sort(key=lambda item: (-item["score"], -item["similarity"], item["char"]))
    return ranked[:limit]
