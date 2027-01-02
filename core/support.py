"""Pair each sentence of a recap draft with the material lines it cites, so a model can be
asked, per pair, whether those lines say what the sentence says."""

import json
import re
from collections.abc import Collection
from pathlib import Path

from core.brief import terms_in
from core.cut import citations, strip_citations

RECAP_CLOSING = "Ask me about anyone else."
SUPPORT_INSTRUCTIONS = Path(__file__).resolve().parent.parent / "prompts" / "recap-support.md"

_OPENING_WORDS = 6
_TOKEN = re.compile(r"\[[^\[\]]*\]|[.!?][\"'”’»)]*(?=\s|$|\[)")
_TAGS = re.compile(r"(?:\s*\[[^\[\]]*\])*")
_ABBREVIATION_END = re.compile(
    r"(?:^|\s)[\"'“‘(]*(?:Mr|Mrs|Ms|Mx|Dr|St|Mt|Prof|Rev|Fr|Hon|Capt|Col|Gen|Lt|Sgt|Cmdr|Adm|Maj)\.$"
)
_LOWERCASE_START = re.compile(r"[\"'“‘(«]*[a-z]")
_HAS_WORD = re.compile(r"\w")
_NAME_WORD = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*")
_UNSUPPORTED = re.compile(r'sentence (\d+) \(".*"\) says more than ')
# The whole end of the half-sentence error: an unsupported one, which carries the model's own words, ends otherwise.
_NOT_FULL = ("is not a full sentence: give it its own subject and main verb, from its cited lines, "
             "or join it to the sentence beside it")
_TERM_LINE = re.compile(r"- \*\*(.+?)\*\*: ")


def _split_line(line: str) -> list[str]:
    """`line` cut after each sentence end; citations right after an end mark stay with the
    sentence before it, and no end mark inside `[...]` counts."""
    pieces: list[str] = []
    start = 0
    for m in _TOKEN.finditer(line):
        if m.group().startswith("["):
            continue
        if line.endswith("...", 0, m.start() + 1) and line[m.end():].lstrip()[:1] not in ("", "["):
            continue
        tags = _TAGS.match(line, m.end())
        end = tags.end() if tags else m.end()
        pieces.append(line[start:end])
        start = end
    pieces.append(line[start:])
    return [p.strip() for p in pieces if p.strip()]


def _join_fragments(pieces: list[str]) -> list[str]:
    """Join an uncited piece to the next one when it ends in an abbreviation ("Dr.") or the
    next one starts in lowercase (a quoted question: `"Who?" he asked`)."""
    out: list[str] = []
    for piece in pieces:
        if out and not citations(out[-1]) and (_ABBREVIATION_END.search(out[-1]) or _LOWERCASE_START.match(piece)):
            out[-1] = f"{out[-1]} {piece}"
        else:
            out.append(piece)
    return out


def _pieces(line: str) -> list[tuple[str, bool]]:
    """(text, whether it is a sentence) for each piece of one line of a draft."""
    out = []
    for piece in _join_fragments(_split_line(line)):
        piece = " ".join(piece.split())
        plain = strip_citations(piece).strip()
        out.append((piece, bool(_HAS_WORD.search(plain)) and plain != RECAP_CLOSING))
    return out


def sentences(draft: str) -> list[str]:
    """The sentences of a tagged recap draft, citations kept, in order.

    Line 1 (the position line) and the RECAP_CLOSING line are not sentences. A line break
    ends a sentence, so does a blank line; a citation right after the end mark belongs to
    the sentence before it.
    """
    lines = draft.strip().partition("\n")[2].splitlines()
    return [piece for line in lines for piece, is_sentence in _pieces(line) if is_sentence]


def without_sentences(draft: str, numbers: Collection[int]) -> str:
    """`draft` with those sentences (numbered from 1, see `sentences`) taken out, and any paragraph
    left empty with them; every other sentence stays as it is."""
    first, _, body = draft.strip().partition("\n")
    n, paragraphs = 0, []
    for paragraph in re.split(r"\n\s*\n", body):
        lines = []
        for line in paragraph.splitlines():
            kept = []
            for piece, is_sentence in _pieces(line):
                n += is_sentence
                if not (is_sentence and n in numbers):
                    kept.append(piece)
            if kept:
                lines.append(" ".join(kept))
        if lines:
            paragraphs.append("\n".join(lines))
    return first + "\n" + "\n\n".join(paragraphs)


def is_not_full(error: str) -> bool:
    """Whether `error` is the one `unsupported` gives for a sentence that is not a full one."""
    return error.startswith("sentence ") and error.endswith(_NOT_FULL)


def rejected_sentences(errors: list[str]) -> list[int] | None:
    """The numbers of the sentences the support model says their lines do not back, in order, when
    `errors` are all errors of `unsupported`; [] when all of them are half-sentence ones, which name
    nothing to cut. None when there is no error, or any other error among them."""
    found = [_UNSUPPORTED.match(e) for e in errors if not is_not_full(e)]
    return sorted({int(m[1]) for m in found if m}) if errors and all(found) else None


def cited_lines(material: str, citation: str) -> list[str]:
    """Every printed line of `material` that carries exactly `[citation]`, in print order,
    with the indented `  - ` event lines under it. `citation` is the bracket's text, without
    the brackets: "ch 3 · 2", "§8 · 1", "Glossary". [] when no line carries it."""
    tag = f"[{citation}]"
    lines = material.splitlines()
    out: list[str] = []
    for i, line in enumerate(lines):
        if tag not in line:
            continue
        out.append(line)
        for event in lines[i + 1:]:
            if not event.startswith("  - "):
                break
            out.append(event)
    return list(dict.fromkeys(out))


def _whole(text: str, flags: int = 0) -> re.Pattern[str]:
    return re.compile(rf"(?<![^\W_]){re.escape(text)}(?![^\W_])", flags)


def _names(person: dict, plain: str) -> bool:
    """Whether `plain` uses a capitalised word of the person's name or aka (case-sensitive,
    whole word), or a role name such as "the ecclesiarch" in any case."""
    fields = [person["name"], *person["aka"]]
    words = {w for f in fields for w in _NAME_WORD.findall(f) if w[:1].isupper()}
    return any(_whole(w).search(plain) for w in words) or any(
        _whole(f, re.IGNORECASE).search(plain) for f in fields if f[:1].islower())


def _printed_blocks(material: str) -> tuple[list[str], list[str]]:
    """The `- **` lines printed under "Who is in play" and under "Terms"."""
    head, _, terms = material.partition("\n## Terms\n")
    who = head.partition("\n## Who is in play\n")[2]
    return ([line for line in who.splitlines() if line.startswith("- **")],
            [line for line in terms.splitlines() if line.startswith("- **")])


def _context(texts: list[str], term_only: list[str], key: list[dict], who: list[str],
             terms: list[str]) -> list[str]:
    joined = "\n".join(texts)
    out = [line for person in key if _names(person, joined)
           for line in who if line.startswith(f"- **{person['name']}**")]
    by_term = {m[1]: line for line in terms if (m := _TERM_LINE.match(line))}
    out += [by_term[t["term"]] for t in terms_in([*texts, *term_only], [{"term": t} for t in by_term])]
    return list(dict.fromkeys(out))


def _opening(sentence: str) -> str:
    return " ".join(strip_citations(sentence).split()[:_OPENING_WORDS]) + "…"


def pair_sentences(draft: str, material: str, key: list[dict]) -> tuple[list[dict], list[str]]:
    """(pairs, errors) for a tagged recap draft against the `material` it was written from.

    A pair is {"n": the sentence's number (1-based, see `sentences`), "sentence": its text
    with citations, "citations": each distinct citation's text in order of use, "cited": the
    printed lines those citations carry (`cited_lines`), "context": the lines under "Who is
    in play" for the `key` people that the sentence or its cited scene lines (the cited lines
    that are not `- **` lines) name, and the "Terms" lines for the terms that the sentence,
    its cited scene lines or its cited "Who is in play" lines name, minus any already in
    "cited"}. So a sentence that puts a term in plain words still gets the line that says
    what the term means. It is one hop: a cited Terms line adds nothing, and a cited Who line
    adds no Who line. A sentence with no citation, or one citation the material prints no
    line for, gets an error and no pair. The errors say nothing about what the material
    leaves out.
    """
    who, terms = _printed_blocks(material)
    pairs: list[dict] = []
    errors: list[str] = []
    for n, sentence in enumerate(sentences(draft), 1):
        used = list(dict.fromkeys(label if k is None else f"{label} · {k}" for label, k in citations(sentence)))
        if not used:
            errors.append(f'sentence {n} ("{_opening(sentence)}"): no citation: '
                          "end it with the citation of the line it comes from")
            continue
        found = {x: cited_lines(material, x) for x in used}
        missing = [x for x, lines in found.items() if not lines]
        errors += [f"sentence {n}: [{x}]: the material prints no line with this citation" for x in missing]
        if missing:
            continue
        cited = list(dict.fromkeys(line for lines in found.values() for line in lines))
        scene = [strip_citations(line) for line in cited if not line.startswith("- **")]
        cited_who = [strip_citations(line) for line in cited if line in who]
        context = [line for line in _context([strip_citations(sentence), *scene], cited_who, key, who, terms)
                   if line not in cited]
        pairs.append({"n": n, "sentence": sentence, "citations": used, "cited": cited, "context": context})
    return pairs, errors


def support_message(pairs: list[dict], instructions: str) -> str:
    """`instructions`, then each pair numbered: the sentence, its cited lines, its context."""
    blocks = [instructions.rstrip(), "## Sentences to check"]
    for p in pairs:
        lines = [f"### Sentence {p['n']}", "", f"sentence: {p['sentence']}", "", "cited lines:", *p["cited"]]
        if p["context"]:
            lines += ["", "context lines (who someone is, what a term means; never what happened):", *p["context"]]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def _unsupported_line(pair: dict, why: str) -> str:
    tags = " ".join(f"[{x}]" for x in pair["citations"])
    one = len(pair["citations"]) == 1
    return (f'sentence {pair["n"]} ("{_opening(pair["sentence"])}") says more than {tags} {"does" if one else "do"}: '
            f'{why}. Say only what {"that line says" if one else "those lines say"}, or leave it out')


def unsupported(reply: str, pairs: list[dict]) -> list[str] | None:
    """The check errors in a support model's JSON `reply` ({"unsupported": [{"n": int,
    "why": str}], "not_full": [int]}), in order of number: one per unsupported sentence and one
    per sentence that is not a full one; [] when it lists none. A sentence that is both gets both;
    `is_not_full` tells them apart.

    None when the reply is not that: no JSON object in it, a key missing, a wrong shape, a
    `why` that is not text, or a number that is not the number of one of `pairs`. The caller treats None as
    a failed run, never as a pass.
    """
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        data = json.loads(reply[start:end + 1])
    except ValueError:
        return None
    items = data.get("unsupported") if isinstance(data, dict) else None
    not_full = data.get("not_full") if isinstance(data, dict) else None
    if not isinstance(items, list) or not isinstance(not_full, list):
        return None
    by_n = {p["n"]: p for p in pairs}
    reasons: dict[int, str] = {}
    for item in items:
        if not isinstance(item, dict):
            return None
        n, why = item.get("n"), item.get("why")
        if type(n) is not int or n not in by_n or not isinstance(why, str) or not why.strip():
            return None
        reasons.setdefault(n, why.strip().rstrip("."))
    if any(type(n) is not int or n not in by_n for n in not_full):
        return None
    errors: list[str] = []
    for n in sorted({*reasons, *not_full}):
        if n in reasons:
            errors.append(_unsupported_line(by_n[n], reasons[n]))
        if n in not_full:
            errors.append(f'sentence {n} ("{_opening(by_n[n]["sentence"])}") {_NOT_FULL}')
    return errors
