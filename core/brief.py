"""The brief-builder: a code-built view of the story up to a position, from validated records.

A section worker for section N gets Position(N, 0), so nothing of its own section; a recap
at "ch 6 · scene 3" gets Position(6, 3). Records past the position are ignored even if
passed in. It never sees split text.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import NamedTuple

RECENT_SECTIONS = 3
RECAP_KEY_MAX = 8
RECAP_WORDS_MAX = 400
CHAPTER0_LABEL = "chapter 0"
RECAP_WHOLE_BUDGET = 3000
RECAP_RECENT_BUDGET = 6500
RECAP_TOTAL_BUDGET = 12000  # must equal core.cut.READ_BUDGET; brief cannot import cut
EARLIER_NOTE = "(Some scene lines are left out here to fit; read the sections by name for more.)"

_SENTENCE_END = re.compile(r"[.!?][\"'”’»)]*(?=\s|$)")
_SENTENCE_BEFORE = re.compile(r"[.!?][\"'”’»)]*$")
_GLOSS_MARK = re.compile(r"[\"'”’]*[^\S\n]*[—–,(]")
_NAME_WORD = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*")
_TERMS_HEAD = "\n## Terms\n\n"
_TERM_LINE = re.compile(r"- \*\*(.+?)\*\*: (.*)")
_TAGS_AFTER = re.compile(r"(?:\s*\[[^\]]*\])+\s*$")
_NAME_GAP = re.compile(r"[^\S\n]+")
_GLOSS_END = re.compile(r"[—–,;()\n]|[.!?](?=\s|$)")
_CONTENT_WORD = re.compile(r"[^\W\d_]{3,}")
_GLOSS_STOP = frozenset(
    "the and for but nor yet with from into onto upon than then that this these those there where when "
    "which while who whom whose what its his her hers their them they she him are was were been being "
    "has have had not one also such very some any all out our you".split())


class Position(NamedTuple):
    order: int  # the section's running order; 0 = before section 1
    scene: int  # scenes 1..scene of that section are included; 0 = none


def _seen(label: str, scene: int, is_chapter0: bool) -> str:
    return label if is_chapter0 else f"{label} · scene {scene}"


def included_scenes(chapter0: dict | None, sections: list[tuple[int, str, dict]],
                    upto: Position) -> list[tuple[str, list[dict], bool]]:
    """(label, scenes, is_chapter0) for everything behind `upto`, in reading order.

    The one inclusion rule shared by the brief and the cut: chapter 0 once a story section
    has begun, every section before upto.order, and scenes 1..upto.scene of upto.order.
    A section with no included scene is left out; chapter 0 is labelled CHAPTER0_LABEL.
    """
    included: list[tuple[str, list[dict], bool]] = []
    if chapter0 is not None and upto.order >= 1:
        included.append((CHAPTER0_LABEL, chapter0["scenes"], True))
    for order, label, record in sorted(sections, key=lambda s: s[0]):
        if order < upto.order:
            scenes = record["scenes"]
        elif order == upto.order:
            scenes = [s for s in record["scenes"] if s["scene"] <= upto.scene]
        else:
            continue
        if scenes:
            included.append((label, scenes, False))
    return included


def build_brief(chapter0: dict | None, sections: list[tuple[int, str, dict]], upto: Position) -> dict:
    """{characters, glossary, recent, chapter0} over chapter 0 and everything before `upto`.

    `sections` items are (order, label, record). Chapter 0 counts only once a story section
    has begun (upto.order >= 1) and seeds the names for section 1.
    """
    included = included_scenes(chapter0, sections, upto)
    recent = [{"section": label, "scenes": [{"scene": s["scene"], "summary": s["summary"]} for s in scenes]}
              for label, scenes, is_chapter0 in included if not is_chapter0]

    characters: dict[str, dict] = {}
    glossary: dict[str, dict] = {}
    for label, scenes, is_chapter0 in included:
        for scene in scenes:
            for char in scene["characters"]:
                entry = characters.setdefault(char["name"], {"name": char["name"], "aka": []})
                if "aka" in char and char["aka"] not in entry["aka"]:
                    entry["aka"].append(char["aka"])
                entry["line"] = char["line"]
                entry["seen"] = _seen(label, scene["scene"], is_chapter0)
            for term in scene["terms"]:
                glossary[term["term"].casefold()] = {"term": term["term"], "meaning": term["meaning"]}

    return {
        "characters": sorted(characters.values(), key=lambda c: (c["name"].casefold(), c["name"])),
        "glossary": [glossary[k] for k in sorted(glossary)],
        "recent": recent[-RECENT_SECTIONS:],
        "chapter0": chapter0["scenes"][0]["summary"] if chapter0 is not None and upto.order >= 1 else None,
    }


def build_recap(chapter0: dict | None, sections: list[tuple[int, str, dict]], upto: Position,
                chapter0_labels: Sequence[str] = ()) -> dict:
    """{summaries, recent, key, terms}: the material a recap at `upto` is written from.

    `summaries` is every story section behind `upto` (chapter 0 left out); `recent` the last
    RECENT_SECTIONS of them in detail. `key` holds the brief's character entries for at most
    RECAP_KEY_MAX people who are the pov of a scene in `recent`, are named in the reader's own
    scene (the last one in `recent`), or appear in 2+ of its sections. A character is named
    when its entry starts with a capital letter ("Muriz", not "the soft-featured captive").
    Order: the pov of the reader's own scene first, then the people named in that scene, then
    the other povs, then by how many scenes of `recent` they appear in (a pov counts as
    appearing), ties by casefolded name then name.

    `terms` is every term behind `upto` as {term, meaning, tag}: the last distinct meaning
    (term identity is casefolded, the latest spelling shown) with the tag of the scene that
    set it. A chapter-0 term is tagged with `chapter0_labels`, the printed chapter-0 labels in
    split order, and left out when none are given, as it would have no valid citation.
    """
    included = included_scenes(chapter0, sections, upto)
    story = [(label, scenes) for label, scenes, is_chapter0 in included if not is_chapter0]
    summaries = [{"section": label, "scenes": [{"scene": s["scene"], "summary": s["summary"]} for s in scenes]}
                 for label, scenes in story]
    recent = [{"section": label,
               "scenes": [{"scene": s["scene"], "pov": s["pov"], "summary": s["summary"], "events": s["events"]}
                          for s in scenes]}
              for label, scenes in story[-RECENT_SECTIONS:]]

    def names_in(scenes: list[dict]) -> set[str]:
        return {c["name"] for s in scenes for c in s["characters"]} | {s["pov"] for s in scenes if s["pov"]}

    povs = {s["pov"] for _, scenes in story[-RECENT_SECTIONS:] for s in scenes if s["pov"]}
    sections_of: dict[str, int] = {}
    scenes_of: dict[str, int] = {}
    for _, scenes in story[-RECENT_SECTIONS:]:
        for name in names_in(scenes):
            sections_of[name] = sections_of.get(name, 0) + 1
        for s in scenes:
            for name in names_in([s]):
                scenes_of[name] = scenes_of.get(name, 0) + 1
    characters = build_brief(chapter0, sections, upto)["characters"]
    own_scene = story[-1][1][-1] if story else None
    current_pov = own_scene["pov"] if own_scene else None
    own_named = {c["name"] for c in own_scene["characters"] if c["name"][:1].isupper()} if own_scene else set()
    eligible = [c for c in characters
                if c["name"] in povs or c["name"] in own_named or sections_of.get(c["name"], 0) >= 2]
    key = sorted(eligible, key=lambda c: (c["name"] != current_pov, c["name"] not in own_named,
                                          c["name"] not in povs, -scenes_of.get(c["name"], 0),
                                          c["name"].casefold(), c["name"]))
    key = key[:RECAP_KEY_MAX]

    terms: dict[str, dict] = {}
    for label, scenes, is_chapter0 in included:
        if is_chapter0 and not chapter0_labels:
            continue
        for s in scenes:
            tag = _chapter0_tag(chapter0_labels) if is_chapter0 else _cite(label, s["scene"])
            for t in s["terms"]:
                entry = terms.get(t["term"].casefold())
                if entry is None or entry["meaning"] != t["meaning"]:
                    terms[t["term"].casefold()] = {"term": t["term"], "meaning": t["meaning"], "tag": tag}
                else:
                    entry["term"] = t["term"]
    return {"summaries": summaries, "recent": recent, "key": key,
            "terms": [terms[k] for k in sorted(terms)]}


def render_brief(brief: dict) -> str:
    """The brief as Markdown for a worker prompt or a recap."""
    parts: list[str] = []
    if brief["chapter0"]:
        parts.append(f"### Chapter 0\n\n{brief['chapter0']}")
    if brief["characters"]:
        lines = []
        for c in brief["characters"]:
            aka = f" (also: {', '.join(c['aka'])})" if c["aka"] else ""
            lines.append(f"- **{c['name']}**{aka}: {c['line']} ({c['seen']})")
        parts.append("### Characters\n\n" + "\n".join(lines))
    if brief["glossary"]:
        parts.append("### Glossary\n\n" + "\n".join(f"- **{g['term']}**: {g['meaning']}" for g in brief["glossary"]))
    if brief["recent"]:
        blocks = []
        for r in brief["recent"]:
            scenes = "\n".join(f"- scene {s['scene']}: {s['summary']}" for s in r["scenes"])
            blocks.append(f"#### {r['section']}\n\n{scenes}")
        parts.append("### Recent sections\n\n" + "\n\n".join(blocks))
    return "\n\n".join(parts) if parts else "(empty: this is the start of the book)"


def _first_sentence(text: str) -> str:
    text = " ".join(text.split())
    end = _SENTENCE_END.search(text)
    return text[:end.end()] if end else text


def _cite(label: str, scene: int) -> str:
    return f"[{label} · {scene}]"


def _chapter0_tag(labels: Sequence[str]) -> str:
    """The same form as core.merge.chapter0_tag, which this module cannot import."""
    return " ".join(f"[{label}]" for label in labels)


def _term_pattern(term: str, flags: re.RegexFlag = re.IGNORECASE) -> re.Pattern[str]:
    words = r"\s+".join(re.escape(word) for word in term.split())
    return re.compile(rf"(?<![^\W_]){words}(?:s|es|'s|’s)?(?![^\W_])", flags)


def terms_in(texts: list[str], terms: list[dict]) -> list[dict]:
    """The `terms` whose "term" appears in `texts`, ordered by first appearance: every term
    found in texts[0] first, in the order they occur there, then texts[1], and so on.

    A term appears when it occurs in any case, on word boundaries, with any whitespace
    between its words and an optional plural or possessive ending (s, es, 's, ’s) on the
    last one: "Domne" appears in "the DOMNES' rule", "burn" does not in "sunburnt".
    """
    found: list[tuple[int, int, dict]] = []
    for term in terms:
        pattern = _term_pattern(term["term"])
        for i, text in enumerate(texts):
            match = pattern.search(text)
            if match:
                found.append((i, match.start(), term))
                break
    found.sort(key=lambda f: (f[0], f[1]))
    return [term for _, _, term in found]


def render_terms(terms: list[dict], room: int) -> str:
    """`- **term**: meaning tag` per term, in order, stopping at the first line that would take
    the text past `room` characters; "" when none fits."""
    lines: list[str] = []
    used = -1
    for t in terms:
        line = f"- **{t['term']}**: {t['meaning']} {t['tag']}"
        if used + 1 + len(line) > room:
            break
        lines.append(line)
        used += 1 + len(line)
    return "\n".join(lines)


def listed_terms(material: str) -> list[str]:
    """The `**term**` names of the `## Terms` block of rendered recap material, in order; []
    when it has none. The block is the one the recap-reader is given."""
    _, found, block = material.partition(_TERMS_HEAD)
    return [m[1] for line in block.splitlines() if (m := _TERM_LINE.match(line))] if found else []


def term_lines(material: str) -> dict[str, str]:
    """Each listed_terms name of `material` mapped to its meaning, the citation tags at the end
    of its line left out; in the same order. {} when there is no Terms block."""
    _, found, block = material.partition(_TERMS_HEAD)
    if not found:
        return {}
    return {m[1]: _TAGS_AFTER.sub("", m[2]) for line in block.splitlines() if (m := _TERM_LINE.match(line))}


def _word_pattern(word: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![^\W_]){re.escape(word)}(?![^\W_])")


def stray_names(draft: str, key: list[dict], characters: list[dict], material: str) -> list[tuple[str, str]]:
    """The `characters` outside `key` that `draft` names, as (word, name) pairs.

    `word` is the name word as it stands in `draft`, `name` the person's main name. There is
    one pair per distinct word, in order of first use, so a person named by several words
    comes back once for each, and a word two of them share comes back once for each of them.

    Only named entries count (starting with a capital letter; "the ecclesiarch" is a role).
    A name word is a capitalised word of the entry's name or aka, matched case-sensitively as
    a whole word ("Tariq's" names Assan Tariq, "tariq" and "Tariqs" do not). A word is not a
    name word when it is also a word of someone in `key`, a word of a term listed in
    `material`'s Terms block (unglossed_terms owns those), or when `material` uses it in
    lowercase as an ordinary word ("Lord" in "Lord Governor Orbiton" when the material says
    "the lord governor"). `draft` is expected with its citations already stripped.
    """
    def words(c: dict) -> list[str]:
        return [w for field in (c["name"], *c["aka"]) for w in _NAME_WORD.findall(field)]

    in_play = {c["name"] for c in key}
    taken = {w for c in key for w in words(c)}
    taken |= {w for term in listed_terms(material) for w in _NAME_WORD.findall(term)}
    found: list[tuple[int, str, str]] = []
    for c in characters:
        if c["name"] in in_play or not c["name"][:1].isupper():
            continue
        found += [(m.start(), c["name"], w) for w in set(words(c))
                  if w[:1].isupper() and w not in taken and not _word_pattern(w.lower()).search(material)
                  if (m := _word_pattern(w).search(draft))]
    return [(word, name) for _, name, word in sorted(found)]


def _content_words(text: str) -> set[str]:
    return {w for w in _CONTENT_WORD.findall(text.casefold()) if w not in _GLOSS_STOP}


def _same_word(a: str, b: str) -> bool:
    n = min(len(a), len(b), 5)
    return a[:n] == b[:n]


def unglossed_terms(draft: str, meanings: dict[str, str]) -> list[str]:
    """The terms of `meanings` (term -> its Terms line meaning) whose first use in `draft` is
    not glossed. In order of first use; a term `draft` never uses is not returned.

    A use runs on over the name it opens: the capitalised words and numbers that follow on
    the same line, spaces between ("Sietch Tabr", "Zontal 10", "Vertic Two-One-Seven"). The
    gloss comes right after that whole use: an em or en dash, a comma or an opening round
    bracket (closing quotation marks and spaces allowed before it: "'the adept' — a
    trainee"), then words up to the next dash, comma, bracket,
    semicolon, sentence end or line end, so a gloss is cut at its own first comma ("a dark,
    crowded level" is read as "a dark"). It counts only when one of those words, other than
    a word of the use itself, shares a word with the term's meaning or with the meaning of
    a listed term inside the term's own match ("sietch" in "Sietch Tabr"), never a later
    term in the same name. Words match case-insensitively on their first five letters (the
    whole word when shorter), and short and function words are ignored. So "Tensouth Low,
    where ninety died" leaves "Low" unglossed, and a gloss before the name does not count.

    A term matches as in terms_in, except that a capitalised term matches case-sensitively
    (it counts only where written with its capital: "Hive" is not used in "a hive of bees").
    These are not uses: a one-word capitalised term at the start of a sentence or line
    without a gloss that counts ("Over drinks"), and a match lying inside a longer match of
    another listed term ("sietch" in "Sietch Tabr"). A sentence-start match followed by a
    gloss that counts is a glossed use ("Muad'Dib, the dead religious leader, ..."). A term
    first used inside another term's gloss still needs its own.
    """
    def pattern(term: str) -> re.Pattern[str]:
        return _term_pattern(term, re.NOFLAG if term[:1].isupper() else re.IGNORECASE)

    spans = {term: [m.span() for m in pattern(term).finditer(draft)] for term in meanings}

    def opens_sentence(term: str, start: int) -> bool:
        if " " in term.strip() or not term[:1].isupper():
            return False
        head = draft[:start]
        before = head.rstrip()
        return not before or "\n" in head[len(before):] or bool(_SENTENCE_BEFORE.search(before))

    def contained(term: str, start: int, end: int) -> bool:
        return any(s <= start and end <= e and e - s > end - start
                   for other, found in spans.items() if other != term for s, e in found)

    def name_end(end: int) -> int:
        while (gap := _NAME_GAP.match(draft, end)) and (word := _NAME_WORD.match(draft, gap.end())) \
                and (word[0][0].isupper() or word[0][0].isdigit()):
            end = word.end()
        return end

    def glossed(term: str, start: int, end: int) -> bool:
        lines = [meanings[term]] + [meanings[other] for other, found in spans.items()
                                    if other != term and any(start <= s and e <= end for s, e in found)]
        end = name_end(end)
        mark = _GLOSS_MARK.match(draft, end)
        if not mark:
            return False
        stop = _GLOSS_END.search(draft, mark.end())
        gloss = draft[mark.end():stop.start() if stop else len(draft)]
        own = _content_words(draft[start:end])
        said = [w for w in _content_words(gloss) if not any(_same_word(w, o) for o in own)]
        meant = _content_words(" ".join(lines))
        return any(_same_word(w, m) for w in said for m in meant)

    unglossed: list[tuple[int, str]] = []
    for term in meanings:
        first = next(((s, e) for s, e in spans[term]
                      if not contained(term, s, e)
                      and (not opens_sentence(term, s) or glossed(term, s, e))), None)
        if first and not glossed(term, *first):
            unglossed.append((first[0], term))
    return [term for _, term in sorted(unglossed)]


def _cite_seen(seen: str) -> str:
    """`seen` as a citation; a chapter-0 line has no story citation, so it is named plainly."""
    label, sep, scene = seen.rpartition(" · scene ")
    return _cite(label, int(scene)) if sep else f"({seen})"


def _earlier_block(summaries: list[dict]) -> str:
    """One first-sentence line per scene for `summaries`, within RECAP_WHOLE_BUDGET.

    Over budget, no section is dropped: each keeps its first scene line, and the room left
    is shared evenly in reading order (a section's unspent share passes to the next), each
    section keeping its following lines in order while its share lasts, then EARLIER_NOTE
    is added. If one line per section is already over budget, that is what is returned.
    """
    if not summaries:
        return ""
    lines = [[f"- {_cite(s['section'], c['scene'])} {_first_sentence(c['summary'])}" for c in s["scenes"]]
             for s in summaries]
    heads = [f"### {s['section']}\n\n" for s in summaries]

    def render(counts: list[int], note: bool) -> str:
        body = "\n\n".join(h + "\n".join(ls[:n]) for h, ls, n in zip(heads, lines, counts))
        return f"{body}\n\n{EARLIER_NOTE}" if note else body

    full = render([len(ls) for ls in lines], False)
    if len(full) <= RECAP_WHOLE_BUDGET:
        return full
    counts = [min(1, len(ls)) for ls in lines]
    room = RECAP_WHOLE_BUDGET - len(render(counts, True))
    for i, ls in enumerate(lines):
        share = room // (len(lines) - i)
        while counts[i] < len(ls) and len(ls[counts[i]]) + 1 <= share:
            spent = len(ls[counts[i]]) + 1
            share -= spent
            room -= spent
            counts[i] += 1
    return render(counts, True)


def render_recap(recap: dict, position_line: str) -> str:
    """The recap material as text the bot writes from: `position_line` first, then the whole
    story (first sentence per scene), the recent sections in full and who is in play. Every
    scene line carries its citation, and no section header appears twice.

    Each block has its own budget. The whole-story block covers only the sections before the
    recent ones and is trimmed by _earlier_block to RECAP_WHOLE_BUDGET. The recent block
    (RECAP_RECENT_BUDGET) drops the event bullets of its oldest section first; once every
    event is gone it shortens its oldest scenes to their first sentence (cited, no pov),
    still under their own section header; if even that is over, it drops the oldest
    shortened lines, but always keeps the last scene. A section left with no line loses its
    header. Who is in play is never cut.

    Last comes `## Terms`: each of recap["terms"] that appears (terms_in) in the recent
    block, who is in play or the whole-story block, in that order of priority, given what
    is left of RECAP_TOTAL_BUDGET for the whole text; the terms that do not fit are dropped
    from the end. With no "terms" key, or none that appears or fits, there is no such block.
    """

    def recent_block(events_from: int, shortened: int, dropped: int) -> str:
        sections = []
        n = 0
        for i, r in enumerate(recap["recent"]):
            lines = []
            for c in r["scenes"]:
                n += 1
                if n <= dropped:
                    continue
                if n <= shortened:
                    lines.append(f"- {_cite(r['section'], c['scene'])} {_first_sentence(c['summary'])}")
                    continue
                pov = f"(pov: {c['pov']}) " if c["pov"] else ""
                lines.append(f"- {_cite(r['section'], c['scene'])} {pov}{c['summary']}")
                if i >= events_from:
                    lines += [f"  - {e}" for e in c["events"]]
            if lines:
                sections.append(f"### {r['section']}\n\n" + "\n".join(lines))
        return "\n\n".join(sections)

    sections_in = len(recap["recent"])
    scene_count = sum(len(r["scenes"]) for r in recap["recent"])
    all_but_last = max(scene_count - 1, 0)
    attempts = [(i, 0, 0) for i in range(sections_in + 1)]
    attempts += [(sections_in, n, 0) for n in range(1, scene_count)]
    attempts += [(sections_in, all_but_last, d) for d in range(1, scene_count)]
    chosen = next((a for a in attempts if len(recent_block(*a)) <= RECAP_RECENT_BUDGET),
                  (sections_in, all_but_last, all_but_last))
    recent = recent_block(*chosen)
    whole = _earlier_block(recap["summaries"][:len(recap["summaries"]) - sections_in])

    who = []
    for c in recap["key"]:
        aka = f" (also: {', '.join(c['aka'])})" if c["aka"] else ""
        who.append(f"- **{c['name']}**{aka}: {c['line']} {_cite_seen(c['seen'])}")

    parts = [position_line,
             "## The whole story, one line per scene\n\n" + whole,
             "## The latest sections in full\n\n" + recent,
             "## Who is in play\n\n" + "\n".join(who)]
    found = terms_in([recent, "\n".join(who), whole], recap.get("terms", []))
    if found:
        head = "## Terms\n\n"
        room = RECAP_TOTAL_BUDGET - len("\n\n".join(parts)) - len("\n\n" + head) - len("\n")
        lines = render_terms(found, room)
        if lines:
            parts.append(head + lines)
    return "\n\n".join(parts) + "\n"


def recap_words(posted: str) -> int:
    """The words of a posted recap after its first line, closing line included. The bot's check
    and the scorer both count with this, against RECAP_WORDS_MAX."""
    return len(posted.strip().partition("\n")[2].split())
