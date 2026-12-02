"""The cut: the merge up to the reader's position, written to <data-dir>/<book>/cut/, and the
code check on an answer drawn from it.

    python -m core.cut build <book> <position> [--data-dir DIR]
    python -m core.cut check <book> [--data-dir DIR]        (the answer on stdin)

`build` parses the position against the approved split, refuses one whose sections are not
all indexed yet, rebuilds cut/ from scratch (characters.md, glossary.md, timeline.md,
position.json) and prints one JSON line, {"cut", "line"} (absolute cut path, the answer's
opening line). `check` reads the position from cut/position.json and prints one error per
line to stderr.

Exit codes: build 0 written; check 0 passed, 1 failed; both 2 on a missing or unapproved
split, a bad position, an index still in progress, or (check) no cut yet.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

from core.brief import CHAPTER0_LABEL, Position, render_terms, terms_in
from core.extract import Slot, read_outputs, slots
from core.merge import merge, render_characters, render_glossary, render_timeline
from core.split import DEFAULT_DATA_DIR, SplitNotApproved, load_approved

FALLBACK = "That's not in what you've read so far."
POSITION_FILE = "position.json"

_POSITION = (
    re.compile(r"(?P<label>.+?)\s*·\s*(?:scene\s+)?(?P<scene>\d+)"),
    re.compile(r"(?P<label>.+?)\s+scene\s+(?P<scene>\d+)"),
    re.compile(r"(?P<label>.+?)/(?P<scene>\d+)"),
)
_NUMBERED_LABEL = re.compile(r"(ch |§)(\d+)")
_NUMBER_FORM = re.compile(r"(?:(chapter|ch\.?)|(section|§))?\s*(\d+)")
_EDGE_PUNCTUATION = ".,:;!?\"'“”‘’"
_CITATION = re.compile(r"\[([^\[\]]*)\]")
_CITATION_WITH_SPACE = re.compile(r"[ \t]*\[[^\[\]]*\]")
_SPACE_BEFORE_CLOSE = re.compile(r"[ \t]+([,.;:!?)])")
_SPACE_RUN = re.compile(r"[ \t]{2,}")
_WORD = re.compile(r"[^\W_]+")
_STOPWORDS = frozenset("""
    the and for are but not you all any can had has her him his how its may our out she
    was who why did does what when where which while with this that than then them they
    there their these those from have into just like more most much only over some such
    very were will would could should about after again also been before being both each
    here other said says your whom whose
""".split())
READ_BUDGET = 12000
READ_TERMS_ROOM = 1500
_LEADING_TAGS = re.compile(r"- ((?:\[[^\[\]]*\] ?)+) ?(.*)", re.DOTALL)
MORE_NOTE = "(More matched than fits here; ask about something narrower.)"


def cut_dir(data_dir: str | os.PathLike[str], book: str) -> Path:
    return Path(data_dir) / book / "cut"


def position_line(label: str, scene: int) -> str:
    return f"Up to {label} · scene {scene}:"


def _story(approved: dict) -> list[Slot]:
    return [s for s in slots(approved) if not s.chapter0]


def _chapter0_labels(approved: dict) -> list[str]:
    return [u["label"] for u in approved["chapter0"]]


def _example(label: str) -> str:
    return f'give it as "{label} · scene <k>"'


def _normal(text: str) -> str:
    """`text` casefolded and single-spaced, each word stripped of edge punctuation."""
    words = (w.strip(_EDGE_PUNCTUATION) for w in text.casefold().split())
    return " ".join(w for w in words if w)


def _scheme(label: str) -> tuple[str, int | None]:
    """A story label's naming scheme ("ch", "§" or "titled") and its number when numbered."""
    m = _NUMBERED_LABEL.fullmatch(label)
    return (m[1].strip(), int(m[2])) if m else ("titled", None)


def _schemes(approved: dict) -> dict[str, list[Slot]]:
    """Story slots by scheme, main scheme first: most sections; ties go to a numbered scheme,
    then to the scheme that starts earlier."""
    groups: dict[str, list[Slot]] = {}
    for slot in _story(approved):
        groups.setdefault(_scheme(slot.section)[0], []).append(slot)
    return dict(sorted(groups.items(), key=lambda g: (-len(g[1]), g[0] == "titled", g[1][0].order)))


def main_scheme_first(approved: dict) -> str:
    """The first label of the book's main scheme: the example every refusal gives."""
    return next(iter(_schemes(approved).values()))[0].section


def scheme_line(approved: dict) -> str:
    """One reader-facing line on how the book names its sections. It names the first label of
    each numbered scheme and never a title, except in a book with titles only, where the
    example has to be one."""
    groups = _schemes(approved)
    parts = []
    for name, group in groups.items():
        if name == "titled":
            parts.append(f"{'the other ' if parts else ''}sections go by the title the book prints")
        else:
            noun = "chapters" if name == "ch" else "sections"
            parts.append(f"{noun} go by number, like {group[0].section}")
    head = "; ".join(parts)
    head = head[:1].upper() + head[1:]
    example = f"{main_scheme_first(approved)} · scene 1"
    if list(groups) == ["titled"]:
        return f"{head}; add the scene too, like {example}."
    return f"{head}. Add the scene too, like {example}."


def _ask_again(approved: dict) -> str:
    return f"Name it the way the book heads it, like {main_scheme_first(approved)} · scene 1."


def miss_line(approved: dict) -> str:
    return f"I can't find that section. {_ask_again(approved)}"


def ambiguous_line(approved: dict) -> str:
    return f"That could be more than one section. {_ask_again(approved)}"


def _heading_keys(unit: dict) -> set[str]:
    """The normalised names a story unit answers to: its label, its printed title and subtitle,
    and either of the first two followed by the subtitle. Never an epigraph or its source."""
    titles = [h["text"] for h in unit["heading"] if h["role"] == "title"]
    subtitles = [h["text"] for h in unit["heading"] if h["role"] == "subtitle"]
    names = {unit["label"], *titles, *subtitles}
    names |= {f"{name} {sub}" for name in (unit["label"], *titles) for sub in subtitles}
    return {_normal(name) for name in names}


def _matches(approved: dict, text: str) -> list[Slot]:
    """The story slots `text` names, from the first tier with a hit: the exact label, then a
    number form (`chapter 4`, `ch4`, `§ 12`, `section 12`, a bare `4` in any numbered scheme),
    then a printed heading. More than one slot means `text` is ambiguous."""
    story = _story(approved)
    text = text.strip()
    exact = [s for s in story if s.section == text]
    if exact:
        return exact
    normal = _normal(text)
    m = _NUMBER_FORM.fullmatch(normal)
    if m:
        wanted = {"ch"} if m[1] else {"§"} if m[2] else {"ch", "§"}
        found = [s for s in story if _scheme(s.section) in {(w, int(m[3])) for w in wanted}]
        if found:
            return found
    keys = {u["order"]: _heading_keys(u) for u in approved["sections"]}
    return [s for s in story if normal in keys[s.order]]


def resolve_section(approved: dict, text: str) -> Slot:
    """The one story section `text` names, by label or printed heading (see _matches).

    Raises ValueError with miss_line when nothing matches and ambiguous_line when two
    sections do; neither repeats the reader's text or lists a section.
    """
    found = _matches(approved, text)
    if len(found) == 1:
        return found[0]
    raise ValueError(ambiguous_line(approved) if found else miss_line(approved))


def parse_position(approved: dict, text: str) -> Position:
    """Position from `<section> · scene <k>`, `<section> · <k>`, `<section> scene <k>` or
    `<section>/<k>`, the section named as resolve_section takes it; k must be one of its scenes.

    An exact label always means that section, so label forms resolve as they always have.
    Raises ValueError: "which scene?" for a bare section, a scene it does not have, or a
    chapter-0 unit; otherwise miss_line or ambiguous_line, which never list the sections.
    """
    text = text.strip()
    named = [(m["label"].strip(), int(m["scene"])) for p in _POSITION if (m := p.fullmatch(text))]
    ambiguous = False
    for label, k in named:
        found = _matches(approved, label)
        if len(found) == 1:
            slot = found[0]
            if not 1 <= k <= len(slot.scenes):
                raise ValueError(f"which scene? {slot.section} has no scene {k}; {_example(slot.section)}")
            return Position(slot.order, k)
        ambiguous = ambiguous or len(found) > 1
    found = _matches(approved, text)
    if len(found) == 1:
        raise ValueError(f"which scene? {_example(found[0].section)}")
    ambiguous = ambiguous or len(found) > 1
    label = named[0][0] if named else text
    if label in {*_chapter0_labels(approved), CHAPTER0_LABEL}:
        raise ValueError("which scene? a position is a story section and a scene; "
                         f"{_example(main_scheme_first(approved))}")
    raise ValueError(ambiguous_line(approved) if ambiguous else miss_line(approved))


def _slot_at(approved: dict, upto: Position) -> Slot:
    for slot in _story(approved):
        if slot.order == upto.order:
            if not 1 <= upto.scene <= len(slot.scenes):
                raise ValueError(f"which scene? {slot.section} has no scene {upto.scene}")
            return slot
    raise ValueError(f"unknown section at order {upto.order}")


def build_cut(data_dir: str | os.PathLike[str], book: str, upto: Position) -> Path:
    """Rebuild cut/ at `upto` from the saved outputs; returns the cut directory.

    Raises ValueError for a position the book does not have, a label holding a square
    bracket (it would break citation parsing), or a section at or before `upto` not yet
    indexed ("still indexing, at <label>").
    """
    approved = load_approved(data_dir, book)
    slot = _slot_at(approved, upto)
    labels = _chapter0_labels(approved)
    for label in [*labels, *(s.section for s in _story(approved))]:
        if "[" in label or "]" in label:
            raise ValueError(f"label {label!r} holds a square bracket, which citations reserve")
    chapter0, sections = read_outputs(data_dir, book, approved, upto)
    if labels and chapter0 is None:
        raise ValueError(f"still indexing, at {labels[0]}")
    done = {order for order, _, _ in sections}
    for s in _story(approved):
        if s.order <= upto.order and s.order not in done:
            raise ValueError(f"still indexing, at {s.section}")

    merged = merge(chapter0, sections, upto, labels)
    position = {"book": book, "label": slot.section, "scene": upto.scene, "order": upto.order,
                "line": position_line(slot.section, upto.scene), "chapter0_labels": labels}
    files = {
        "characters.md": render_characters(merged),
        "glossary.md": render_glossary(merged),
        "timeline.md": render_timeline(merged),
        POSITION_FILE: json.dumps(position, ensure_ascii=False, indent=2) + "\n",
    }
    cut = cut_dir(data_dir, book)
    cut.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=cut.parent, prefix=".cut-"))
    try:
        for name, text in files.items():
            (tmp / name).write_text(text, encoding="utf-8")
        if cut.exists():
            shutil.rmtree(cut)
        os.replace(tmp, cut)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            shutil.rmtree(tmp)
        raise
    return cut


def check_answer(answer: str, approved: dict, upto: Position) -> list[str]:
    """The errors in an answer at `upto`; empty means it passes.

    The first line must be the position line. Every `[...]` after it must be a chapter-0
    label or `<story label> · <scene>` at or behind the reader. A section past the reader is
    reported before its scene count is looked at, and a later scene of the reader's own section
    before the scene range, so no error reveals how much of the book is left.
    An answer with no citation must be exactly FALLBACK after the first line.
    """
    slot = _slot_at(approved, upto)
    labels = _chapter0_labels(approved)
    story = {s.section: s for s in _story(approved)}
    expected = position_line(slot.section, upto.scene)
    first, _, body = answer.strip().partition("\n")
    body = body.strip()
    errors = []
    if first.rstrip() != expected:
        errors.append(f"the first line must be exactly {expected!r}")
    hint = "cite [<section> · <scene>]" + (f" or a chapter-0 label: {', '.join(f'[{x}]' for x in labels)}"
                                           if labels else "")
    citations = _CITATION.findall(body)
    for cited in citations:
        if cited in labels:
            continue
        label, sep, k = cited.rpartition(" · ")
        if not sep or not (k.isascii() and k.isdigit()) or label not in story:
            errors.append(f"[{cited}]: unknown citation; {hint}")
        elif story[label].order > upto.order:
            errors.append(f"[{cited}]: a section past the reader's")
        elif story[label].order == upto.order and int(k) > upto.scene:
            errors.append(f"[{cited}]: a scene past the reader's")
        elif not 1 <= int(k) <= len(story[label].scenes):
            errors.append(f"[{cited}]: a scene the section doesn't have")
    if FALLBACK in body and body != FALLBACK:
        errors.append(f"the fallback must be the whole answer after the first line: {FALLBACK!r}")
    elif not citations and body != FALLBACK:
        errors.append(f"no citation: every fact needs one, or the answer must be exactly {FALLBACK!r}")
    return list(dict.fromkeys(errors))


def citations(answer: str) -> list[tuple[str, int | None]]:
    """Every `[...]` in an answer, in order, as (label, scene).

    `[<label> · <k>]` gives (label, k); anything else, a chapter-0 label included, gives
    (the bracket's text, None). Nothing is checked against a book.
    """
    out: list[tuple[str, int | None]] = []
    for cited in _CITATION.findall(answer):
        label, sep, k = cited.rpartition(" · ")
        if sep and k.isascii() and k.isdigit():
            out.append((label, int(k)))
        else:
            out.append((cited, None))
    return out


def strip_citations(text: str) -> str:
    """`text` with every `[...]` removed and the spacing tidied, as a checked recap is posted.

    Each bracket goes with the spaces before it, a space left before `, . ; : ! ? )` is
    dropped, runs of spaces inside a line collapse to one and line ends are stripped; a
    line's own indent and every line break, line 1 included, are kept. A stray `[` or `]`
    that is not part of a pair stays. Nothing is checked against a book.
    """
    out = []
    for line in text.split("\n"):
        body = line.lstrip()
        body = _CITATION_WITH_SPACE.sub("", body).lstrip()
        body = _SPACE_BEFORE_CLOSE.sub(r"\1", body)
        body = _SPACE_RUN.sub(" ", body).rstrip()
        out.append(line[:len(line) - len(line.lstrip())] + body if body else "")
    return "\n".join(out)


def _content_words(text: str) -> set[str]:
    """The distinct words of 3+ characters in `text`, casefolded, common function words left out."""
    return {w for w in (m.casefold() for m in _WORD.findall(text)) if len(w) >= 3 and w not in _STOPWORDS}


def _blocks(markdown: str) -> list[tuple[str, list[str]]]:
    """(heading, entries) per `## ` block of a rendered cut file; an entry is a `- ` line
    joined with the indented lines under it."""
    blocks: list[tuple[str, list[str]]] = []
    for line in markdown.splitlines():
        if line.startswith("## "):
            blocks.append((line[3:], []))
        elif blocks and line.startswith("- "):
            blocks[-1][1].append(line)
        elif blocks and blocks[-1][1] and line.startswith("  "):
            blocks[-1][1][-1] += "\n" + line
    return blocks


def read_cut(data_dir: str | os.PathLike[str], book: str, words: Iterable[str],
             section: str | None = None, budget: int = READ_BUDGET) -> str:
    """The parts of the reader's cut a question needs, as text; line 1 is the position line.

    Heals the cut against the saved position first (core.reader.fresh_cut), then reads only
    files inside cut/. Kept, in this order until `budget` characters: the timeline of the
    reader's own section and of `section`, whole; every character and glossary block whose
    heading holds a query word; every other timeline entry (scene line with its events)
    holding one. Matching is case-insensitive on substrings. When that does not all fit, it
    is packed again with READ_TERMS_ROOM held back.

    Then `# Terms`: each glossary term that appears (core.brief.terms_in) in the text kept,
    and whose block the `# Glossary` part does not already print, with its newest meaning
    (the cut stops at the position) and that meaning's tag, in order of first appearance,
    dropped from the end when out of room. When anything does not fit, the text ends with
    MORE_NOTE. Raises ValueError with no saved position, or for a `section` that is not in
    the cut (past the reader, or unknown: never said which).
    """
    from core.reader import fresh_cut  # core.reader imports this module

    if fresh_cut(data_dir, book) is None:
        raise ValueError("no position yet: say where you are in the book first")
    cut = cut_dir(data_dir, book)
    position = json.loads((cut / POSITION_FILE).read_text(encoding="utf-8"))
    query = _content_words(" ".join(words))

    def hit(text: str) -> bool:
        folded = text.casefold()
        return any(q in folded for q in query)

    timeline = _blocks((cut / "timeline.md").read_text(encoding="utf-8"))
    whole = {position["label"]}
    if section is not None:
        asked = section.strip()
        try:
            section = resolve_section(load_approved(data_dir, book), asked).section
        except ValueError:
            section = asked  # a chapter-0 label, or a miss the check below refuses
        if not any(section == heading or section in heading.split(", ") for heading, _ in timeline):
            raise ValueError(f"{asked!r} is not in what you've read so far")
        whole.add(section)

    def is_whole(heading: str) -> bool:
        return heading in whole or any(label in whole for label in heading.split(", "))

    glossary = _blocks((cut / "glossary.md").read_text(encoding="utf-8"))
    groups: list[tuple[str, list[str]]] = [
        ("# Timeline (whole sections)", [f"## {h}\n" + "\n".join(e) for h, e in timeline if is_whole(h)])]
    for title, blocks in (("# Characters", _blocks((cut / "characters.md").read_text(encoding="utf-8"))),
                          ("# Glossary", glossary)):
        groups.append((title, [f"## {h}\n" + "\n".join(e) for h, e in blocks if hit(h)]))
    groups.append(("# Timeline (matching scenes)", [
        f"## {h}\n" + "\n".join(hits) for h, e in timeline
        if not is_whole(h) and (hits := [x for x in e if hit(x)])]))
    flat = [(title, block) for title, blocks in groups for block in blocks]

    def pack(limit: int) -> tuple[str, int]:
        out, last = position["line"], None
        for n, (title, block) in enumerate(flat):
            piece = ("\n\n" + title if title != last else "") + "\n\n" + block
            if len(out) + len(piece) > limit:
                return out, n
            out, last = out + piece, title
        return out, len(flat)

    room = budget - len(MORE_NOTE) - 2
    out, packed = pack(room)
    if packed < len(flat):
        out, packed = pack(room - READ_TERMS_ROOM)
    printed = {block for title, block in flat[:packed] if title == "# Glossary"}

    terms = []
    for h, e in glossary:
        match = _LEADING_TAGS.fullmatch(e[-1]) if e else None
        if match and f"## {h}\n" + "\n".join(e) not in printed:
            terms.append({"term": h, "meaning": match.group(2), "tag": match.group(1).strip()})
    found = terms_in([out[len(position["line"]):]], terms)
    title = "\n\n# Terms\n\n"
    lines = render_terms(found, room - len(out) - len(title))
    if lines:
        out += title + lines
    if packed < len(flat) or len(found) > len(lines.splitlines()):
        return out + "\n\n" + MORE_NOTE
    return out + "\n"


def _build(book: str, position: str, data_dir: Path) -> int:
    approved = load_approved(data_dir, book)
    upto = parse_position(approved, position)
    cut = build_cut(data_dir, book, upto)
    line = position_line(_slot_at(approved, upto).section, upto.scene)
    print(json.dumps({"cut": str(cut.resolve()), "line": line}, ensure_ascii=False))
    return 0


def _check(book: str, data_dir: Path) -> int:
    path = cut_dir(data_dir, book) / POSITION_FILE
    if not path.exists():
        raise FileNotFoundError(f"{path}: no cut yet; run build first")
    saved = json.loads(path.read_text(encoding="utf-8"))
    errors = check_answer(sys.stdin.read(), load_approved(data_dir, book), Position(saved["order"], saved["scene"]))
    for e in errors:
        print(e, file=sys.stderr)
    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m core.cut", description="Cut a book's index at a position.")
    sub = parser.add_subparsers(dest="command", required=True)
    bld = sub.add_parser("build", help="rebuild cut/ at the position and print where it is")
    bld.add_argument("book")
    bld.add_argument("position", help='e.g. "ch 6 · scene 3", "ch 6 · 3", "ch 6 scene 3" or "ch 6/3"')
    bld.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="parent of the per-book folders")
    chk = sub.add_parser("check", help="check the answer on stdin; exit 0 passed, 1 failed")
    chk.add_argument("book")
    chk.add_argument("--data-dir", default=DEFAULT_DATA_DIR)
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir)
    try:
        if args.command == "build":
            return _build(args.book, args.position, data_dir)
        return _check(args.book, data_dir)
    except (FileNotFoundError, SplitNotApproved, ValueError) as e:
        print(e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
