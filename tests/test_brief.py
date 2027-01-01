import json

import re

import pytest

import core.evaluate
from core.brief import (EARLIER_NOTE, RECAP_KEY_MAX, RECAP_RECENT_BUDGET, RECAP_TOTAL_BUDGET, RECAP_WHOLE_BUDGET,
                        RECAP_WORDS_MAX, RECENT_SECTIONS, Position, _chapter0_tag, build_brief, build_recap,
                        listed_terms, recap_words, render_brief, render_recap, stray_names, term_lines,
                        terms_in, unglossed_terms)
from core.cut import READ_BUDGET, check_answer, position_line
from core.evaluate import _recap_reader_message
from core.merge import chapter0_tag
from tests.index_fixture import _approved_unit


def char(name, line, new=False, **aka):
    return {"name": name, "line": line, "new": new, **aka}


def scene(k, summary, characters=(), terms=(), pov=None):
    return {"scene": k, "pov": pov, "summary": summary, "events": ["e"], "characters": list(characters),
            "places": [], "terms": list(terms), "open_questions": []}


def record(label, *scenes):
    return {"section": label, "scenes": list(scenes)}


CH0 = record("chapter 0", scene(1, "The cast of the docks.", [char("Orrin Vale", "lamplighter", True)]))
SECTIONS = [
    (1, "ch 1", record("ch 1", scene(1, "Tamsin arrives quillfeather.", [char("Tamsin Rook", "a courier", True)]),
                       scene(2, "Orrin talks.", [char("Orrin Vale", "talks to Tamsin")]))),
    (2, "ch 2", record("ch 2", scene(1, "Corvin brambleglass.", [char("Corvin Ashby", "a lens grinder", True)],
                                     [{"term": "Glass", "meaning": "a lens"}]))),
    (3, "ch 3", record("ch 3",
                       scene(1, "Ilse thornwick one.", [char("Ilse Marrow", "a rope seller", True,
                                                             aka="the salt widow", quote="q")]),
                       scene(2, "Ilse thornwick two.", [char("Ilse Marrow", "counts knots", aka="Mother Rope",
                                                             quote="q")],
                             [{"term": "glass", "meaning": "a mirror"}]),
                       scene(3, "Ilse zephyrfall leaves.", [char("Ilse Marrow", "has left zephyrfall"),
                                                           char("Nell Quarry", "zephyrfall stranger", True)]))),
]


def text_of(brief):
    return json.dumps(brief, ensure_ascii=False) + render_brief(brief)


def test_future_records_never_reach_the_brief():
    for order in range(1, 4):
        brief = build_brief(CH0, SECTIONS, Position(order, 0))
        later = [json.dumps(r) for o, _, r in SECTIONS if o >= order]
        out = text_of(brief)
        for marker in ("quillfeather", "brambleglass", "thornwick", "zephyrfall"):
            if any(marker in r for r in later):
                assert marker not in out, (order, marker)


def test_mid_section_position_includes_scenes_up_to_it_only():
    brief = build_brief(CH0, SECTIONS, Position(3, 2))
    out = text_of(brief)
    assert "Ilse thornwick two." in out and "zephyrfall" not in out
    ilse = next(c for c in brief["characters"] if c["name"] == "Ilse Marrow")
    assert ilse == {"name": "Ilse Marrow", "aka": ["the salt widow", "Mother Rope"], "line": "counts knots",
                    "seen": "ch 3 · scene 2"}
    assert brief["recent"][-1] == {"section": "ch 3", "scenes": [{"scene": 1, "summary": "Ilse thornwick one."},
                                                                 {"scene": 2, "summary": "Ilse thornwick two."}]}


def test_chapter_0_seeds_section_1_and_is_its_own_block():
    brief = build_brief(CH0, SECTIONS, Position(1, 0))
    assert brief["characters"] == [{"name": "Orrin Vale", "aka": [], "line": "lamplighter", "seen": "chapter 0"}]
    assert brief["chapter0"] == "The cast of the docks."
    assert brief["recent"] == [] and brief["glossary"] == []
    assert "### Chapter 0\n\nThe cast of the docks." in render_brief(brief)


def test_nothing_before_section_1():
    brief = build_brief(CH0, SECTIONS, Position(0, 0))
    assert brief == {"characters": [], "glossary": [], "recent": [], "chapter0": None}
    assert render_brief(brief) == "(empty: this is the start of the book)"


def test_latest_line_wins_and_aliases_accumulate():
    brief = build_brief(CH0, SECTIONS, Position(4, 0))
    by_name = {c["name"]: c for c in brief["characters"]}
    assert by_name["Orrin Vale"]["line"] == "talks to Tamsin" and by_name["Orrin Vale"]["seen"] == "ch 1 · scene 2"
    assert by_name["Ilse Marrow"]["aka"] == ["the salt widow", "Mother Rope"]
    assert by_name["Ilse Marrow"]["line"] == "has left zephyrfall"
    assert [c["name"] for c in brief["characters"]] == sorted(by_name)


def test_glossary_keeps_latest_meaning_and_spelling():
    brief = build_brief(CH0, SECTIONS, Position(4, 0))
    assert brief["glossary"] == [{"term": "glass", "meaning": "a mirror"}]


def test_a_re_listed_term_shows_the_newest_meaning_reached_by_the_position():
    assert build_brief(CH0, SECTIONS, Position(3, 1))["glossary"] == [{"term": "Glass", "meaning": "a lens"}]
    assert build_brief(CH0, SECTIONS, Position(3, 2))["glossary"] == [{"term": "glass", "meaning": "a mirror"}]


def test_recent_is_the_last_sections_from_scene_summaries_without_chapter_0():
    brief = build_brief(CH0, SECTIONS, Position(3, 1))
    assert RECENT_SECTIONS == 3
    assert [r["section"] for r in brief["recent"]] == ["ch 1", "ch 2", "ch 3"]
    assert brief["recent"][0]["scenes"] == [{"scene": 1, "summary": "Tamsin arrives quillfeather."},
                                            {"scene": 2, "summary": "Orrin talks."}]
    extra = SECTIONS + [(4, "ch 4", record("ch 4", scene(1, "Four.")))]
    assert [r["section"] for r in build_brief(CH0, extra, Position(5, 0))["recent"]] == ["ch 2", "ch 3", "ch 4"]


def test_render_lists_characters_glossary_and_recent():
    out = render_brief(build_brief(CH0, SECTIONS, Position(3, 1)))
    assert "- **Ilse Marrow** (also: the salt widow): a rope seller (ch 3 · scene 1)" in out
    assert "- **Glass**: a lens" in out
    assert "#### ch 2\n\n- scene 1: Corvin brambleglass." in out


# --- recap ---

RECAP_SECTIONS = [
    (1, "ch 1", record("ch 1", scene(1, "Tamsin crosses. She waits.", [char("Tamsin Rook", "a courier", True)],
                                     pov="Tamsin Rook"))),
    (2, "ch 2", record("ch 2", scene(1, "Orrin and Corvin meet.", [char("Orrin Vale", "talks", True),
                                                                   char("Corvin Ashby", "grinds lenses", True)]))),
    (3, "ch 3", record("ch 3", scene(1, "Ilse sells rope.", [char("Ilse Marrow", "a rope seller", True)],
                                     pov="Ilse Marrow"),
                       scene(2, "Orrin waits.", [char("Orrin Vale", "waits at the dock")]))),
    (4, "ch 4", record("ch 4", scene(1, "Nell arrives.", [char("Nell Quarry", "a stranger", True)]),
                       scene(2, "Orrin leaves wolfsbane.", [char("Orrin Vale", "leaves wolfsbane"),
                                                            char("Corvin Ashby", "follows")]))),
]


def recap_at(order, scene_k):
    return build_recap(CH0, RECAP_SECTIONS, Position(order, scene_k))


def test_recap_key_characters_are_recent_povs_own_scene_people_or_in_two_recent_sections():
    recap = recap_at(4, 1)
    assert [r["section"] for r in recap["recent"]] == ["ch 2", "ch 3", "ch 4"]
    assert [c["name"] for c in recap["key"]] == ["Nell Quarry", "Ilse Marrow", "Orrin Vale"]
    assert sorted(recap) == ["key", "recent", "summaries", "terms"]


@pytest.mark.parametrize("words", [0, 400, 401])
def test_recap_words_counts_the_words_after_the_first_line_closing_line_included(words):
    posted = "\n  Up to ch 1 · scene 2: three words here\n" + "word " * (words - 1) + ("end.\n" if words else "")
    assert RECAP_WORDS_MAX == 400
    assert recap_words(posted) == words
    assert (recap_words(posted) > RECAP_WORDS_MAX) == (words > 400)


def test_recap_words_splits_on_any_whitespace_and_a_one_line_text_has_none():
    assert recap_words("Up to ch 1:\none\ttwo\n\n  three — four\n") == 5
    assert recap_words("Up to ch 1: no body") == 0


def test_the_scorer_uses_the_same_word_cap_as_the_brief():
    assert core.evaluate.RECAP_WORDS_MAX is RECAP_WORDS_MAX
    assert core.evaluate.recap_words is recap_words


def test_recap_key_keeps_at_most_eight_povs_first_then_by_recent_scenes_then_name():
    assert RECAP_KEY_MAX == 8
    names = [f"Person {c}" for c in "ABCDEFGHIJ"]
    sections = [
        (1, "ch 1", record("ch 1", scene(1, "One.", [char(n, "l", True) for n in names]),
                           scene(2, "One more.", [char(n, "l") for n in names[:2]]))),
        (2, "ch 2", record("ch 2", scene(1, "Two.", [char(n, "l") for n in names[2:]]),
                           scene(2, "Two more.", [char(n, "l") for n in names[:2]]))),
        (3, "ch 3", record("ch 3", scene(1, "Three.", [char("Person J", "l"), char("Zed", "l", True)], pov="Zed"))),
    ]
    recap = build_recap(None, sections, Position(4, 0))
    # Zed is the only pov, in one scene, and sorts after every Person. J is named in the reader's
    # own scene. A and B are in 3 scenes of 2 sections, C..I in 2 scenes.
    assert [c["name"] for c in recap["key"]] == ["Zed"] + [f"Person {c}" for c in "JABCDEF"]
    assert len(recap["key"]) == RECAP_KEY_MAX

def test_recap_key_always_holds_the_pov_of_the_readers_own_scene():
    names = [f"Person {c}" for c in "ABCDEFGHI"]
    sections = [
        (1, "ch 1", record("ch 1", *[scene(k, f"P{k}.", [char(n, "l", True)], pov=n) for k, n in enumerate(names, 1)])),
        (2, "ch 2", record("ch 2", *[scene(k, f"Q{k}.", [char(n, "l")], pov=n) for k, n in enumerate(names, 1)])),
        (3, "ch 3", record("ch 3", scene(1, "Last.", [char("Zed", "l", True)], pov="Zed"))),
    ]
    key = build_recap(None, sections, Position(3, 1))["key"]
    assert "Zed" in [c["name"] for c in key] and len(key) <= RECAP_KEY_MAX
    assert key[0]["name"] == "Zed"


def own_scene_book(last_pov):
    names = [f"Person {c}" for c in "ABCDEFGHI"]
    return [
        (1, "§1", record("§1", *[scene(k, f"P{k}.", [char(n, "l", True)], pov=n) for k, n in enumerate(names, 1)])),
        (2, "§2", record("§2", *[scene(k, f"Q{k}.", [char(n, "l")], pov=n) for k, n in enumerate(names, 1)])),
        (3, "§3", record("§3", scene(1, "Last.", [char("Muriz", "a father", True),
                                                   char("the soft-featured captive", "a prisoner", True)],
                                     pov=last_pov))),
    ]


def test_recap_key_holds_the_named_people_of_the_readers_own_scene_when_it_has_no_pov():
    key = [c["name"] for c in build_recap(None, own_scene_book(None), Position(3, 1))["key"]]
    assert key[0] == "Muriz" and len(key) <= RECAP_KEY_MAX
    assert "the soft-featured captive" not in key


def test_recap_key_ranks_the_readers_own_scene_people_right_after_its_pov():
    sections = own_scene_book("Person I")
    key = [c["name"] for c in build_recap(None, sections, Position(3, 1))["key"]]
    assert key[:2] == ["Person I", "Muriz"] and len(key) == RECAP_KEY_MAX


def test_recap_key_line_is_the_latest_at_or_before_the_scene():
    orrin = next(c for c in recap_at(4, 1)["key"] if c["name"] == "Orrin Vale")
    assert orrin == {"name": "Orrin Vale", "aka": [], "line": "waits at the dock", "seen": "ch 3 · scene 2"}


def test_recap_stops_at_the_readers_scene():
    recap = recap_at(4, 1)
    assert recap["recent"][-1] == {"section": "ch 4", "scenes": [
        {"scene": 1, "pov": None, "summary": "Nell arrives.", "events": ["e"]}]}
    assert "wolfsbane" not in json.dumps(recap) + render_recap(recap, "Up to ch 4 · scene 1:")


def test_recap_with_fewer_than_three_sections_behind_holds_what_there_is():
    recap = recap_at(1, 1)
    assert [r["section"] for r in recap["recent"]] == ["ch 1"]
    assert [c["name"] for c in recap["key"]] == ["Tamsin Rook"]


def test_recap_summaries_cover_every_story_section_without_chapter_0():
    recap = recap_at(4, 1)
    assert [s["section"] for s in recap["summaries"]] == ["ch 1", "ch 2", "ch 3", "ch 4"]
    assert recap["summaries"][0] == {"section": "ch 1", "scenes": [{"scene": 1, "summary": "Tamsin crosses. She waits."}]}
    assert "The cast of the docks." not in json.dumps(recap)


def test_render_recap_opens_with_the_position_line_and_cites_every_scene_line():
    out = render_recap(recap_at(4, 1), "Up to ch 4 · scene 1:")
    assert out.splitlines()[0] == "Up to ch 4 · scene 1:"
    assert "- [ch 1 · 1] Tamsin crosses.\n" in out
    assert "- [ch 3 · 1] (pov: Ilse Marrow) Ilse sells rope.\n  - e" in out
    assert "- **Orrin Vale**: waits at the dock [ch 3 · 2]" in out
    assert "Also around" not in out and "Corvin Ashby" not in out.split("## Who is in play")[1]
    assert "so far" not in out


def split_blocks(out):
    whole, rest = out.split("## The latest sections in full\n\n")
    recent, who = rest.split("## Who is in play\n\n")
    who = who.split("\n\n## Terms\n\n")[0]
    return whole.split("one line per scene\n\n")[1].rstrip("\n"), recent.rstrip("\n"), who


def assert_no_header_twice(out):
    headers = [line for line in out.splitlines() if line.startswith("#")]
    assert len(headers) == len(set(headers)), headers


def test_render_recap_whole_story_block_covers_only_the_sections_before_the_recent_ones():
    assert (RECAP_WHOLE_BUDGET, RECAP_RECENT_BUDGET, RECAP_TOTAL_BUDGET) == (3000, 6500, 12000)
    whole, recent, _ = split_blocks(render_recap(recap_at(4, 1), "Up to ch 4 · scene 1:"))
    assert whole == "### ch 1\n\n- [ch 1 · 1] Tamsin crosses."
    assert all(f"### ch {o}" in recent for o in (2, 3, 4)) and "### ch 1" not in recent


def test_render_recap_over_budget_keeps_every_earlier_section_and_shares_the_room_evenly():
    def sec(o, n):
        return (o, f"ch {o}", record(f"ch {o}", *[scene(k, f"S{o}k{k} " + "word " * 40 + ".") for k in range(1, n + 1)]))
    sections = [sec(o, 6) for o in range(1, 11)] + [sec(o, 1) for o in (11, 12, 13)]
    out = render_recap(build_recap(None, sections, Position(14, 0)), "Up to ch 14 · scene 0:")
    whole, _, _ = split_blocks(out)
    assert len(whole) <= RECAP_WHOLE_BUDGET and whole.endswith(EARLIER_NOTE)
    kept = [[k for k in range(1, 7) if f"S{o}k{k} " in whole] for o in range(1, 11)]
    assert all(f"### ch {o}\n\n" in whole for o in range(1, 11))
    assert all(ks == list(range(1, len(ks) + 1)) and ks for ks in kept)
    assert max(map(len, kept)) - min(map(len, kept)) <= 1 and max(map(len, kept)) < 6
    assert "S11k1 " not in whole


def test_render_recap_keeps_one_line_per_earlier_section_even_when_that_is_over_budget():
    def sec(o):
        return (o, f"ch {o}", record(f"ch {o}", scene(1, f"S{o}k1 " + "word " * 100 + "."),
                                     scene(2, f"S{o}k2 short.")))
    sections = [sec(o) for o in range(1, 24)]
    whole, _, _ = split_blocks(render_recap(build_recap(None, sections, Position(24, 0)), "Up to ch 24 · scene 0:"))
    assert all(f"S{o}k1 " in whole and f"S{o}k2 " not in whole for o in range(1, 21))
    assert len(whole) > RECAP_WHOLE_BUDGET and whole.endswith(EARLIER_NOTE)


def test_render_recap_cuts_event_bullets_oldest_section_first_and_keeps_the_whole_story_block():
    def big(o):
        sc = scene(1, f"Section{o} summary.", [char("Hero", "a hero", True)])
        sc["events"] = [f"Event{o}-{i} " + "word " * 40 for i in range(20)]
        return (o, f"ch {o}", record(f"ch {o}", sc))
    recap = build_recap(None, [big(o) for o in range(1, 8)], Position(8, 0))
    assert sum(len(e) for r in recap["recent"] for c in r["scenes"] for e in c["events"]) > RECAP_RECENT_BUDGET
    out = render_recap(recap, "Up to ch 8 · scene 0:")
    whole, recent, who = split_blocks(out)
    assert out.splitlines()[0] == "Up to ch 8 · scene 0:"
    assert len(recent) <= RECAP_RECENT_BUDGET and len(whole) <= RECAP_WHOLE_BUDGET
    assert "Section4 summary." in whole and "Section1 summary." in whole and "Section5 summary." not in whole
    assert all(f"Section{o} summary." in recent for o in (5, 6, 7))
    assert "Event5-0 " not in recent and "Event7-19 " in recent
    assert "- **Hero**" in who


def test_render_recap_drops_the_oldest_shortened_lines_when_even_those_exceed_the_budget():
    def sec(o):
        return (o, f"ch {o}", record(f"ch {o}", *[scene(k, f"S{o}k{k} " + "word " * 120 + ".") for k in range(1, 6)]))
    recap = build_recap(None, [sec(o) for o in range(1, 6)], Position(6, 0))
    out = render_recap(recap, "Up to ch 6 · scene 0:")
    whole, recent, _ = split_blocks(out)
    assert len(recent) <= RECAP_RECENT_BUDGET and len(whole) <= RECAP_WHOLE_BUDGET
    assert "S5k5 " in recent and "S3k1 " not in recent and "### ch 3" not in recent
    assert "### ch 2" in whole and "### ch 3" not in whole
    assert_no_header_twice(out)


def test_render_recap_shortens_the_oldest_recent_scenes_under_their_own_header():
    def sec(o):
        return (o, f"ch {o}", record(f"ch {o}", *[scene(k, f"S{o}k{k} opens. " + "word " * 100 + ".", pov="Pat")
                                                  for k in range(1, 6)]))
    recap = build_recap(None, [sec(o) for o in range(1, 7)], Position(7, 0))
    out = render_recap(recap, "Up to ch 7 · scene 0:")
    whole, recent, _ = split_blocks(out)
    assert len(recent) <= RECAP_RECENT_BUDGET and len(whole) <= RECAP_WHOLE_BUDGET
    assert "- [ch 4 · 1] S4k1 opens.\n" in recent and "S4k1 opens. word" not in recent
    assert "- [ch 6 · 5] (pov: Pat) S6k5 opens. word" in recent
    assert all(f"S{o}k{k} " in recent for o in (4, 5, 6) for k in range(1, 6))
    assert all(f"S{o}k" not in whole for o in (4, 5, 6)) and "### ch 3" in whole
    assert "S7" not in out
    assert_no_header_twice(out)


# --- terms ---

TERM_CH0 = record("chapter 0", scene(1, "A glossary.", terms=[{"term": "Domne", "meaning": "a ruler of a hive"}]))
TERM_CH0_LABELS = ["Cast", "Glossary"]
LABEL_STYLES = [lambda o: f"ch {o}", lambda o: f"§{o}"]


def term_book(label):
    return [
        (1, label(1), record(label(1),
                             scene(1, "The Domne's guards march to the sietch.",
                                   terms=[{"term": "sietch", "meaning": "a cave home"}]),
                             scene(2, "Rain falls.", terms=[{"term": "Toilbond", "meaning": "a work contract"}]))),
        (2, label(2), record(label(2), scene(1, "The SIETCHES empty at dawn; rimeglass glints.",
                                             terms=[{"term": "Sietch", "meaning": "a cave home, now abandoned"}]))),
        (3, label(3), record(label(3), scene(1, "Talk of the Kwisatz\nHaderach reaches sunburnt Mira.",
                                             terms=[{"term": "Kwisatz Haderach", "meaning": "a foretold man"},
                                                    {"term": "burn", "meaning": "a scar rite"}]))),
        (4, label(4), record(label(4), scene(1, "The rimeglass breaks.",
                                             terms=[{"term": "rimeglass", "meaning": "an ice lens"}]))),
    ]


def term_approved(label):
    chapter0 = [{"kind": "non-story", "id": f"x{i}", "label": name, "decision": "always", "paragraphs": ["A."]}
                for i, name in enumerate(TERM_CH0_LABELS, 1)]
    sections = [_approved_unit(o, label(o), [("title", label(o))], scenes=n) for o, n in ((1, 2), (2, 1), (3, 1), (4, 1))]
    return {"book": "t", "sections": sections, "chapter0": chapter0}


def terms_block(out):
    return out.split("\n\n## Terms\n\n")[1].rstrip("\n") if "\n\n## Terms\n\n" in out else ""


def render_terms_at(label, upto, chapter0_labels=TERM_CH0_LABELS):
    recap = build_recap(TERM_CH0, term_book(label), upto, chapter0_labels=chapter0_labels)
    return render_recap(recap, position_line(label(upto.order), upto.scene))


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_recap_terms_hold_each_term_the_material_uses_with_its_latest_meaning(label):
    assert terms_block(render_terms_at(label, Position(3, 1))) == "\n".join([
        "- **Domne**: a ruler of a hive [Cast] [Glossary]",
        f"- **Sietch**: a cave home, now abandoned [{label(2)} · 1]",
        f"- **Kwisatz Haderach**: a foretold man [{label(3)} · 1]",
    ])


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_recap_terms_show_the_meaning_reached_by_the_position_only(label):
    block = terms_block(render_terms_at(label, Position(1, 2)))
    assert f"- **sietch**: a cave home [{label(1)} · 1]" in block and "abandoned" not in block


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_recap_terms_leave_out_a_term_defined_past_the_position_even_when_the_material_uses_it(label):
    assert "rimeglass" in render_terms_at(label, Position(3, 1)) and "rimeglass" not in terms_block(
        render_terms_at(label, Position(3, 1)))
    assert f"- **rimeglass**: an ice lens [{label(4)} · 1]" in terms_block(render_terms_at(label, Position(4, 1)))


def test_recap_terms_leave_out_terms_the_material_does_not_use_and_words_that_only_contain_one():
    block = terms_block(render_terms_at(LABEL_STYLES[0], Position(4, 1)))
    assert "Toilbond" not in block and "**burn**" not in block


def test_recap_chapter_0_terms_carry_the_printed_labels_or_are_left_out():
    out = render_terms_at(LABEL_STYLES[0], Position(3, 1))
    assert "[chapter 0" not in out and "(chapter 0)" not in terms_block(out)
    assert "Domne" not in terms_block(render_terms_at(LABEL_STYLES[0], Position(3, 1), chapter0_labels=()))


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_every_citation_in_the_recap_terms_passes_the_check(label):
    for upto in (Position(1, 2), Position(3, 1), Position(4, 1)):
        block = terms_block(render_terms_at(label, upto))
        assert block
        answer = position_line(label(upto.order), upto.scene) + "\n" + block
        assert check_answer(answer, term_approved(label), upto) == [], upto


def test_terms_match_in_any_case_whole_words_plural_possessive_and_across_a_line_break():
    terms = [{"term": t} for t in ("Domne", "glass", "Kwisatz Haderach", "burn", "Muad'Dib")]
    assert [t["term"] for t in terms_in(["the DOMNES' rule"], terms)] == ["Domne"]
    assert [t["term"] for t in terms_in(["two Glasses"], terms)] == ["glass"]
    assert [t["term"] for t in terms_in(["Muad'Dib’s knife"], terms)] == ["Muad'Dib"]
    assert [t["term"] for t in terms_in(["a kwisatz\n  haderach"], terms)] == ["Kwisatz Haderach"]
    assert terms_in(["sunburnt hourglass domnex"], terms) == []


def test_terms_are_ordered_by_first_appearance_block_by_block():
    terms = [{"term": t} for t in ("a1", "b2", "c3")]
    assert [t["term"] for t in terms_in(["c3 then a1", "b2 a1"], terms)] == ["c3", "a1", "b2"]


def test_a_recap_without_terms_renders_as_before():
    recap = recap_at(4, 1)
    bare = {k: v for k, v in recap.items() if k != "terms"}
    out = render_recap(bare, "Up to ch 4 · scene 1:")
    assert "## Terms" not in out
    assert out == render_recap({**bare, "terms": []}, "Up to ch 4 · scene 1:")
    unused = [{"term": "zyxx", "meaning": "m", "tag": "[ch 1 · 1]"}]
    assert out == render_recap({**bare, "terms": unused}, "Up to ch 4 · scene 1:")


def test_the_recap_stays_within_its_total_budget_and_drops_whole_story_only_terms_first():
    def sec(o):
        sc = scene(1, f"zork{o} " + "word " * 120 + ".", terms=[{"term": f"zork{o}", "meaning": "a thing " * 70}])
        return (o, f"ch {o}", record(f"ch {o}", sc))
    out = render_recap(build_recap(None, [sec(o) for o in range(1, 11)], Position(11, 0)), "Up to ch 11 · scene 0:")
    block = terms_block(out)
    assert len(out) <= RECAP_TOTAL_BUDGET
    shown = re.findall(r"\*\*(zork\d+)\*\*", block)
    assert shown[:3] == ["zork8", "zork9", "zork10"]
    assert 3 < len(shown) < 10 and shown[3:] == [f"zork{o}" for o in range(1, len(shown) - 2)]


def test_recap_budget_and_chapter_0_tag_are_pinned_to_core_cut_and_core_merge():
    assert RECAP_TOTAL_BUDGET == READ_BUDGET
    for labels in ([], ["Cast"], ["Cast", "Glossary"]):
        assert _chapter0_tag(labels) == chapter0_tag(labels)


# --- recap draft checks ---

def person(name, *aka):
    return {"name": name, "aka": list(aka), "line": "l", "seen": "ch 1 · scene 1"}


FREEDA = person("Freeda Hemmeck")
GALTER = person("Galter Stike")
ORBITON = person("Lord Governor Orbiton")
ASSAN = person("Assan Tariq", "the boy")
PAUL = person("Paul Atreides", "Muad'Dib")
LETO = person("Leto Atreides")
PRIEST = person("the ecclesiarch")
CAST = [ASSAN, FREEDA, GALTER, LETO, ORBITON, PAUL, PRIEST]
MATERIAL = "The lord governor rules the spire. The ecclesiarch reads. Freeda Hemmeck watches."


def strays(draft, key=(FREEDA, PAUL)):
    return stray_names(draft, list(key), CAST, MATERIAL)


def test_a_known_character_outside_who_is_in_play_is_a_stray():
    assert strays("The story opens with Galter Stike in the cells.") == [("Galter", "Galter Stike"),
                                                                        ("Stike", "Galter Stike")]
    assert strays("Stike is led out.") == [("Stike", "Galter Stike")]


def test_a_stray_name_word_the_material_uses_in_lowercase_does_not_count():
    assert strays("The Lord Governor smiles at Freeda.") == []
    assert strays("The Lord Governor smiles; Orbiton’s son waits.") == [("Orbiton", "Lord Governor Orbiton")]


def test_a_role_entry_and_lowercase_aka_words_are_never_strays():
    assert strays("the ecclesiarch reads out his crimes while the boy waits.") == []


def test_a_name_word_shared_with_someone_in_play_does_not_count():
    assert strays("Paul Atreides, called Muad'Dib, rides.") == []
    assert strays("Leto Atreides rides.") == [("Leto", "Leto Atreides")]


def test_stray_names_match_whole_words_case_sensitively_with_a_possessive():
    assert strays("Tariqs tariq stiked GalterStike.") == []
    assert strays("Tariq's knife.") == [("Tariq", "Assan Tariq")]


def test_stray_names_come_in_order_of_first_use_once_each():
    assert strays("Orbiton waits, then Galter Stike, then Orbiton again.") == [
        ("Orbiton", "Lord Governor Orbiton"), ("Galter", "Galter Stike"), ("Stike", "Galter Stike")]


def test_a_stray_alias_is_reported_with_the_word_in_the_draft_and_the_main_name():
    assert strays("Muad'Dib rides.", key=(FREEDA,)) == [("Muad'Dib", "Paul Atreides")]


def test_a_stray_person_named_by_several_words_comes_back_once_for_each_word():
    assert strays("Muad'Dib rides. Paul waits for Muad'Dib.", key=(FREEDA,)) == [
        ("Muad'Dib", "Paul Atreides"), ("Paul", "Paul Atreides")]


def test_people_in_play_are_never_strays():
    assert strays("Freeda Hemmeck and Paul Atreides meet.", key=CAST) == []


def test_a_word_of_a_listed_term_is_left_to_the_term_check():
    material = MATERIAL + "\n## Terms\n\n- **Muad'Dib**: the name the desert people gave Paul [ch 1 · 1]\n"
    draft = "Leto, Muad'Dib's son, waits."
    assert stray_names(draft, [LETO], CAST, material) == []
    assert stray_names(draft + " Paul rides.", [LETO], CAST, material) == [("Paul", "Paul Atreides")]
    assert stray_names(draft, [LETO], CAST, MATERIAL) == [("Muad'Dib", "Paul Atreides")]


ADEPT = {"adept": "a trainee of the order"}
SIETCH = {"sietch": "a Fremen cave settlement, such as Sietch Tabr."}
SIETCH_TABR = {**SIETCH, "Sietch Tabr": "Stilgar's sietch, where the twins' bedchambers are located."}
LOW = {"Low": "the Hive's most populous lower level, full of isolated individuals; distinct from the deeper Neg"}
NEG = {"Neg": "the deep lower reaches of the Hive where Cherish and her shift live and toil"}
LIGHTWELL = {"lightwell": "a deep shaft in the Hive's roof that draws light down from the actual sky Without"}
ZONTAL = {"zontal": "a numbered district of the Hive, such as Zontal 10; habs on a higher zontal are better"}


def test_the_first_use_of_a_listed_term_needs_a_gloss_right_after_it():
    assert unglossed_terms("She meets a young adept surveying the hall.", ADEPT) == ["adept"]
    for glossed in ("an adept — a trainee — waits.", "an adept – a trainee – waits.",
                    "an adept, a trainee, waits.", "an adept (a trainee) waits."):
        assert unglossed_terms(glossed, ADEPT) == [], glossed
    assert unglossed_terms("No terms here.", ADEPT) == []


def test_a_closing_quotation_mark_may_stand_between_the_term_and_its_gloss():
    for glossed in ("named 'the adept' — a trainee — at last.", 'named "adept", a trainee, at last.',
                    "named ‘the adept’ — a trainee — at last.", "named “adept”, a trainee, at last."):
        assert unglossed_terms(glossed, ADEPT) == [], glossed
    assert unglossed_terms("named 'the adept' at last.", ADEPT) == ["adept"]
    assert unglossed_terms("named “adept” at last.", ADEPT) == ["adept"]
    assert unglossed_terms('named "adept", who waits, at last.', ADEPT) == ["adept"]


def test_a_gloss_must_share_a_word_with_the_terms_line():
    assert unglossed_terms("She reached the Neg, where ninety died.", NEG) == ["Neg"]
    assert unglossed_terms("She reached the Neg, the lowest reaches of the Hive, at dawn.", NEG) == []
    assert unglossed_terms("an adept (one who waits) waits.", ADEPT) == ["adept"]
    assert unglossed_terms("an adept, a trainees' cell, waits.", ADEPT) == []


def test_a_gloss_must_say_more_than_the_name_it_follows():
    assert unglossed_terms("She reached the Neg, the Neg itself.", {"Neg": "the Neg, the deep lower reaches"}) == ["Neg"]


def test_a_clause_comma_after_a_name_is_not_a_gloss_hive():
    draft = "At a ruin in Tensouth Low, where ninety died, a chastener named him."
    assert unglossed_terms(draft, LOW) == ["Low"]
    glossed = "At a ruin in Tensouth Low, in the Hive's crowded lower level, a chastener named him."
    assert unglossed_terms(glossed, LOW) == []


def test_a_clause_comma_after_a_name_is_not_a_gloss_hive_lightwell():
    draft = "She has a crew clean the Great Dallant Lightwell, then shows Gerrip a duct."
    assert unglossed_terms(draft, LIGHTWELL) == ["lightwell"]


SARDAUKAR = {"Sardaukar": "the military corps whose working uniform is grey and black; its ranks include "
                          "Levenbrech, Bator, Burseg and Bashar",
             "Levenbrech": "a Sardaukar rank, an aide to a Bashar."}
HIVE_LOW = {"Hive": "a vast place or structure, as tall as the heavens and the whole of the world",
            **LOW}


def test_a_term_does_not_borrow_the_gloss_of_a_later_term_in_its_name_cod():
    draft = "Tyekanik, a Sardaukar Levenbrech, an aide to the commander, waits."
    assert unglossed_terms(draft, SARDAUKAR) == ["Sardaukar"]


def test_a_term_does_not_borrow_the_gloss_of_a_later_term_in_its_name_hive():
    draft = "He fled to Hive Low, the most populous level, at night."
    assert unglossed_terms(draft, HIVE_LOW) == ["Hive"]


def test_a_gloss_ends_at_its_first_comma():
    assert unglossed_terms("He fled to Tensouth Low, a dark, crowded lower level.", LOW) == ["Low"]
    assert unglossed_terms("He fled to Tensouth Low, where ninety died, near the lower level.", LOW) == ["Low"]
    assert unglossed_terms("He fled to Tensouth Low, a crowded lower level, at night.", LOW) == []


def test_a_gloss_after_the_whole_name_counts_cod():
    draft = "The twins grew up in Sietch Tabr — a Fremen cave settlement — far from the city."
    assert unglossed_terms(draft, SIETCH) == []


def test_a_gloss_after_the_whole_name_counts_hive():
    assert unglossed_terms("He woke in Zontal 10, a numbered district of the Hive, alone.", ZONTAL) == []
    assert unglossed_terms("He woke in Zontal Two-One-Seven, a numbered district, alone.", ZONTAL) == []


def test_a_gloss_before_the_name_does_not_count():
    draft = "They reach the desert cave settlement of Sietch Tabr, and the twins sleep."
    assert unglossed_terms(draft, SIETCH) == ["sietch"]


def test_a_term_first_used_inside_another_terms_gloss_needs_its_own():
    draft = "She is a seamer — a toilbond who works a seam — in the Neg."
    meanings = {"seamer": "a toilbond who works a seam of rock in the Neg", "toilbond": "a worker bound by contract"}
    assert unglossed_terms(draft, meanings) == ["toilbond"]


def test_a_one_word_capitalised_term_at_a_sentence_start_is_not_a_use():
    over = {"Over": "the far side of the wall"}
    assert unglossed_terms("Over drinks he talks.", over) == []
    assert unglossed_terms("They sit. Over drinks he talks.\nOver the wall.", over) == []
    assert unglossed_terms("They sit. He climbs Over the wall.", over) == ["Over"]


MUAD_DIB = {"Muad'Dib": "the Mahdi of all the Fremen, the dead religious leader who was Paul Atreides "
                        "and whose children are Leto and Ghanima."}
FREMEN = {"Fremen": "the people of Dune/Arrakis, whose traditions include water discipline and who followed "
                    "Muad'Dib as the Mahdi."}


def test_a_glossed_one_word_term_at_a_sentence_start_is_its_glossed_first_use_cod():
    draft = ("The whole story before that. Muad'Dib, the dead religious leader who was Paul Atreides, "
             "left twin children. Alia, walking the roof garden of Muad'Dib's Keep, is overwhelmed. "
             "The Preacher has come to Arrakeen while crowds whisper that he may be Muad'Dib returned.")
    assert unglossed_terms(draft, MUAD_DIB) == []
    assert unglossed_terms("It ends. Muad'Dib, the dead religious leader, left. He may be Muad'Dib returned.",
                           MUAD_DIB) == []


def test_a_glossed_one_word_term_at_a_sentence_start_is_its_glossed_first_use_hive():
    domne = {"Domne": "the overmost power and title of the Hive's ruler, the lord governor"}
    assert unglossed_terms("They sit. Domne, the lord governor, listens. Later the Domne rises.", domne) == []


def test_an_unglossed_one_word_term_at_a_sentence_start_is_still_not_a_use():
    over = {"Over": "the local term for the Hive's upper levels"}
    assert unglossed_terms("Over drinks they talked. Later the Over, the upper levels, wept.", over) == []


def test_a_term_inside_a_verbatim_gloss_of_another_term_still_needs_its_own_cod():
    draft = "Before that, Muad'Dib, the Mahdi of all the Fremen, is dead."
    assert unglossed_terms(draft, {**MUAD_DIB, **FREMEN}) == ["Fremen"]


def test_a_term_inside_a_longer_listed_name_at_a_sentence_start_is_not_a_use_cod():
    bashar = {"Bashar": "a Sardaukar officer rank, above Burseg",
              "Bashar Aide": "a rank in the old Imperial Sardaukar, aide to a Bashar"}
    start = "It ends. Bashar Aide, a rank in the old Imperial Sardaukar, is his title. Later the Bashar waits."
    middle = "It ends. His title is Bashar Aide, a rank in the old Imperial Sardaukar. Later the Bashar waits."
    assert unglossed_terms(start, bashar) == ["Bashar"]
    assert unglossed_terms(middle, bashar) == ["Bashar"]


def test_a_term_inside_a_longer_listed_name_at_a_sentence_start_is_not_a_use_hive():
    hive = {"Hive": "a vast place or structure, as tall as the heavens and the whole of the world",
            "Hive Low": "the Hive's most populous lower level"}
    draft = "They fled. Hive Low, a vast crowded level, took them in. Later the Hive shook."
    assert unglossed_terms(draft, hive) == ["Hive"]


def test_a_term_inside_a_longer_listed_terms_match_is_covered_by_it():
    draft = "The twins grew up in Sietch Tabr, a desert cave home."
    assert unglossed_terms(draft, SIETCH_TABR) == []
    assert unglossed_terms("They live in Sietch Tabr, the cave settlement, now.", SIETCH_TABR) == []
    assert unglossed_terms(draft + " The sietch is quiet.", SIETCH_TABR) == ["sietch"]


def test_capitalised_terms_match_case_sensitively_lowercase_terms_any_case():
    assert unglossed_terms("a hive of bees", {"Hive": "the world-city"}) == []
    assert unglossed_terms("They talk of the Hive's new ruler.", {"Hive": "the world-city"}) == ["Hive"]
    assert unglossed_terms("They reach the SIETCH at dusk.", SIETCH) == ["sietch"]


def test_unglossed_terms_come_in_order_of_first_use():
    meanings = {**ADEPT, "toilbond": "a worker bound by contract"}
    assert unglossed_terms("a toilbond meets an adept.", meanings) == ["toilbond", "adept"]



@pytest.mark.parametrize("label", LABEL_STYLES)
def test_listed_terms_are_the_terms_block_names_the_recap_reader_gets(label):
    upto = Position(3, 1)
    material = render_terms_at(label, upto)
    assert listed_terms(material) == ["Domne", "Sietch", "Kwisatz Haderach"]
    message = _recap_reader_message(term_approved(label), upto, material, "r")
    lines = message.split("\nterms:\n")[1].split("\nrecap:\n")[0]
    assert listed_terms(material) == re.findall(r"^- \*\*(.+?)\*\*: ", lines, re.MULTILINE)
    assert listed_terms(render_recap(recap_at(4, 1), "Up to ch 4 · scene 1:")) == []


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_term_lines_map_each_listed_term_to_its_meaning_without_its_citation(label):
    material = render_terms_at(label, Position(3, 1))
    lines = term_lines(material)
    assert lines == {"Domne": "a ruler of a hive", "Sietch": "a cave home, now abandoned",
                     "Kwisatz Haderach": "a foretold man"}
    assert list(lines) == listed_terms(material)
    assert term_lines(render_recap(recap_at(4, 1), "Up to ch 4 · scene 1:")) == {}
