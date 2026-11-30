"""The reader's saved position for one book, and the position questions the bot asks of it.

The position lives in <data-dir>/<book>/reader.json ({"label", "scene", "order"}), apart from
cut/position.json, which every cut rebuild replaces. Only `move_to` writes it, and only after
the cut was rebuilt there; `fresh_cut` rebuilds a cut that drifted from it. A section past
the reader is never opened: `find_scenes` reads outputs only up to its limit.
"""

from __future__ import annotations

import difflib
import json
import os
import re
from pathlib import Path
from typing import Literal, NamedTuple

from core.brief import Position
from core.cut import (_POSITION, POSITION_FILE, _content_words, _matches, _story, ambiguous_line, build_cut, cut_dir,
                      parse_position, resolve_section)
from core.extract import Slot, _write_text, read_outputs
from core.split import load_approved
from core.validate import normalise

READER_FILE = "reader.json"
SENTENCE_WORDS = 20
LIMIT_HINT = 'give a section as the book prints it, or a rough percentage like "about 40%"'

_PERCENT = re.compile(r"(?:about|around|roughly|~)?\s*(\d{1,3}(?:\.\d+)?)\s*%", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?][\"'”’»)\]]*(?=\s|$)")
_QUOTE_TOKEN = re.compile(r"[^\W_]+(?:'[^\W_]+)*")
_SUFFIXES = ("ing", "ed", "es", "s", "e")
_FIND_SKIP = frozenset({"scene", "chapter", "part", "section"})
_QUOTE_WORDS = 6
_QUOTE_MIN_WORDS = 4


class Match(NamedTuple):
    label: str
    scene: int
    sentence: str  # the scene's sentence that best fits the description, from the book's own text


def _reader_path(data_dir: str | os.PathLike[str], book: str) -> Path:
    return Path(data_dir) / book / READER_FILE


def saved_position(data_dir: str | os.PathLike[str], book: str) -> Position | None:
    """The reader's saved position, or None before the first `move_to`."""
    path = _reader_path(data_dir, book)
    if not path.exists():
        return None
    saved = json.loads(path.read_text(encoding="utf-8"))
    return Position(saved["order"], saved["scene"])


def move_to(data_dir: str | os.PathLike[str], book: str, upto: Position) -> Path:
    """Rebuild cut/ at `upto`, then save `upto` as the reader's position; returns the cut.

    Raises what build_cut raises (a position the book does not have, one not indexed yet),
    and then nothing is saved.
    """
    cut = build_cut(data_dir, book, upto)
    label = json.loads((cut / POSITION_FILE).read_text(encoding="utf-8"))["label"]
    reader = {"label": label, "scene": upto.scene, "order": upto.order}
    _write_text(_reader_path(data_dir, book), json.dumps(reader, ensure_ascii=False, indent=2) + "\n")
    return cut


def fresh_cut(data_dir: str | os.PathLike[str], book: str) -> Position | None:
    """The saved position, with cut/ rebuilt at it when missing or at another position.

    A crash between the two writes of `move_to` leaves the cut ahead of the saved position;
    this is what puts it back. None, and no cut touched, before the first `move_to`.
    """
    saved = saved_position(data_dir, book)
    if saved is None:
        return None
    path = cut_dir(data_dir, book) / POSITION_FILE
    cut = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if cut is None or Position(cut["order"], cut["scene"]) != saved:
        build_cut(data_dir, book, saved)
    return saved


def _story_slot(approved: dict, label: str) -> Slot:
    """The story section `label` names (resolve_section); otherwise parse_position's own refusal."""
    try:
        return resolve_section(approved, label)
    except ValueError:
        parse_position(approved, f"{label.strip()} · 1")
        raise


def bare_section(approved: dict, text: str) -> str | None:
    """The story label `text` names, with no scene; None when it names a scene, no section, or
    more than one (parse_position then gives the reader the refusal)."""
    text = text.strip()
    if any(p.fullmatch(text) for p in _POSITION):
        return None
    found = _matches(approved, text)
    return found[0].section if len(found) == 1 else None


def section_edge(approved: dict, label: str, edge: Literal["start", "end"]) -> Position:
    """Scene 1 ("start") or the last scene ("end") of a story section.

    Raises ValueError with parse_position's text for an unknown or chapter-0 label.
    """
    slot = _story_slot(approved, label)
    if edge == "start":
        return Position(slot.order, 1)
    if edge == "end":
        return Position(slot.order, len(slot.scenes))
    raise ValueError(f"edge must be 'start' or 'end', not {edge!r}")


def relation(approved: dict, saved: Position, label: str) -> Literal["behind", "here", "past"]:
    """Where a named section lies against the reader's saved position, by running order.

    A chapter-0 label is behind: it is in every cut. Raises ValueError with parse_position's
    text for an unknown label.
    """
    if label.strip() in {u["label"] for u in approved["chapter0"]}:
        return "behind"
    order = _story_slot(approved, label).order
    if order < saved.order:
        return "behind"
    return "here" if order == saved.order else "past"


def limit_order(approved: dict, marker: str) -> int:
    """The running order a search may reach: for a percentage ("40%", "about 40%") the
    section holding that point of the story by word count, else the order of the story
    section `marker` names (resolve_section).

    Raises ValueError: ambiguous_line for a name that fits two sections, LIMIT_HINT for
    anything else.
    """
    marker = marker.strip()
    story = _story(approved)
    m = _PERCENT.fullmatch(marker)
    if m is None:
        found = _matches(approved, marker)
        if len(found) > 1:
            raise ValueError(ambiguous_line(approved))
        if not found:
            raise ValueError(LIMIT_HINT)
        return found[0].order
    if float(m[1]) > 100:
        raise ValueError(LIMIT_HINT)
    words = {u["order"]: u["words"] for u in approved["sections"]}
    target = sum(words[s.order] for s in story) * float(m[1]) / 100
    reached = 0
    for slot in story:
        reached += words[slot.order]
        if reached >= target:
            return slot.order
    return story[-1].order


def _opening(paragraphs: tuple[str, ...] | list[str]) -> str:
    """The first paragraph up to its first sentence end, single-spaced and uncapped."""
    if not paragraphs:
        return ""
    text = " ".join(paragraphs[0].split())
    end = _SENTENCE_END.search(text)
    return text[:end.end()] if end else text


def _sentences(paragraphs: tuple[str, ...] | list[str]) -> list[str]:
    out = []
    for paragraph in paragraphs:
        text = " ".join(paragraph.split())
        start = 0
        for end in _SENTENCE_END.finditer(text):
            out.append(text[start:end.end()].strip())
            start = end.end()
        if text[start:].strip():
            out.append(text[start:].strip())
    return out


def _stem(word: str) -> str:
    """A casefolded word with its first matching suffix stripped while 3+ letters stay, then a
    doubled final consonant undone, so killed, kills and killing all give kill. As in Porter,
    l, s and z stay doubled (kill, glass) and no s is stripped after another s."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3 and not (suffix == "s" and word.endswith("ss")):
            word = word[:-len(suffix)]
            break
    if len(word) >= 4 and word[-1] == word[-2] and word[-1] not in "aeiouylsz":
        word = word[:-1]
    return word


def _stems(text: str) -> set[str]:
    return {_stem(w) for w in _content_words(text)}


def _wanted(description: str) -> set[str]:
    """The description's content-word stems; words that say where the reader is are left out."""
    return {_stem(w) for w in _content_words(description) if w not in _FIND_SKIP}


def _name_hit(stem: str, name: str) -> bool:
    """Whether a description stem names `name`: equal, or sharing a 3+ letter prefix that is at
    most one letter short of the shorter word (zeta ~ zetty, ash ~ ashby)."""
    shared = len(os.path.commonprefix([stem, name]))
    return stem == name or (shared >= 3 and shared >= min(len(stem), len(name)) - 1)


def _hits(wanted: set[str], text_stems: set[str], name_words: set[str]) -> int:
    """One per wanted stem found among the text stems or naming one of the name words."""
    return sum(1 for w in wanted if w in text_stems or any(_name_hit(w, n) for n in name_words))


def _quote_words(text: str) -> list[str]:
    return _QUOTE_TOKEN.findall(normalise(text).casefold())


def _quotes_opening(description: str, paragraphs: tuple[str, ...] | list[str]) -> bool:
    """Whether the description quotes the scene's opening sentence, ignoring case and quote
    style: it holds the opening's first _QUOTE_WORDS words in a row, or, for an opening of
    _QUOTE_MIN_WORDS words or more, 90% of the opening's words in order, all inside one stretch
    of the description at most one word longer than the opening."""
    said = _quote_words(description)
    opening = _quote_words(_opening(paragraphs))
    head = opening[:_QUOTE_WORDS]
    if len(head) == _QUOTE_WORDS and any(said[i:i + _QUOTE_WORDS] == head for i in range(len(said) - _QUOTE_WORDS + 1)):
        return True
    if len(opening) < _QUOTE_MIN_WORDS:
        return False
    blocks = [b for b in difflib.SequenceMatcher(None, opening, said, autojunk=False).get_matching_blocks() if b.size]
    if not blocks or 10 * sum(b.size for b in blocks) < 9 * len(opening):
        return False
    return blocks[-1].b + blocks[-1].size - blocks[0].b <= len(opening) + 1


def best_sentence(paragraphs: tuple[str, ...] | list[str], wanted: set[str], names: set[str]) -> str:
    """The scene's sentence that best fits the description, from the book's own text.

    `wanted` holds the description's stems and `names` the scene's casefolded name words; a
    sentence scores as find_scenes scores a scene, ties go to the earlier sentence, and with no
    hit at all it is the opening sentence. A sentence over SENTENCE_WORDS words is cut to the
    window of that many words holding the most hits (the earliest on ties), with "…" on each
    cut side.
    """
    def score(text: str) -> int:
        return _hits(wanted, _stems(text), _content_words(text) & names)

    best, top = "", 0
    for sentence in _sentences(paragraphs):
        hits = score(sentence)
        if hits > top:
            best, top = sentence, hits
    if not top:
        return first_sentence(paragraphs)
    words = best.split()
    if len(words) <= SENTENCE_WORDS:
        return best
    flags = [score(w) > 0 for w in words]
    start = max(range(len(words) - SENTENCE_WORDS + 1), key=lambda s: sum(flags[s:s + SENTENCE_WORDS]))
    end = start + SENTENCE_WORDS
    return ("…" if start else "") + " ".join(words[start:end]) + ("…" if end < len(words) else "")


def first_sentence(paragraphs: tuple[str, ...] | list[str]) -> str:
    """The first paragraph up to its first sentence end, capped at SENTENCE_WORDS words."""
    words = _opening(paragraphs).split()
    if len(words) > SENTENCE_WORDS:
        return " ".join(words[:SENTENCE_WORDS]) + "…"
    return " ".join(words)


def find_scenes(data_dir: str | os.PathLike[str], book: str, description: str,
                lo: int, hi: int, n: int = 3) -> list[Match]:
    """At most `n` scenes of sections `lo`..`hi` (running order) that best fit a description.

    A description that quotes a scene's opening sentence (see _quotes_opening) returns only the
    scenes it quotes. Otherwise a scene scores one per distinct description word whose stem is
    among the stems of its indexed summary, events and opening sentence, or that names one of
    its characters or terms (see _name_hit). Zero scores are dropped, so is a scene under half
    the best score, and when the best is 2 or more so is every one-word hit; ties go to the
    earlier scene. Opens no output past `hi`, and returns no summary, only the label, the scene
    and its best-matching sentence (see best_sentence).
    """
    if not 1 <= lo <= hi:
        raise ValueError(f"bad search range {lo}..{hi}")
    approved = load_approved(data_dir, book)
    slots = {s.order: s for s in _story(approved) if lo <= s.order <= hi}
    if not slots:
        return []
    last = slots[max(slots)]
    _, sections = read_outputs(data_dir, book, approved, Position(last.order, len(last.scenes)))
    scenes = [(order, scene) for order, _, record in sections if order in slots for scene in record["scenes"]]

    quoted = sorted((order, scene["scene"]) for order, scene in scenes
                    if _quotes_opening(description, slots[order].scenes[scene["scene"] - 1]))
    if quoted:
        return [Match(slots[order].section, k, first_sentence(slots[order].scenes[k - 1])) for order, k in quoted[:n]]

    wanted = _wanted(description)
    scored: list[tuple[int, int, int]] = []
    names: dict[tuple[int, int], set[str]] = {}
    for order, scene in scenes:
        k = scene["scene"]
        key_names = _content_words(" ".join([*(c["name"] for c in scene["characters"]),
                                             *(t["term"] for t in scene["terms"])]))
        text = _stems(" ".join([scene["summary"], *scene["events"], _opening(slots[order].scenes[k - 1])]))
        score = _hits(wanted, text, key_names)
        if score:
            scored.append((-score, order, k))
            names[(order, k)] = key_names
    if not scored:
        return []
    best = -min(scored)[0]
    kept = [s for s in scored if 2 * -s[0] >= best and (best < 2 or -s[0] >= 2)]
    return [Match(slots[order].section, k, best_sentence(slots[order].scenes[k - 1], wanted, names[(order, k)]))
            for _, order, k in sorted(kept)[:n]]
