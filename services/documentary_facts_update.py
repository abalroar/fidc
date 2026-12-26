"""What changed between the regulation a reading cites and a newer one.

Word-by-word comparison, no language model. ``relocate`` finds a published
passage in the newer document and lists the words that differ; ``new_runs``
lists every stretch of the newer document that the older one did not have.
Page numbers and running headers are ignored, since they move with any edit.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher

_WORD = re.compile(r"[a-z0-9]+(?:[.,][0-9]+)*")
_GRAM = 5
_HEADER_REPEATS = 8
# A change with one of these can alter the answer. "3.2.1" is a clause reference and does not count.
_MATERIAL = re.compile(r"(?!\d+(?:\.\d{1,2})+$)\d|(?:nao|sem|nunca|exceto|salvo|vedad[oa]s?|ate|minim[oa]|maxim[oa]|superior|inferior)$")
# Stamps of the signing services, printed over the text of any page.
_STAMP = re.compile(r"(?:pagina \d+ de \d+ |\d+ )*(?:docusign envelope id|clicksign)(?: [0-9a-f]+){5}(?: \d+\b)*"
                    r"|(?:este documento foi )?assinado eletronicamente por(?: (?!para )[a-z]+){1,8}"
                    r"|(?:para )?(?:corporativo )?(?:verificar )?(?:as )?assinaturas va ao site(?: http assinaturas certisign com br e utilize o codigo(?: [0-9a-f]+){4}(?: \d+\b)*)?")


@dataclass
class Tokens:
    """Words of a document with their character positions."""
    words: list[str]
    starts: list[int]
    ends: list[int]
    index: dict[tuple, list[int]] = field(default_factory=dict)
    joined: str = ""

    @classmethod
    def of(cls, folded: str) -> "Tokens":
        found = [(m.group(), m.start(), m.end()) for m in _WORD.finditer(folded)]
        tokens = cls([f[0] for f in found], [f[1] for f in found], [f[2] for f in found])
        for i in range(len(found) - _GRAM + 1):
            tokens.index.setdefault(tuple(tokens.words[i:i + _GRAM]), []).append(i)
        return tokens

    def count(self, words: list[str]) -> int:
        if not self.joined:
            self.joined = f" {' '.join(self.words)} "
        return self.joined.count(f" {' '.join(words)} ")

    def repeated(self, words: list[str]) -> bool:
        """A running header or footer: the same words on many pages."""
        if len(words) < _GRAM:
            return False
        grams = [tuple(words[i:i + _GRAM]) for i in range(len(words) - _GRAM + 1)]
        return all(len(self.index.get(gram, ())) >= _HEADER_REPEATS for gram in grams)


@dataclass
class Passage:
    left: int
    right: int
    changes: list[tuple[str, str]]  # (before, now)
    size: int = 0  # words compared

    @property
    def same(self) -> bool:
        return not self.changes

    def _moved_out(self) -> list[str]:
        """Words that left or entered the passage; one that only changed place does not count."""
        before, now = (Counter(word for change in self.changes for word in _STAMP.sub(" ", change[side]).split()) for side in (0, 1))
        return list(((before - now) + (now - before)).elements())

    def wording_only(self, answer: str = "") -> bool:
        """Few words changed, none of them a number, a negation, an exception or a word of the published answer."""
        words, answered = self._moved_out(), {word for word in _WORD.findall(answer) if len(word) > 3}
        return len(words) <= 0.15 * self.size and not any(_MATERIAL.match(word) or word in answered for word in words)


_FOOTER = re.compile(r"(?:pagina )?(\d{1,3})(?: (?:de )?\d{1,3})?(?: [a-z]+){0,2}|confidencial(?: \d{1,3})?")


def _page_number(words: list[str], page: int) -> bool:
    """"12", "12/101", "Página 12 de 80", "12/88 Corporativo | Interno": what a page break inserts."""
    found = _FOOTER.fullmatch(" ".join(words))
    return bool(found) and (found[1] is None or abs(int(found[1]) - page) <= 3)


def _layout(words: list[str], page: int, source: Tokens | None) -> bool:
    """Page numbers, footers and signature stamps: nothing the regulation says."""
    rest = _STAMP.sub(" ", " ".join(words)).split()
    if not rest or _page_number(rest, page):
        return True
    if source is None:
        return False
    unnumbered = [word for word in rest if not (word.isdigit() and abs(int(word) - page) <= 3)]
    return source.repeated(rest) or len(unnumbered) < len(rest) and (not unnumbered or source.count(unnumbered) >= _HEADER_REPEATS)


def relocate(excerpt: str, old_page: int, tokens: Tokens, page_at, older: Tokens | None = None) -> Passage | None:
    """Where the excerpt is in the newer document; None when it is not there."""

    def noise(words: list[str], page: int, source: Tokens | None) -> bool:
        return not words or _layout(words, page, source)

    # The first and last words of an excerpt may be cut in half.
    words = _WORD.findall(excerpt)[1:-1]
    if len(words) < _GRAM + 1:
        return None
    votes: Counter = Counter()
    for i in range(len(words) - _GRAM + 1):
        for position in tokens.index.get(tuple(words[i:i + _GRAM]), ())[:200]:
            votes[(position - i) // 20] += 1
    if not votes:
        return None
    bucket, _ = max(votes.items(), key=lambda item: (item[1] + votes.get(item[0] + 1, 0), -item[0]))
    begin = max(0, bucket * 20 - 40)
    end = min(len(tokens.words), bucket * 20 + int(len(words) * 1.4) + 60)
    window = tokens.words[begin:end]
    matcher = SequenceMatcher(None, words, window, autojunk=False)
    blocks = [b for b in matcher.get_matching_blocks() if b.size]
    solid = [b for b in blocks if b.size >= 3] or blocks
    if not solid or sum(b.size for b in blocks) < 0.35 * len(words):
        return None
    first, last = solid[0], solid[-1]
    low, high = begin + first.b, begin + last.b + last.size - 1
    changes = []
    if not noise(words[:first.a], old_page, older):
        changes.append((" ".join(words[:first.a]), ""))
    for tag, a1, a2, b1, b2 in SequenceMatcher(None, words[first.a:last.a + last.size], tokens.words[low:high + 1], autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        before, now = words[first.a + a1:first.a + a2], tokens.words[low + b1:low + b2]
        page = page_at(tokens.starts[min(low + b1, len(tokens.starts) - 1)])
        if noise(before, old_page, older) and noise(now, page, tokens):
            continue
        changes.append((" ".join(before), " ".join(now)))
    if not noise(words[last.a + last.size:], old_page, older):
        changes.append((" ".join(words[last.a + last.size:]), ""))
    # Give back the edge words left out of the comparison: one of them may be the figure in the answer.
    low, high = max(0, low - 2), min(len(tokens.words) - 1, high + 2)
    return Passage(tokens.starts[low], tokens.ends[high], changes, len(words))


def new_runs(old: Tokens, new: Tokens, page_at, *, gap: int = 4) -> list[tuple[int, int]]:
    """Character spans of the newer document that are absent from the older one."""
    covered = [False] * len(new.words)
    for i in range(len(new.words) - _GRAM + 1):
        if tuple(new.words[i:i + _GRAM]) in old.index:
            for j in range(i, i + _GRAM):
                covered[j] = True
    runs: list[list[int]] = []
    for i, known in enumerate(covered):
        if known:
            continue
        if runs and i - runs[-1][1] <= gap:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    out = []
    for first, last in runs:
        words = new.words[first:last + 1]
        if _layout(words, page_at(new.starts[first]), new):
            continue
        out.append((new.starts[first], new.ends[last]))
    return out
