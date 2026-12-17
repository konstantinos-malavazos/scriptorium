import io
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from bot import discuss, openclaw
from bot.discuss import (ASK_LIMIT_LINE, BROKEN_LINE, MATCHES_LINE, NO_MATCH_LINE, NO_POSITION_LINE, PAST_LINE,
                         USAGE_LINE, WHERE_IN_LINE)
from bot.new_thread import NOT_A_BOOK_THREAD_LINE, UNKNOWN_BOOK_LINE
from core.brief import RECAP_WORDS_MAX, recap_words
from core.cut import FALLBACK
from core.extract import run
from core.reader import LIMIT_HINT, READER_FILE
from core.support import RECAP_CLOSING, SUPPORT_INSTRUCTIONS, unsupported
from tests.epub_fixture import write_epub
from tests.index_fixture import StubWorker, fixture_split, write_split

BOOK = "fx"
THREAD = "500"
NAME = "Fx Book — Some Writer"
INSTRUCTIONS = "# Worker instructions\n\nReply with one JSON object."
REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "bot" / "SKILL.md"


@pytest.fixture
def data(tmp_path):
    write_split(tmp_path, BOOK, fixture_split())
    run(tmp_path, BOOK, INSTRUCTIONS, StubWorker())
    write_epub(tmp_path / BOOK / f"{BOOK}.epub", [("a.xhtml", "<p>x</p>")], title="Fx Book", authors=["Some Writer"])
    (tmp_path / "threads.json").write_text(json.dumps({THREAD: BOOK}), encoding="utf-8")
    return tmp_path


def say(data, capsys, *argv, thread=("--thread", THREAD)):
    code = discuss.main([*argv, *thread, "--data-dir", str(data)])
    out = capsys.readouterr()
    return code, out.out.rstrip("\n"), out.err


def check(data, capsys, monkeypatch, answer):
    monkeypatch.setattr("sys.stdin", io.StringIO(answer))
    return say(data, capsys, "check")


def saved(data):
    path = data / BOOK / READER_FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def saved_order(data) -> int | None:
    reader = saved(data)
    return None if reader is None else reader["order"]


# --- finding the book ---

def test_a_thread_nobody_recorded_is_not_a_book_thread(data, capsys):
    unrecorded = (2, NOT_A_BOOK_THREAD_LINE, "")
    assert say(data, capsys, "where", thread=("--thread", "999")) == unrecorded
    assert say(data, capsys, "where", thread=("--thread", "999", "--thread-name", "Other")) == unrecorded


def test_the_book_is_found_by_thread_name_when_the_id_is_unknown(data, capsys):
    assert say(data, capsys, "set", "ch 2 · scene 1", thread=("--thread", "999", "--thread-name", NAME))[:2] == (
        0, "Got it. Up to ch 2 · scene 1.")
    assert say(data, capsys, "where", thread=("--thread-name", NAME))[:2] == (0, "Up to ch 2 · scene 1.")


def test_a_thread_id_or_name_is_required(data, capsys):
    code, out, err = say(data, capsys, "where", thread=())
    assert (code, out) == (3, USAGE_LINE)
    assert "--thread" in err


@pytest.mark.parametrize("argv", [
    pytest.param(["read", "Kell", "--upto", "ch 2"], id="find's flag on read"),
    pytest.param(["read", "-Kell"], id="a key word that starts with a dash"),
    pytest.param(["read", "--section"], id="--section with no value"),
    pytest.param(["find", "the fight", "--within", "ch 1", "--upto", "ch 2"], id="both limits"),
    pytest.param(["set", "ch 2", "--start", "--end"], id="start and end"),
    pytest.param(["place"], id="place with no section"),
    pytest.param(["refresh"], id="no such command"),
    pytest.param(["recap", "ch 1"], id="recap takes no position"),
    pytest.param(["where", "--help"], id="help on a command"),
    pytest.param(["-h"], id="help on the script"),
])
def test_a_mistyped_command_answers_nothing_and_never_exits_2(data, capsys, argv):
    say(data, capsys, "set", "ch 2 · scene 1")
    code, out, err = say(data, capsys, *argv)
    assert (code, out) == (3, USAGE_LINE)
    assert err
    assert saved_order(data) == 2


def test_an_unplaced_thread_under_the_books_channel_gets_the_refusal_line(data, capsys):
    books = ("--parent", openclaw.BOOKS_CHANNEL_ID)
    assert say(data, capsys, "where", thread=books)[:2] == (3, UNKNOWN_BOOK_LINE)
    assert say(data, capsys, "where", thread=("--thread", "999", "--thread-name", "Other", *books))[:2] == (
        3, UNKNOWN_BOOK_LINE)
    assert say(data, capsys, "where", thread=("--parent", "123"))[:2] == (3, USAGE_LINE)


def test_a_reader_file_missing_a_key_gives_the_broken_line(data, capsys):
    (data / BOOK / READER_FILE).write_text(json.dumps({"order": 2}), encoding="utf-8")
    code, out, err = say(data, capsys, "where")
    assert (code, out) == (3, BROKEN_LINE)
    assert "Traceback" not in err


def test_an_unreadable_epub_gives_the_broken_line_when_finding_by_name(data, capsys):
    (data / BOOK / f"{BOOK}.epub").write_bytes(b"not a zip")
    code, out, err = say(data, capsys, "where", thread=("--thread", "999", "--thread-name", NAME))
    assert (code, out) == (3, BROKEN_LINE)
    assert err


def test_a_broken_index_never_shows_the_reader_a_path(data, capsys):
    (data / "threads.json").write_text(json.dumps({THREAD: "gone"}), encoding="utf-8")
    code, out, err = say(data, capsys, "set", "ch 1 · scene 1")
    assert (code, out) == (3, BROKEN_LINE)
    assert str(data) in err


# --- set and where ---

def test_set_saves_the_position_and_where_reads_it_back(data, capsys):
    assert say(data, capsys, "where")[:2] == (3, NO_POSITION_LINE)
    assert say(data, capsys, "set", "ch 2 · scene 1")[:2] == (0, "Got it. Up to ch 2 · scene 1.")
    assert saved(data) == {"label": "ch 2", "scene": 1, "order": 2}
    assert say(data, capsys, "where")[:2] == (0, "Up to ch 2 · scene 1.")


def test_a_bare_section_asks_where_in_it_and_moves_nothing(data, capsys):
    say(data, capsys, "set", "ch 1 · scene 1")
    assert say(data, capsys, "set", "ch 3")[:2] == (3, WHERE_IN_LINE.format(label="ch 3"))
    assert WHERE_IN_LINE.format(label="ch 3") == "Where in ch 3? Just started, finished, or describe the last scene."
    assert saved_order(data) == 1


@pytest.mark.parametrize("edge, line", [("--start", "Got it. Up to ch 3 · scene 1."),
                                        ("--end", "Got it. Up to ch 3 · scene 3.")])
def test_just_started_and_finished_take_the_first_and_last_scene(data, capsys, edge, line):
    assert say(data, capsys, "set", "ch 3", edge)[:2] == (0, line)


def test_moving_back_is_allowed(data, capsys):
    say(data, capsys, "set", "ch 3 · scene 2")
    assert say(data, capsys, "set", "ch 1 · scene 2")[:2] == (0, "Got it. Up to ch 1 · scene 2.")
    assert saved_order(data) == 1


@pytest.mark.parametrize("text, words", [("ch 9 · scene 1", "I can't find that section"),
                                         ("ch 3 · scene 7", "which scene?"), ("Cast", "which scene?")])
def test_a_position_the_book_does_not_have_is_asked_again_and_saves_nothing(data, capsys, text, words):
    code, out, _ = say(data, capsys, "set", text)
    assert code == 3 and words in out and "ch 2" not in out and "ch 3," not in out
    assert saved(data) is None


def test_an_unknown_section_with_start_is_refused(data, capsys):
    code, out, _ = say(data, capsys, "set", "ch 9", "--start")
    assert code == 3 and "I can't find that section" in out and saved(data) is None


def test_a_section_named_by_number_word_asks_where_in_the_label_the_book_uses(data, capsys):
    assert say(data, capsys, "set", "chapter 3")[:2] == (3, WHERE_IN_LINE.format(label="ch 3"))
    assert saved(data) is None
    assert say(data, capsys, "set", "chapter 3", "--start")[:2] == (0, "Got it. Up to ch 3 · scene 1.")
    assert saved_order(data) == 3


def test_scheme_prints_one_line_naming_only_the_first_label(data, capsys):
    code, out, _ = say(data, capsys, "scheme")
    assert (code, out) == (0, "Chapters go by number, like ch 1. Add the scene too, like ch 1 · scene 1.")
    assert "ch 2" not in out and "ch 3" not in out and "\n" not in out
    assert saved(data) is None


# --- place ---

def test_place_says_ok_at_or_behind_and_asks_before_a_section_past_the_reader(data, capsys):
    assert say(data, capsys, "place", "ch 1")[:2] == (3, NO_POSITION_LINE)
    say(data, capsys, "set", "ch 2 · scene 1")
    for section in ("ch 1", "ch 2", "Cast"):
        assert say(data, capsys, "place", section)[:2] == (0, "ok")
    assert say(data, capsys, "place", "ch 3")[:2] == (3, PAST_LINE)
    assert PAST_LINE == "That's past where you are — move there?"
    code, out, _ = say(data, capsys, "place", "ch 9")
    assert code == 3 and "I can't find that section" in out
    assert saved_order(data) == 2


def test_place_takes_a_section_by_its_number_word(data, capsys):
    say(data, capsys, "set", "ch 2 · scene 1")
    assert say(data, capsys, "place", "chapter 2")[:2] == (0, "ok")
    assert say(data, capsys, "place", "chapter 3")[:2] == (3, PAST_LINE)


# --- find ---

def test_find_with_no_limit_asks_up_to_where(data, capsys):
    assert say(data, capsys, "find", "Tamsin crossed a bridge")[:2] == (3, ASK_LIMIT_LINE)


def test_find_shows_label_and_first_sentence_only(data, capsys):
    code, out, _ = say(data, capsys, "find", "quillfeather bridge", "--within", "ch 1")
    lines = out.splitlines()
    assert code == 0 and lines[0] == MATCHES_LINE
    assert lines[1] == 'ch 1 · scene 1 — "Tamsin Rook crossed the quillfeather bridge at dusk."'
    assert "before nightfall" not in out  # the indexed summary is never shown
    assert saved(data) is None  # a match moves nothing until the reader says yes


def test_find_within_a_section_named_by_its_number_word(data, capsys):
    code, out, _ = say(data, capsys, "find", "quillfeather bridge", "--within", "chapter 1")
    assert code == 0 and out.splitlines()[1].startswith("ch 1 · scene 1")


def test_find_defaults_to_the_saved_section_and_never_opens_a_later_one(data, capsys):
    say(data, capsys, "set", "ch 2 · scene 1")
    (data / BOOK / "sections" / "s03.json").write_text("{not json", encoding="utf-8")
    assert say(data, capsys, "find", "Ilse Marrow thornwick")[:2] == (3, NO_MATCH_LINE)
    code, out, _ = say(data, capsys, "find", "Corvin brambleglass")
    assert code == 0 and "ch 2 · scene 1" in out


def test_find_up_to_a_percentage_and_refuses_anything_else(data, capsys):
    code, out, _ = say(data, capsys, "find", "Tamsin quillfeather", "--upto", "about 10%")
    assert code == 0 and out.splitlines()[1].startswith("ch 1 · scene")
    assert say(data, capsys, "find", "Tamsin", "--upto", "part two")[:2] == (3, LIMIT_HINT)


# --- read ---

def test_read_needs_a_position(data, capsys):
    assert say(data, capsys, "read", "Tamsin")[:2] == (3, NO_POSITION_LINE)


def test_read_opens_with_the_position_line_and_holds_nothing_past_it(data, capsys):
    say(data, capsys, "set", "ch 2 · scene 1")
    code, out, _ = say(data, capsys, "read", "Tamsin", "Ilse")
    assert code == 0 and out.splitlines()[0] == "Up to ch 2 · scene 1:"
    assert "Tamsin" in out and "Ilse" not in out and "thornwick" not in out


def test_read_a_named_section_whole_or_refuse_one_past_the_reader(data, capsys):
    say(data, capsys, "set", "ch 2 · scene 1")
    code, out, _ = say(data, capsys, "read", "--section", "ch 1")
    assert code == 0 and "## ch 1" in out
    assert say(data, capsys, "read", "anything", "--section", "ch 3")[:2] == (3, PAST_LINE)


def test_read_a_section_named_by_its_number_word(data, capsys):
    say(data, capsys, "set", "ch 2 · scene 1")
    code, out, _ = say(data, capsys, "read", "--section", "chapter 2")
    assert code == 0 and "## ch 2" in out
    assert say(data, capsys, "read", "anything", "--section", "chapter 3")[:2] == (3, PAST_LINE)


def test_recap_needs_a_position(data, capsys):
    assert say(data, capsys, "recap")[:2] == (3, NO_POSITION_LINE)


def test_recap_outside_a_book_thread_exits_2(data, capsys):
    assert say(data, capsys, "recap", thread=("--thread", "999")) == (2, NOT_A_BOOK_THREAD_LINE, "")


def test_recap_opens_with_the_position_line_and_holds_nothing_past_it(data, capsys):
    say(data, capsys, "set", "ch 2 · scene 1")
    code, out, _ = say(data, capsys, "recap")
    assert code == 0 and out.splitlines()[0] == "Up to ch 2 · scene 1:"
    assert "[ch 1 · 1]" in out and "[ch 2 · 1]" in out
    assert "ch 3" not in out and "Ilse" not in out and "thornwick" not in out
    assert "so far" not in out.lower()


def test_recap_stops_at_the_readers_scene(data, capsys):
    say(data, capsys, "set", "ch 3 · scene 2")
    code, out, _ = say(data, capsys, "recap")
    assert code == 0 and out.splitlines()[0] == "Up to ch 3 · scene 2:"
    assert "[ch 3 · 2]" in out and "[ch 3 · 3]" not in out


def test_recap_rebuilds_a_cut_that_drifted_from_the_saved_position(data, capsys):
    say(data, capsys, "set", "ch 2 · scene 1")
    (data / BOOK / "cut" / "position.json").unlink()
    assert say(data, capsys, "recap")[0] == 0
    assert (data / BOOK / "cut" / "position.json").exists()


# --- check ---

def test_check_passes_a_cited_answer_and_the_fallback(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    good = "Up to ch 2 · scene 1:\nTamsin Rook crossed the bridge [ch 1 · 1].\n"
    assert check(data, capsys, monkeypatch, good)[:2] == (0, "ok")
    fallback = f"Up to ch 2 · scene 1:\n{FALLBACK}\n"
    assert check(data, capsys, monkeypatch, fallback)[:2] == (0, "ok")


@pytest.mark.parametrize("answer", ["Up to ch 2 · scene 1:\nIlse sells rope [ch 3 · 1].",
                                    "Up to ch 3 · scene 1:\nTamsin crossed [ch 1 · 1].",
                                    "Up to ch 2 · scene 1:\nTamsin crossed a bridge."])
def test_check_fails_an_answer_past_the_reader_or_off_the_rules(data, capsys, monkeypatch, answer):
    say(data, capsys, "set", "ch 2 · scene 1")
    code, out, err = check(data, capsys, monkeypatch, answer)
    assert (code, out) == (1, "") and err.strip()


@pytest.mark.parametrize("hedge", ["No name for him appears in what you've read so far.",
                                   "No name for him appears in what you’ve read so far.",
                                   "Not named yet.",
                                   "He isn't named in what you've read so far.",
                                   "He isn’t NAMED here."])
def test_check_fails_a_cited_answer_that_hedges_about_what_the_reader_has_not_seen(data, capsys, monkeypatch, hedge):
    say(data, capsys, "set", "ch 2 · scene 1")
    answer = f"Up to ch 2 · scene 1:\nAn old ferryman [ch 1 · 1]. {hedge}\n"
    code, out, err = check(data, capsys, monkeypatch, answer)
    assert (code, out) == (1, "") and "say nothing about what is missing" in err


@pytest.mark.parametrize("answer", [f"Up to ch 2 · scene 1:\n{FALLBACK}\n",
                                    "Up to ch 2 · scene 1:\nTamsin later says the bridge is old [ch 1 · 1].\n",
                                    "Up to ch 2 · scene 1:\nTamsin Rook crossed the bridge [ch 1 · 1].\n"])
def test_check_passes_the_exact_fallback_a_narrative_later_and_a_plain_cited_answer(data, capsys, monkeypatch, answer):
    say(data, capsys, "set", "ch 2 · scene 1")
    assert check(data, capsys, monkeypatch, answer)[:2] == (0, "ok")


def test_check_rebuilds_a_cut_that_drifted_from_the_saved_position(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    (data / BOOK / "cut" / "position.json").unlink()
    good = "Up to ch 2 · scene 1:\nTamsin Rook crossed the bridge [ch 1 · 1].\n"
    assert check(data, capsys, monkeypatch, good)[:2] == (0, "ok")
    assert (data / BOOK / "cut" / "position.json").exists()


def test_check_needs_a_position(data, capsys, monkeypatch):
    assert check(data, capsys, monkeypatch, "x")[:2] == (3, NO_POSITION_LINE)


def check_recap(data, capsys, monkeypatch, recap, support=lambda pairs, reasons: []):
    """`check --recap` on `recap`, with `support` standing in for the support model's run (default: it
    finds every sentence supported)."""
    monkeypatch.setattr("sys.stdin", io.StringIO(recap))
    monkeypatch.setattr(discuss, "_support_errors", support)
    return say(data, capsys, "check", "--recap")


def test_check_recap_prints_the_checked_recap_with_its_citations_removed(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    recap = ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]. She waits on the far bank "
             "[ch 2 · 1], watching the river.\n\nAsk me about anyone else.\n")
    code, out, err = check_recap(data, capsys, monkeypatch, recap)
    assert (code, err) == (0, "")
    assert out == ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge. She waits on the far bank, "
                   "watching the river.\n\nAsk me about anyone else.")


@pytest.mark.parametrize("recap", ["Up to ch 2 · scene 1:\nIlse sells rope [ch 3 · 1].",
                                   "Up to ch 3 · scene 1:\nTamsin crossed [ch 1 · 1].",
                                   "Up to ch 2 · scene 1:\nTamsin crossed a bridge.",
                                   "Up to ch 2 · scene 1:\nAn old ferryman [ch 1 · 1]. He isn't named here.\n"])
def test_check_recap_fails_what_check_fails_and_prints_nothing(data, capsys, monkeypatch, recap):
    say(data, capsys, "set", "ch 2 · scene 1")
    assert check(data, capsys, monkeypatch, recap)[0] == 1
    code, out, err = check_recap(data, capsys, monkeypatch, recap)
    assert (code, out) == (1, "") and err.strip()


@pytest.mark.parametrize("stray", ["the [bridge", "the bridge]"])
def test_check_recap_fails_a_bracket_left_after_the_citations_go(data, capsys, monkeypatch, stray):
    say(data, capsys, "set", "ch 2 · scene 1")
    recap = f"Up to ch 2 · scene 1:\nTamsin Rook crossed {stray} [ch 1 · 1].\n"
    code, out, err = check_recap(data, capsys, monkeypatch, recap)
    assert (code, out) == (1, "") and "bracket" in err


STRAY_RECAP = "Up to ch 1 · scene 2:\nTamsin Rook crosses the bridge while Orrin Vale watches [ch 1 · 1].\n"
BARE_TERM_RECAP = "Up to ch 1 · scene 2:\nTamsin Rook carries quillfeather over the bridge [ch 1 · 1].\n"
UNGLOSSED_QUILLFEATHER = ('"quillfeather" is a book term: put its plain meaning right after its first use (after the '
                          'whole name when it is part of one), in words from its Terms line, set off by dashes (—) '
                          'or commas, or use those plain words instead of it')


def test_check_recap_fails_a_name_outside_who_is_in_play(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 1 · scene 2")  # Orrin Vale is known here but not in play
    code, out, err = check_recap(data, capsys, monkeypatch, STRAY_RECAP)
    assert (code, out) == (1, "")
    assert err.splitlines() == ['"Orrin Vale" is not in "Who is in play": leave them out, or say only what their '
                                'cited line says they do ("the one who …"), never a role or title no line gives them']
    assert "role the material gives" not in err


def test_check_recap_fails_a_listed_term_left_without_its_gloss(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 1 · scene 2")
    code, out, err = check_recap(data, capsys, monkeypatch, BARE_TERM_RECAP)
    assert (code, out) == (1, "")
    assert err.splitlines() == [UNGLOSSED_QUILLFEATHER]


def test_check_recap_fails_a_clause_comma_after_a_term_as_its_gloss(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 1 · scene 2")
    recap = ("Up to ch 1 · scene 2:\nTamsin Rook carries the Great Quillfeather, where ninety died, over the bridge "
             "[ch 1 · 1].\n")
    code, out, err = check_recap(data, capsys, monkeypatch, recap)
    assert (code, out) == (1, "")
    assert err.splitlines() == [UNGLOSSED_QUILLFEATHER]


def test_check_recap_passes_a_term_glossed_after_its_first_use(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 1 · scene 2")
    recap = ("Up to ch 1 · scene 2:\nTamsin Rook carries quillfeather — a thing from ch 1 — over the bridge "
             "[ch 1 · 1].\n\nAsk me about anyone else.\n")
    code, out, err = check_recap(data, capsys, monkeypatch, recap)
    assert (code, err) == (0, "")
    assert out == ("Up to ch 1 · scene 2:\nTamsin Rook carries quillfeather — a thing from ch 1 — over the bridge."
                   "\n\nAsk me about anyone else.")


def test_check_recap_passes_a_term_glossed_where_it_opens_a_sentence_and_used_bare_later(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 1 · scene 2")
    recap = ("Up to ch 1 · scene 2:\nIt starts at the bridge [ch 1 · 1]. Quillfeather, a thing from ch 1, is what "
             "Tamsin Rook carries [ch 1 · 1]. Everyone expects quillfeather to cross the bridge with her [ch 1 · 1].\n")
    assert check_recap(data, capsys, monkeypatch, recap)[0] == 0


@pytest.mark.parametrize("answer", [STRAY_RECAP, BARE_TERM_RECAP])
def test_check_recap_rules_on_names_and_terms_leave_answers_alone(data, capsys, monkeypatch, answer):
    say(data, capsys, "set", "ch 1 · scene 2")
    assert check(data, capsys, monkeypatch, answer)[:2] == (0, "ok")


def test_check_without_recap_still_prints_ok_for_the_same_text(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    assert check(data, capsys, monkeypatch, "Up to ch 2 · scene 1:\nTamsin crossed [ch 1 · 1].\n")[:2] == (0, "ok")


def long_recap(words: int) -> str:
    """A recap `check --recap` otherwise passes, with `words` words after line 1 once its citations go."""
    padding = " slowly" * (words - 22)
    return (f"Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]. She waits on the far "
            f"bank [ch 2 · 1], watching the river{padding}.\n\nAsk me about anyone else.\n")


def test_check_recap_fails_a_recap_over_400_words_and_gives_the_count(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    code, out, err = check_recap(data, capsys, monkeypatch, long_recap(401))
    assert (code, out) == (1, "")
    assert err.strip() == "the recap is 401 words after its first line: cut it to 400 or fewer"


def test_check_recap_passes_a_recap_of_exactly_400_words(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    code, out, err = check_recap(data, capsys, monkeypatch, long_recap(400))
    assert (code, err) == (0, "")
    assert recap_words(out) == RECAP_WORDS_MAX


def test_the_word_cap_leaves_answers_alone(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    assert check(data, capsys, monkeypatch, long_recap(401))[:2] == (0, "ok")


def test_check_recap_needs_a_position(data, capsys, monkeypatch):
    assert check_recap(data, capsys, monkeypatch, "x")[:2] == (3, NO_POSITION_LINE)


SUPPORTED_RECAP = ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]. She waits on the far "
                   "bank [ch 2 · 1].\n\nAsk me about anyone else.\n")


class support_run:
    """A stand-in support run answering its calls with `results` in turn (a callable gets the pairs); the
    pairs of each call go in `.seen`."""

    def __init__(self, *results):
        self.results, self.seen = results, []

    def __call__(self, pairs, reasons):
        self.seen.append(pairs)
        result = self.results[len(self.seen) - 1]
        if isinstance(result, Exception):
            raise result
        if result is None:
            reasons.append("the support run failed: exit 1: stub")
        return result(pairs, reasons) if callable(result) else result


def test_check_recap_fails_a_sentence_with_no_citation_and_never_asks_the_model(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    run = support_run()
    recap = "Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]. She waits there.\n"
    code, out, err = check_recap(data, capsys, monkeypatch, recap, run)
    assert (code, out, run.seen) == (1, "", [])
    [line] = err.splitlines()
    assert line.startswith('sentence 2 ("She waits there')
    assert line.endswith("no citation: end it with the citation of the line it comes from")


def test_check_recap_fails_a_citation_past_the_reader_without_naming_what_comes_later(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    run = support_run()
    recap = ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]. She waits on the far "
             "bank [ch 3 · 1].\n")
    code, out, err = check_recap(data, capsys, monkeypatch, recap, run)
    assert (code, out, run.seen) == (1, "", [])
    assert "sentence 2: [ch 3 · 1]: the material prints no line with this citation" in err.splitlines()
    assert not any(later in err for later in ("Ilse", "Marrow", "thornwick", "rope", "docks"))


@pytest.mark.parametrize("recap", [STRAY_RECAP, BARE_TERM_RECAP])
def test_check_recap_never_asks_the_model_while_a_mechanical_check_fails(data, capsys, monkeypatch, recap):
    say(data, capsys, "set", "ch 1 · scene 2")
    run = support_run()
    assert check_recap(data, capsys, monkeypatch, recap, run)[:2] == (1, "")
    assert run.seen == []


def test_check_recap_asks_the_model_once_with_every_tagged_sentence_and_posts_the_recap(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    run = support_run([])
    code, out, err = check_recap(data, capsys, monkeypatch, SUPPORTED_RECAP, run)
    assert (code, err) == (0, "")
    assert out == ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge. She waits on the far bank."
                   "\n\nAsk me about anyone else.")
    [pairs] = run.seen
    assert [(p["n"], p["sentence"]) for p in pairs] == [
        (1, "Tamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]."), (2, "She waits on the far bank [ch 2 · 1].")]
    assert all(p["cited"] for p in pairs)


def test_check_recap_fails_a_sentence_the_model_finds_unsupported_and_quotes_it(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    reply = json.dumps({"unsupported": [{"n": 2, "why": "the line has her sleep there, not wait"}]})
    run = support_run(lambda pairs, reasons: unsupported(reply, pairs))
    code, out, err = check_recap(data, capsys, monkeypatch, SUPPORTED_RECAP, run)
    assert (code, out, len(run.seen)) == (1, "", 1)
    [line] = err.splitlines()
    assert line.startswith('sentence 2 ("She waits on the far bank')
    assert "says more than [ch 2 · 1] does: the line has her sleep there, not wait" in line


def test_check_recap_retries_a_failed_support_run_once_then_fails_closed(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    run = support_run(None, None)
    code, out, err = check_recap(data, capsys, monkeypatch, SUPPORTED_RECAP, run)
    assert (code, out, err.splitlines()[-1], len(run.seen)) == (1, "", discuss.SUPPORT_FAILED_LINE, 2)


def test_check_recap_passes_when_the_retried_support_run_finds_it_supported(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    run = support_run(None, [])
    code, out, err = check_recap(data, capsys, monkeypatch, SUPPORTED_RECAP, run)
    assert (code, err, len(run.seen)) == (0, "", 2)
    assert out.endswith("She waits on the far bank.\n\nAsk me about anyone else.")


def test_check_recap_posts_a_sentence_with_two_citations_cleanly(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    recap = "Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1] [ch 2 · 1].\n"
    code, out, err = check_recap(data, capsys, monkeypatch, recap)
    assert (code, err) == (0, "")
    assert out == "Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge."


SUPPORT_PAIRS = [{"n": 1, "sentence": "Tamsin Rook crossed the bridge [ch 1 · 1].", "citations": ["ch 1 · 1"],
                  "cited": ["- [ch 1 · 1] Tamsin Rook crossed the bridge at dusk."], "context": []}]


def test_the_support_run_is_one_agent_exec_on_the_bots_model_at_its_default_thinking(monkeypatch):
    sent = []

    def call(args):
        cwd = Path(args[args.index("--cwd") + 1])
        sent.append((args, Path(args[args.index("--message-file") + 1]).read_text(encoding="utf-8"),
                     list(cwd.iterdir()), cwd))
        return json.dumps({"payloads": [{"text": '{"unsupported": []}'}]})
    monkeypatch.setattr(openclaw, "call", call)
    assert discuss._support_errors(SUPPORT_PAIRS, []) == []
    [(args, message, in_cwd, cwd)] = sent
    assert args[:2] == ["agent", "exec"] and "--json" in args and "--thinking" not in args
    assert args[args.index("--model") + 1] == discuss.SUPPORT_MODEL == "deepseek/deepseek-v4-flash"
    assert args[args.index("--timeout") + 1] == str(discuss.SUPPORT_TIMEOUT_S)
    assert message.startswith(SUPPORT_INSTRUCTIONS.read_text(encoding="utf-8").rstrip())
    assert "Tamsin Rook crossed the bridge [ch 1 · 1]." in message
    assert in_cwd == [] and not cwd.exists()


@pytest.mark.parametrize("outcome", [openclaw.OpenClawError("exit 2: timed out"), "", "Every sentence is fine.",
                                     '{"unsupported": [{"n": 7, "why": "no such sentence"}]}'])
def test_a_support_run_that_fails_or_answers_off_shape_is_none_never_a_pass(monkeypatch, outcome):
    def call(args):
        if isinstance(outcome, Exception):
            raise outcome
        return json.dumps({"payloads": [{"text": outcome}]})
    monkeypatch.setattr(openclaw, "call", call)
    reasons = []
    assert discuss._support_errors(SUPPORT_PAIRS, reasons) is None
    assert len(reasons) == 1 and reasons[0].startswith("the support run")


def test_a_support_run_past_its_deadline_raises_and_names_the_reason(monkeypatch):
    def call(args):
        raise openclaw.OpenClawError("exit 1: Command reached its deadline")
    monkeypatch.setattr(openclaw, "call", call)
    reasons = []
    with pytest.raises(discuss.SupportTimeout):
        discuss._support_errors(SUPPORT_PAIRS, reasons)
    assert reasons == ["the support run failed: exit 1: Command reached its deadline"]


def test_the_support_run_waits_450_seconds():
    assert discuss.SUPPORT_TIMEOUT_S == 450


def test_check_recap_does_not_retry_a_timed_out_support_run(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    reason = "the support run failed: exit 1: Command reached its deadline"

    def timed_out(pairs, reasons):
        reasons.append(reason)
        raise discuss.SupportTimeout
    seen = []
    code, out, err = check_recap(data, capsys, monkeypatch, SUPPORTED_RECAP,
                                 lambda pairs, reasons: seen.append(pairs) or timed_out(pairs, reasons))
    assert (code, out, len(seen)) == (1, "", 1)
    assert err.splitlines() == [reason, discuss.SUPPORT_FAILED_LINE]


def test_check_recap_prints_why_a_failed_support_run_failed_before_the_failing_line(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    code, out, err = check_recap(data, capsys, monkeypatch, SUPPORTED_RECAP, support_run(None, None))
    assert err.splitlines() == ["the support run failed: exit 1: stub"] * 2 + [discuss.SUPPORT_FAILED_LINE]


def test_check_recap_prints_no_reason_when_the_retry_passes(data, capsys, monkeypatch):
    say(data, capsys, "set", "ch 2 · scene 1")
    assert check_recap(data, capsys, monkeypatch, SUPPORTED_RECAP, support_run(None, []))[2] == ""


def test_a_support_run_turns_an_unsupported_reply_into_a_check_error(monkeypatch):
    reply = '{"unsupported": [{"n": 1, "why": "the line says she crossed at dusk"}]}'
    monkeypatch.setattr(openclaw, "call", lambda args: json.dumps({"payloads": [{"text": reply}]}))
    errors = discuss._support_errors(SUPPORT_PAIRS, [])
    assert errors is not None and len(errors) == 1
    assert errors[0].startswith("sentence 1 (") and "the line says she crossed at dusk" in errors[0]


# --- the skill ---

def test_the_skill_runs_only_the_bot_scripts_and_keeps_the_books_channel_rule():
    text = SKILL.read_text(encoding="utf-8")
    commands = re.findall(r"python3 -m (\S+)", text)
    assert commands and set(commands) <= {"bot.index_bot", "bot.discuss"}
    assert "bot.discuss" in commands
    for banned in ("sections/", ".epub", "coming soon", openclaw.BOOKS_CHANNEL_ID, openclaw.GUILD):
        assert banned not in text, banned
    assert not re.search(r"(?<![\w-])index/", text)  # the model name deepseek-index/... is not a path
    assert not re.search(r"\d{15,}", text)  # no Discord id of any kind
    status_calls = [line for line in text.splitlines() if "bot.index_bot status" in line]
    assert status_calls and all("--thread-name" in c and "--parent" in c for c in status_calls)
    discuss_calls = [line for line in text.splitlines() if re.search(r"bot\.discuss \w+ ", line)]
    assert discuss_calls and all("--thread-name" in c and "--parent" in c for c in discuss_calls)
    flat = " ".join(text.split())
    assert "answer nothing" in flat.casefold()
    assert f'"{UNKNOWN_BOOK_LINE}"' in flat


def test_the_skill_carries_on_only_on_exit_2_with_the_marker_line():
    text = SKILL.read_text(encoding="utf-8")
    rules = [" ".join(rule.split()) for rule in re.split(r"\n\s*- ", text)]
    carry_on = [rule for rule in rules if "carry on as usual" in rule]
    assert len(carry_on) == 1
    assert re.search(r"\bexits? 2\b", carry_on[0]) and f"`{NOT_A_BOOK_THREAD_LINE}`" in carry_on[0]
    assert NOT_A_BOOK_THREAD_LINE == "not a book thread"
    assert "'\\''" in text  # the rule for an apostrophe inside single quotes


def test_the_skill_relays_only_the_last_line_a_script_printed():
    # If exec merges stderr into what the agent sees, only the last line is the script's reply.
    flat = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert "Reply with the last line the command printed, word for word" in flat
    assert "exits 0 or 3 and the last line it printed is another line" in flat
    assert "**3**: reply with the last line it printed, word for word" in flat
    assert "Exit 3: reply with the last line it printed." in flat
    assert "what it printed, word for word" not in flat
    assert "reply with the printed line." not in flat.split("### Answering")[1]


def test_the_skill_answers_from_what_read_printed_and_keeps_the_one_fallback_word_for_word():
    flat = " ".join(SKILL.read_text(encoding="utf-8").split())
    answering = flat.split("### Answering")[1]
    assert "answer from whatever the output holds that bears on the question" in answering
    assert "and stop after what you can cite: say nothing about what is missing" in answering
    assert f"only when the output holds nothing on the question, the whole answer after line 1 is exactly `{FALLBACK}`" in answering
    never = "Never reword that line (no \"isn't named\", \"not yet\" or \"so far\" of your own) and never hint that something comes later;"
    assert never in answering
    rejects = ("`check` rejects the fallback's words (\"so far\", \"what you've read\", \"not yet\", \"isn't named\", "
               "\"not named\") anywhere but in the exact fallback.")
    assert rejects in answering
    assert "write \"the book hasn't said\" only as a cited sentence" in answering
    rest = answering.replace(never, "").replace(rejects, "").replace(FALLBACK, "")
    for banned in ("isn't named", "not yet", "so far", "later"):
        assert banned not in rest, banned
    assert "read 'the captain'\\''s log'" in answering  # an apostrophe in the key words


def test_the_skill_confirms_the_position_then_recaps_from_what_recap_printed():
    text = SKILL.read_text(encoding="utf-8")
    flat = " ".join(text.split())
    assert '| "refresh me", "remind me what happened", "where were we?", `/recap` | `where`, then `recap`, then `check --recap` |' in flat
    recapping = flat.split("### Recapping")[1]
    assert '"Last time: <section> · scene <k> — still there?"' in recapping
    assert re.search(r"python3 -m bot\.discuss recap --thread ", text)
    assert "line 1 is exactly the first line `recap` printed" in recapping
    assert "300 to 350 words, never over 400 (`check` counts them)" in recapping and "never write `[chapter 0]`" in recapping
    assert "never list the book's sections" in recapping
    assert "`place 'ch 9'`" in recapping and "`read --section" in recapping and "`read 'Kell'`" in recapping
    assert "story so far" not in flat.casefold()


def test_the_skill_writes_a_recap_in_sentences_and_posts_what_check_recap_printed():
    text = SKILL.read_text(encoding="utf-8")
    recapping = " ".join(text.split("### Recapping")[1].split())
    assert "full sentences in short paragraphs, never notes or fragments" in recapping
    assert "open with one or two sentences that say which scene the reader reached and what happens in it" in recapping
    assert "introduce each one by who they are the first time you name them" in recapping
    assert "then two or three full sentences on the earlier story" in recapping
    assert "told through what the people in \"Who is in play\" do, not scene by scene" in recapping
    assert "name only the people in \"Who is in play\": introduce each one" in recapping
    assert ("Anyone else is left out or is \"the one who …\" in the words of their cited line, never a made-up role; "
            "never write a list of bare names") in recapping
    assert "a role (\"a guard\")" not in recapping
    assert "Name at most about eight people" not in recapping
    assert ("a plan, wish or decision stays one (\"resolves to have him trained\" never becomes \"was trained\"); "
            "never generalise past what a cited line says") in recapping
    assert "prepares to" not in recapping
    assert ("at the end of every sentence but the closing line, one per line it draws on. Write only what its cited "
            "lines say.") in recapping
    assert "at most one per sentence" not in recapping
    assert f'end with the line "{RECAP_CLOSING}"' in recapping
    assert "Post exactly what it printed, every line but the `EXIT:` line, and nothing else" in recapping
    assert "never post the recap you wrote with its citations" in recapping
    assert re.search(r"python3 -m bot\.discuss check --recap --thread .* <<'ANSWER'$", text, re.MULTILINE)
    assert "Also around:" not in recapping


def test_the_skill_offers_no_stand_alone_signpost_for_the_earlier_story():
    assert "whole story before the latest sections" not in SKILL.read_text(encoding="utf-8")


def test_the_skill_runs_one_command_per_exec_call_and_never_the_terminal_tool():
    flat = " ".join(SKILL.read_text(encoding="utf-8").split("## /index-book")[0].split())
    assert ("Run each command exactly as written here, one per exec call; never put two `python3 -m` commands "
            "in one call or add any other command; never call `terminal`.") in flat


def test_the_skill_glosses_a_book_term_on_first_use_only_from_the_terms_block():
    flat = " ".join(SKILL.read_text(encoding="utf-8").split())
    answering = flat.split("### Answering")[1].split("### Recapping")[0]
    recapping = flat.split("### Recapping")[1]
    first_use = "The first time the answer uses one of the book's own terms"
    assert first_use in answering
    assert "taken only from the `# Terms` or `# Glossary` part of what `read` printed" in answering
    assert "never explain a term those parts do not hold" in answering
    assert ("a `## Terms` word: use it only where needed, glossed right after its first use in plain words from "
            "its line, set off by commas or dashes (—), never a hyphen, or replaced by those words. Keep every "
            "other word as printed, never explained or swapped;") in recapping
    assert "in plain words; their names are book terms too" not in recapping


def test_the_skill_keeps_start_and_end_for_a_whole_section_and_sends_a_part_to_set_or_find():
    flat = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert ("| in the same message, they just started / finished that section itself" in flat
            and "| `set '<section>' --start` / `--end` |" in flat)
    row = flat.split("| a part of a section: ")[1].split(" | ")
    assert '"part 2 of ch 4", "halfway through ch 4", "the second half of ch 4"' in row[0]
    assert row[1] == "`set '<section>'`"
    assert "`find '<their description>' --within '<section>'`" in row[2]
    assert "Never `--start` or `--end` for a part of a section" in row[2]


def test_the_skill_passes_within_only_for_a_section_the_reader_named():
    flat = " ".join(SKILL.read_text(encoding="utf-8").split())
    row = flat.split("| a description of the scene they reached | ")[1].split(" | ")
    assert "`find '<their description>'`" in row[0]
    assert "`--within '<section>'` only when they named a section the way the book prints it" in row[0]
    assert 'never a "part" word like "part 2" or "the second half"' in row[0]
    assert "with nothing that names a section, no `--within`" in row[0]
    assert "without the position words" in row[0]


def test_the_skill_explains_the_naming_only_through_the_scheme_command(data):
    flat = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert ('| "how do I name it?", "show me the labels", "what are the sections called?" '
            '| `scheme` | reply with the printed line, word for word |') in flat
    assert "never list the book's sections (explain how they are named only with `scheme`)" in flat
    thread = {"<this thread's id>": THREAD, "'<this thread's name>'": quoted(NAME), "<the parent channel's id>": "123"}
    code, out = run_in_shell(skill_line("bot.discuss set"), data, **thread, **{"set 'ch 6 · scene 3'": "scheme"})
    assert (code, out) == (0, "Chapters go by number, like ch 1. Add the scene too, like ch 1 · scene 1.")


def test_the_skill_takes_a_lone_section_name_as_a_position_and_falls_back_to_a_question(data):
    flat = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert ('| a message that is only a section\'s name, as the book heads it (a printed title or subtitle, '
            'or a label or number), with no question in it: "Bonds", "ch 4" | `set \'<the message>\'` |') in flat
    assert ("If `set` says it can't find that section, relay that line when the message is shaped like a label "
            'or a number ("ch 99", "chapter 99", "§ 70", "17"). Only a lone word or phrase that is not shaped '
            "like a label or number is not a section: answer it as a question" in flat
            and "do not relay that line" in flat)
    assert "and nothing else, unless the table says otherwise for that row (the lone section name)." in flat
    thread = {"<this thread's id>": THREAD, "'<this thread's name>'": quoted(NAME), "<the parent channel's id>": "123"}
    code, out = run_in_shell(skill_line("bot.discuss set"), data, **thread, **{"set 'ch 6 · scene 3'": "set 'ch 3'"})
    assert (code, out) == (3, WHERE_IN_LINE.format(label="ch 3"))
    code, out = run_in_shell(skill_line("bot.discuss set"), data, **thread, **{"set 'ch 6 · scene 3'": "set 'Bonds'"})
    assert code == 3 and "I can't find that section" in out


def test_the_skill_sends_the_answer_to_check_only_through_the_quoted_heredoc():
    flat = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert ("The answer reaches `check` only through this quoted heredoc: never through `printf`, "
            "`echo … | base64 -d`, any other pipe or a temporary file.") in flat


def test_the_skill_fits_in_one_tool_result():
    # The bot reads SKILL.md as one tool result, cut silently at 16,000 characters; the JSON
    # wrapper and escaping add about 650, so the tail rules would be lost above this.
    assert len(SKILL.read_text(encoding="utf-8")) <= 14_500


def test_the_skill_holds_the_recap_check_call_until_check_ends():
    flat = " ".join(SKILL.read_text(encoding="utf-8").split())
    assert ("`check --recap` takes minutes: give that exec call `awaitResults: true`, so it "
            "returns only when `check` has ended; never call `process`.") in flat
    assert "process poll" not in flat


def test_the_skill_caps_a_recap_at_three_numbered_checks():
    # The cap is stated before the first check and counted by check number, so a model
    # reading "Exit 1" after a long wait knows which check it was on.
    recapping = " ".join(SKILL.read_text(encoding="utf-8").split("### Recapping")[1].split())
    step5 = recapping.split(" 5. Check it with `check --recap`")[1].split("Follow-ups are questions")[0]
    cap = "A recap gets 3 checks, no more; number each one: 1, 2, 3."
    assert cap in step5 and step5.index(cap) < step5.index("python3 -m bot.discuss check --recap")
    assert ("Exit 1 on check 1 or 2: rewrite it, fixing every error printed, and run the next check. "
            "Exit 1 on check 3: stop; reply as in step 4 of \"Answering\".") in step5
    for gone in ("at most twice", "check again", "if it still fails"):
        assert gone not in step5, gone
    assert discuss.SUPPORT_FAILED_LINE.endswith("check the same recap again unchanged if this was check 1 or 2")


def quoted(text: str) -> str:
    """Reader text or a thread name in single quotes, the way bot/SKILL.md says to write it."""
    return "'" + text.replace("'", "'\\''") + "'"


def skill_line(start: str) -> str:
    return next(line.strip() for line in SKILL.read_text(encoding="utf-8").splitlines()
                if line.strip().startswith("cd ") and start in line)


def run_in_shell(line: str, data: Path, **values: str) -> tuple[int, str]:
    """Runs a command line from bot/SKILL.md through bash, against this checkout and `data`."""
    line = line.replace("cd ~/.openclaw/tools/scriptorium && python3",
                        f"cd {shlex.quote(str(REPO))} && {shlex.quote(sys.executable)}")
    line = line.replace("~/.openclaw/scriptorium", shlex.quote(str(data)))
    for placeholder, value in values.items():
        assert placeholder in line, placeholder
        line = line.replace(placeholder, value)
    done = subprocess.run(["bash", "-c", line], capture_output=True, text=True, timeout=60)
    return done.returncode, done.stdout.rstrip("\n")


def test_an_apostrophe_in_a_thread_name_or_a_description_survives_the_shell(data):
    name = "Ender's Game — Orson Scott Card"
    write_epub(data / BOOK / f"{BOOK}.epub", [("a.xhtml", "<p>x</p>")], title="Ender's Game",
               authors=["Orson Scott Card"])
    (data / BOOK / "status.json").write_text(json.dumps({"state": "ready"}), encoding="utf-8")
    thread = {"<this thread's id>": "999", "'<this thread's name>'": quoted(name), "<the parent channel's id>": "123"}
    assert run_in_shell(skill_line("bot.index_bot status"), data, **thread) == (0, "ready")
    description = "the bit where Tamsin's on the quillfeather bridge"
    find = {"set 'ch 6 · scene 3'": f"find {quoted(description)} --within {quoted('ch 1')}"}
    code, out = run_in_shell(skill_line("bot.discuss set"), data, **thread, **find)
    assert (code, out.splitlines()[0]) == (0, MATCHES_LINE)
    assert 'ch 1 · scene 1 — "Tamsin Rook crossed the quillfeather bridge at dusk."' in out
    other = {**thread, "'<this thread's name>'": quoted("Kell's Other Book")}
    assert run_in_shell(skill_line("bot.index_bot status"), data, **other) == (2, NOT_A_BOOK_THREAD_LINE)


def test_the_read_key_words_survive_the_shell_and_never_run(data, capsys):
    thread = {"<this thread's id>": THREAD, "'<this thread's name>'": quoted("Kell's Other Book"),
              "<the parent channel's id>": "123"}
    at = {"set 'ch 6 · scene 3'": "set 'ch 1 · scene 1'"}
    assert run_in_shell(skill_line("bot.discuss set"), data, **thread, **at)[0] == 0
    ran = [data / "ran-dollar", data / "ran-backtick", data / "ran-semicolon"]
    words = f"Tamsin and Kell's ship $(touch {ran[0]}) `touch {ran[1]}`; touch {ran[2]}"
    code, out = run_in_shell(skill_line("bot.discuss read"), data, **thread, **{"'<key words>'": quoted(words)})
    assert (code, out.splitlines()[0]) == (0, "Up to ch 1 · scene 1:")
    assert not any(path.exists() for path in ran)
    assert (code, out) == say(data, capsys, "read", words)[:2]


def test_read_takes_the_key_words_as_one_phrase_or_as_separate_words(data, capsys):
    say(data, capsys, "set", "ch 2 · scene 1")
    phrase = say(data, capsys, "read", "Tamsin's bridge")
    assert phrase[0] == 0 and "Tamsin" in phrase[1]
    assert phrase == say(data, capsys, "read", "Tamsin's", "bridge")


def test_an_unescaped_apostrophe_breaks_the_shell_without_the_marker(data):
    thread = {"<this thread's id>": "999", "'<this thread's name>'": "'Kell's ship'",
              "<the parent channel's id>": "123"}
    code, out = run_in_shell(skill_line("bot.index_bot status"), data, **thread)
    assert code == 2 and out != NOT_A_BOOK_THREAD_LINE


def run_script(module: str, *argv: str) -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", module, *argv], cwd=REPO, capture_output=True, text=True,
                          timeout=60)
    assert "Traceback" not in done.stderr
    return done.returncode, done.stdout.rstrip("\n")


def test_discuss_as_a_process_exits_2_only_with_the_marker(data):
    assert run_script("bot.discuss", "where", "--thread", "999", "--data-dir", str(data)) == (
        2, NOT_A_BOOK_THREAD_LINE)
    for argv in (["where", "--thread", THREAD], ["where", "--thread", THREAD, "--help", "--data-dir", str(data)],
                 ["where", "--thread", "--data-dir", str(data)], ["where", "--thread", THREAD, "--data-dir"],
                 ["where", "--thread", THREAD, "--data-dir", "~nosuchuser-scriptorium/x"]):
        assert run_script("bot.discuss", *argv) == (3, USAGE_LINE), argv
