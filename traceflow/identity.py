"""Deciding whether a never-seen signature belongs to an existing issue.

Signatures are exact, so a code change (method renamed, logic extracted into a
helper, class moved) produces a new signature for an old defect.  Before a new
signature is allowed to open a new issue it is compared with every known
signature of the same exception type.  Two kinds of link are accepted:

1. **Message variant** - same exception and culprit, and the templates differ in
   exactly one plain word (an unnormalised value such as an enum name in
   mixed case).  Quoted values, URLs and placeholders never count as plain
   words, so "Text '<N-N-N>' ..." and "Text '<N/N/N>' ..." stay apart.
2. **Code moved / renamed** - same exception and identical message template, the
   two code paths never appeared in the same release (a rename replaces code,
   it does not coexist with it), and the stacks share structure:
   the old culprit appears in the new path (or vice versa: logic extracted
   into / inlined from a helper), or the culprit's caller is identical and the
   message is specific, or the in-app paths overlap by at least half.

Everything else becomes a new issue.  The rules prefer a false split over a
false merge: a split shows up as two visible issues a developer can recognise,
while a merge silently hides a regression inside an old issue.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_PLACEHOLDER = re.compile(r"<[^>]*>")
_PLAIN_WORD = re.compile(r"^[A-Za-z][A-Za-z]*[.,;:]?$")


@dataclass(frozen=True)
class KnownSignature:
    key: str
    issue_id: str
    exception: str
    template: str
    location: str
    path: tuple[str, ...]
    releases: frozenset[str]


@dataclass(frozen=True)
class Link:
    issue_id: str
    via: str  # signature key linked to
    reason: str


def literal_words(template: str) -> int:
    return sum(1 for token in _PLACEHOLDER.sub(" ", template).split() if re.search(r"[A-Za-z]{2,}", token))


def _one_plain_word_apart(a: str, b: str) -> bool:
    ta, tb = a.split(), b.split()
    if len(ta) != len(tb) or len(ta) < 3:
        return False
    diffs = [(x, y) for x, y in zip(ta, tb) if x != y]
    if len(diffs) != 1:
        return False
    x, y = diffs[0]
    return bool(_PLAIN_WORD.match(x) and _PLAIN_WORD.match(y))


def _jaccard(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb) if sa | sb else 0.0


def find_link(
    exception: str,
    template: str,
    location: str,
    path: tuple[str, ...],
    releases: frozenset[str],
    known: list[KnownSignature],
) -> Link | None:
    best: tuple[float, Link] | None = None
    for other in known:
        if other.exception != exception:
            continue

        if other.location == location and _one_plain_word_apart(other.template, template):
            candidate = (2.0, Link(other.issue_id, other.key, "message variant (one word differs)"))
        elif other.template == template and other.location != location:
            if releases & other.releases:
                continue  # both code paths exist in one build: genuinely different places
            if not path or not other.path:
                continue
            reason = None
            score = _jaccard(path, other.path)
            if other.path[0] in path or path[0] in other.path:
                reason = "code moved: old culprit is still on the new stack" if other.path[0] in path else \
                    "code moved: new culprit was already on the old stack"
                score += 1.0
            elif len(path) > 1 and len(other.path) > 1 and path[1] == other.path[1] and literal_words(template) >= 3:
                reason = "renamed: same caller, same specific message, new release"
                score += 0.5
            elif score >= 0.5:
                reason = "renamed: in-app paths overlap"
            if reason is None:
                continue
            candidate = (score, Link(other.issue_id, other.key, reason))
        else:
            continue

        if best is None or candidate[0] > best[0]:
            best = candidate
    return best[1] if best else None
