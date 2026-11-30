import json

import pytest

from core.brief import Position
from core.cut import build_cut, cut_dir, parse_position
from core.extract import run
from core.reader import (READER_FILE, Match, bare_section, best_sentence, find_scenes, first_sentence, fresh_cut,
                         limit_order, move_to, relation, saved_position, section_edge)
from core.reader import _quotes_opening, _stem
from core.split import _unit_words, load_approved
from tests.index_fixture import StubWorker, _story, fixture_split, hive_approved, valid_reply, write_split

BOOK = "fx"
INSTRUCTIONS = "# Worker instructions\n\nReply with one JSON object."


@pytest.fixture
def data(tmp_path):
    write_split(tmp_path, BOOK, fixture_split())
    run(tmp_path, BOOK, INSTRUCTIONS, StubWorker())
    return tmp_path


@pytest.fixture
def approved(data):
    return load_approved(data, BOOK)


def cut_position(data):
    saved = json.loads((cut_dir(data, BOOK) / "position.json").read_text(encoding="utf-8"))
    return Position(saved["order"], saved["scene"])


def cut_text(data):
    return "".join(p.read_text(encoding="utf-8") for p in sorted(cut_dir(data, BOOK).iterdir()))


# --- saved position and the cut ---

def test_move_to_rebuilds_the_cut_then_saves_the_position(data):
    assert saved_position(data, BOOK) is None
    assert move_to(data, BOOK, Position(3, 2)) == cut_dir(data, BOOK)
    assert json.loads((data / BOOK / READER_FILE).read_text(encoding="utf-8")) == {
        "label": "ch 3", "scene": 2, "order": 3}
    assert saved_position(data, BOOK) == Position(3, 2) == cut_position(data)


def test_moving_back_shrinks_the_cut(data):
    move_to(data, BOOK, Position(3, 3))
    assert "thornwick" in cut_text(data)
    move_to(data, BOOK, Position(1, 1))
    assert saved_position(data, BOOK) == Position(1, 1)
    assert "thornwick" not in cut_text(data) and "brambleglass" not in cut_text(data)


@pytest.mark.parametrize("upto, message", [(Position(3, 4), r"which scene\?"), (Position(9, 1), "unknown section")])
def test_a_refused_position_saves_nothing(data, upto, message):
    with pytest.raises(ValueError, match=message):
        move_to(data, BOOK, upto)
    assert not (data / BOOK / READER_FILE).exists()


def test_a_position_not_indexed_yet_keeps_the_old_one(data):
    move_to(data, BOOK, Position(1, 2))
    (data / BOOK / "sections" / "s03.json").unlink()
    with pytest.raises(ValueError, match="still indexing, at ch 3"):
        move_to(data, BOOK, Position(3, 1))
    assert saved_position(data, BOOK) == Position(1, 2) == cut_position(data)


def test_a_crash_between_the_two_writes_heals_on_the_next_read(data, monkeypatch):
    move_to(data, BOOK, Position(1, 1))

    def crash(*_):
        raise OSError("disk full")

    monkeypatch.setattr("core.reader._write_text", crash)
    with pytest.raises(OSError):
        move_to(data, BOOK, Position(3, 3))
    assert cut_position(data) == Position(3, 3) and saved_position(data, BOOK) == Position(1, 1)
    assert fresh_cut(data, BOOK) == Position(1, 1)
    assert cut_position(data) == Position(1, 1) and "thornwick" not in cut_text(data)


def test_a_missing_cut_is_rebuilt_at_the_saved_position(data):
    move_to(data, BOOK, Position(2, 1))
    build_cut(data, BOOK, Position(3, 1))
    (cut_dir(data, BOOK) / "position.json").unlink()
    assert fresh_cut(data, BOOK) == Position(2, 1) == cut_position(data)


def test_fresh_cut_builds_nothing_before_a_position_is_set(data):
    assert fresh_cut(data, BOOK) is None
    assert not cut_dir(data, BOOK).exists()


# --- bare sections, edges and relations ---

@pytest.mark.parametrize("text, label", [
    ("ch 3", "ch 3"), ("  ch 3 ", "ch 3"), ("chapter 3", "ch 3"), ("Chapter 3", "ch 3"), ("3", "ch 3"),
    ("ch 3 · 2", None), ("chapter 3 · 2", None), ("Cast", None), ("ch 9", None), ("ch", None)])
def test_bare_section(approved, text, label):
    assert bare_section(approved, text) == label


@pytest.mark.parametrize("text, label", [("Bonds", "ch 4"), ("Chapter 4 bonds", "ch 4"), ("the swarm", "The Swarm"),
                                         ("Wax", None)])
def test_bare_section_resolves_a_printed_heading_and_not_an_ambiguous_one(text, label):
    assert bare_section(hive_approved(), text) == label


def test_section_edges(approved):
    assert section_edge(approved, "ch 3", "start") == Position(3, 1)
    assert section_edge(approved, "ch 3", "end") == Position(3, 3)
    assert section_edge(approved, " ch 2 ", "end") == Position(2, 1)
    assert section_edge(approved, "chapter 3", "end") == Position(3, 3)


def test_an_edge_of_an_ambiguous_name_is_refused():
    with pytest.raises(ValueError, match="^That could be more than one section"):
        section_edge(hive_approved(), "wax", "start")


@pytest.mark.parametrize("label", ["ch 9", "Cast"])
def test_an_edge_of_a_non_story_label_is_refused_as_parse_position_refuses(approved, label):
    with pytest.raises(ValueError) as expected:
        parse_position(approved, f"{label} · 1")
    with pytest.raises(ValueError) as raised:
        section_edge(approved, label, "start")
    assert str(raised.value) == str(expected.value)
    assert "ch 2" not in str(raised.value) and "ch 3" not in str(raised.value)


@pytest.mark.parametrize("label, where", [("ch 1", "behind"), ("ch 2", "here"), ("ch 3", "past"), ("Cast", "behind")])
def test_relation_by_running_order(approved, label, where):
    assert relation(approved, Position(2, 1), label) == where


def test_relation_refuses_an_unknown_label_without_listing_sections(approved):
    with pytest.raises(ValueError) as raised:
        relation(approved, Position(2, 1), "ch 9")
    assert str(raised.value) == "I can't find that section. Name it the way the book heads it, like ch 1 · scene 1."


def test_relation_takes_a_section_as_the_book_heads_it(approved):
    assert relation(approved, Position(2, 1), "chapter 3") == "past"
    assert relation(approved, Position(2, 1), "1") == "behind"


# --- search limits, first sentences and the scene search ---

def test_limit_order_takes_a_label(approved):
    assert limit_order(approved, "ch 2") == 2
    assert limit_order(approved, " ch 3 ") == 3
    assert limit_order(approved, "chapter 2") == 2


def test_limit_order_takes_a_printed_heading_and_refuses_an_ambiguous_one():
    assert limit_order(hive_approved(), "Bonds") == 5
    with pytest.raises(ValueError, match="^That could be more than one section"):
        limit_order(hive_approved(), "wax")


def test_limit_order_maps_a_percentage_by_story_words(approved):
    words = [u["words"] for u in approved["sections"]]
    total = sum(words)
    first_share = 100 * words[0] / total
    two_shares = 100 * (words[0] + words[1]) / total
    assert limit_order(approved, "0%") == 1
    assert limit_order(approved, f"{int(first_share)}%") == 1
    assert limit_order(approved, f"about {int(first_share) + 1}%") == 2
    assert limit_order(approved, f"Around {int(two_shares) + 1} %") == 3
    assert limit_order(approved, "100%") == 3


@pytest.mark.parametrize("marker", ["part two", "150%", "", "40", "ch 9", "Cast"])
def test_limit_order_refuses_anything_else(approved, marker):
    with pytest.raises(ValueError, match="give a section as the book prints it, or a rough percentage"):
        limit_order(approved, marker)


@pytest.mark.parametrize("paragraphs, sentence", [
    (["Tamsin crossed the bridge. Then she slept."], "Tamsin crossed the bridge."),
    (["“Go now!” she said. He went."], "“Go now!”"),
    (["He said “Stop.” Then he left."], "He said “Stop.”"),
    (["It was 3.5 miles away. Far."], "It was 3.5 miles away."),
    (["Ilse, the salt\nwidow, sold rope", "Second paragraph."], "Ilse, the salt widow, sold rope"),
    ([], ""),
])
def test_first_sentence(paragraphs, sentence):
    assert first_sentence(paragraphs) == sentence


def test_first_sentence_is_capped_at_20_words():
    out = first_sentence([" ".join(f"w{i}" for i in range(60)) + "."])
    assert out == " ".join(f"w{i}" for i in range(20)) + "…"


def test_find_scenes_returns_at_most_three_with_ties_to_the_earlier_scene(data):
    assert len(find_scenes(data, BOOK, "before nightfall", 1, 3, n=9)) == 6
    assert find_scenes(data, BOOK, "before nightfall", 1, 3) == [
        Match("ch 1", 1, "Tamsin Rook crossed the quillfeather bridge at dusk."),
        Match("ch 1", 2, "Tamsin Rook slept under the quillfeather awning."),
        Match("ch 2", 1, "Corvin Ashby polished brambleglass lenses all night."),
    ]


def test_find_scenes_ranks_by_shared_words(data):
    assert find_scenes(data, BOOK, "Tamsin, Ilse, thornwick at nightfall", 1, 3, n=1) == [
        Match("ch 3", 1, "Ilse Marrow, whom the dockers called “the salt widow”, sold thornwick rope.")]


def test_find_scenes_keeps_to_its_range_and_drops_no_match(data):
    assert find_scenes(data, BOOK, "thornwick", 1, 2) == []
    assert [m.label for m in find_scenes(data, BOOK, "nightfall", 2, 3, n=9)] == ["ch 2", "ch 3", "ch 3", "ch 3"]
    assert find_scenes(data, BOOK, "zzz", 1, 3) == []


def test_find_scenes_never_opens_a_file_past_its_limit(data):
    (data / BOOK / "sections" / "s03.json").write_text("{ corrupt", encoding="utf-8")
    assert find_scenes(data, BOOK, "Corvin brambleglass", 1, 2) == [
        Match("ch 2", 1, "Corvin Ashby polished brambleglass lenses all night.")]


def test_find_scenes_returns_no_summary(data):
    for match in find_scenes(data, BOOK, "nightfall", 1, 3, n=9):
        assert "nightfall" not in match.sentence and "does the" not in match.sentence


def test_find_scenes_refuses_a_bad_range(data):
    with pytest.raises(ValueError, match="bad search range"):
        find_scenes(data, BOOK, "Rook", 2, 1)


# --- finding a scene the reader describes in their own words ---

LONG_SENTENCE = ("Then the long fuse ran out, and the blast tore through the gallery where Zetty Calloway had stood "
                 "arguing for the motion until the very last moment of the count.")

# (section, scene) -> the indexed summary and events the worker gives it, and a new character.
DESCRIBED = {
    ("ch 2", 1): ("A bomb under the assembly hall kills Zetty Calloway during the vote.",
                  ["The bomb detonates during the vote"], "Zetty Calloway"),
    ("ch 2", 2): ("Corvin Ashby hides a bomb in a crate of brambleglass lenses.",
                  ["Corvin Ashby hides the bomb"], None),
    ("ch 3", 2): ("The harbourmaster tells the crowd that nobody leaves the island tonight.",
                  ["The harbourmaster closes the island"], None),
    ("ch 3", 3): ("Ilse Marrow counts the votes in the assembly rooms with the clerks.",
                  ["Ilse Marrow counts the votes"], None),
}


def described_split() -> dict:
    split = fixture_split()
    split["units"] = [split["units"][0],
                      _story(1, [{"role": "title", "text": "Chapter 1"}], [
                          ["Tamsin Rook rowed the ferry across the grey estuary at first light.",
                           "Mist hung over the water."],
                          ["“Nobody leaves the island tonight,” said the harbourmaster to the crowd.",
                           "Tamsin Rook stayed by the boats."],
                      ]),
                      _story(2, [{"role": "title", "text": "Chapter 2"}], [
                          ["The assembly hall filled before the vote.", LONG_SENTENCE],
                          ["Corvin Ashby packed his lenses into a crate."],
                      ]),
                      _story(3, [{"role": "title", "text": "Chapter 3"}], [
                          ["Ilse Marrow mended nets on the thornwick quay."],
                          ["Rain fell on the thornwick roofs."],
                          ["Ilse Marrow sat with the clerks until dawn."],
                      ])]
    split["source_words"] = sum(_unit_words(u) for u in split["units"])
    return split


def described_worker(step) -> str:
    reply = valid_reply(step)
    for scene in reply["scenes"]:
        if (reply["section"], scene["scene"]) in DESCRIBED:
            summary, events, new = DESCRIBED[(reply["section"], scene["scene"])]
            scene["summary"], scene["events"] = summary, events
            if new:
                scene["characters"].append({"name": new, "line": "dies in the blast", "new": True})
    return json.dumps(reply, ensure_ascii=False)


@pytest.fixture
def described(tmp_path):
    write_split(tmp_path, BOOK, described_split())
    run(tmp_path, BOOK, INSTRUCTIONS, described_worker)
    return tmp_path


def found(data, description, lo=1, hi=3):
    return [(m.label, m.scene) for m in find_scenes(data, BOOK, description, lo, hi)]


def test_find_matches_other_forms_of_a_word(described):
    assert found(described, "killed") == [("ch 2", 1)]
    assert found(described, "a bomb detonated and killed Zeta") == [("ch 2", 1)]


@pytest.mark.parametrize("name", ["Zetty", "zeta", "Zet"])
def test_find_matches_a_name_typed_short_or_a_letter_off(described, name):
    assert found(described, name, 2, 2) == [("ch 2", 1)]


def test_find_matches_a_word_start_only_against_names(described):
    assert found(described, "bom") == []


@pytest.mark.parametrize("description", [
    "“Nobody leaves the island tonight,” said the harbourmaster to the crowd.",
    '"nobody leaves the island tonight," said the harbourmaster to the crowd',
    'it starts "NOBODY LEAVES THE ISLAND TONIGHT," SAID',
    "Nobody leaves this island tonight, said the harbourmaster to the crowd",
])
def test_find_returns_a_quoted_opening_alone(described, description):
    assert find_scenes(described, BOOK, description, 1, 3) == [
        Match("ch 1", 2, "“Nobody leaves the island tonight,” said the harbourmaster to the crowd.")]


def test_find_takes_a_short_fragment_as_words_not_a_quote(described):
    assert found(described, "nobody leaves the island tonight") == [("ch 1", 2), ("ch 3", 2)]


def test_find_drops_a_match_under_half_the_best(described):
    assert found(described, "a bomb killed Zetty at the vote in the assembly hall") == [("ch 2", 1)]
    assert found(described, "the bomb at the vote in the assembly") == [("ch 2", 1), ("ch 3", 3)]


def test_find_drops_one_word_hits_unless_the_best_is_one(described):
    assert found(described, "bomb vote") == [("ch 2", 1)]
    assert found(described, "bomb") == [("ch 2", 1), ("ch 2", 2)]


def test_find_ignores_the_words_that_say_where_the_reader_is(described):
    assert found(described, "chapter 2, part 2, the scene with the bomb") == [("ch 2", 1), ("ch 2", 2)]


def test_find_shows_the_best_matching_sentence_cut_round_its_hits(described):
    assert find_scenes(described, BOOK, "the motion and the count when Zeta was killed", 1, 3) == [
        Match("ch 2", 1, "…through the gallery where Zetty Calloway had stood arguing for the motion until the very "
                         "last moment of the count.")]


def test_best_sentence_takes_the_most_hits_and_the_earlier_on_ties():
    paragraphs = ["A quiet start.", "The vote came late. The bomb went off during the vote. The bomb was small."]
    assert best_sentence(paragraphs, {"bomb", "vot"}, set()) == "The bomb went off during the vote."
    assert best_sentence(paragraphs, {"bomb"}, set()) == "The bomb went off during the vote."


def test_best_sentence_matches_a_name_typed_short():
    assert best_sentence(["A quiet start.", "Zetty Calloway stood up."], {"zet"}, {"zetty", "calloway"}) == (
        "Zetty Calloway stood up.")


def test_best_sentence_falls_back_to_the_opening():
    assert best_sentence(["A quiet start. More.", "Zetty stood up."], {"bomb"}, set()) == "A quiet start."


def test_best_sentence_cuts_a_long_sentence_on_both_sides():
    words = [f"w{i}" for i in range(40)]
    words[25] = "bomb"
    assert best_sentence([" ".join(words) + "."], {"bomb"}, set()) == "…" + " ".join(words[6:26]) + "…"


def test_an_opening_scattered_through_a_long_description_is_not_quoted():
    assert not _quotes_opening("he turned around when the bomb went off and decided to go home", ["He turned to go."])
    assert _quotes_opening("he then turned to go", ["He turned to go."])
    opening = ["He turned slowly toward the door and walked out into the cold night."]
    assert _quotes_opening("he turned slowly toward the door and walked out into the cold evening", opening)
    assert _quotes_opening("he turned slowly toward the old door and walked out into the cold night", opening)


def test_a_doubled_final_l_s_or_z_is_not_undoubled():
    assert _stem("killed") == _stem("kills") == _stem("kill") == "kill"
    assert _stem("buzzed") == _stem("buzz")


def test_no_s_is_stripped_after_another_s():
    assert _stem("glass") == _stem("glasses") == "glass"
