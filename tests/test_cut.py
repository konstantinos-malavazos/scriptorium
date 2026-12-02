import copy
import io
import json
import re

import pytest

from core.brief import Position
from core.cut import (FALLBACK, MORE_NOTE, READ_TERMS_ROOM, build_cut, check_answer, citations, cut_dir, main,
                      main_scheme_first, parse_position, position_line, read_cut, resolve_section, scheme_line,
                      strip_citations)
from core.extract import run
from core.reader import move_to
from core.split import load_approved
from tests.index_fixture import StubWorker, dune_approved, fixture_split, hive_approved, write_split

BOOK = "fx"
INSTRUCTIONS = "# Worker instructions\n\nReply with one JSON object."
FILES = ["characters.md", "glossary.md", "position.json", "timeline.md"]
LINE = "Up to ch 3 · scene 2:"


@pytest.fixture
def data(tmp_path):
    write_split(tmp_path, BOOK, fixture_split())
    run(tmp_path, BOOK, INSTRUCTIONS, StubWorker())
    return tmp_path


@pytest.fixture
def approved(data):
    return load_approved(data, BOOK)


def cut_text(data):
    return "".join((cut_dir(data, BOOK) / name).read_text(encoding="utf-8") for name in FILES)


def tags_in_cut(data):
    md = "".join((cut_dir(data, BOOK) / name).read_text(encoding="utf-8") for name in FILES if name.endswith(".md"))
    return sorted(set(re.findall(r"\[[^\[\]]*\]", md)))


def test_position_forms_are_accepted(approved):
    for text in ("ch 3 · scene 2", "ch 3 · 2", "ch 3 scene 2", "ch 3/2", "  ch 3 · 2 "):
        assert parse_position(approved, text) == Position(3, 2), text


def test_section_sign_labels_parse_like_any_other(approved):
    dune = copy.deepcopy(approved)
    for u in dune["sections"]:
        u["label"] = f"§{u['order']}"
    assert parse_position(dune, "§2 · 1") == Position(2, 1)
    assert parse_position(dune, "§3/3") == Position(3, 3)
    with pytest.raises(ValueError, match="which scene"):
        parse_position(dune, "§3")


@pytest.mark.parametrize("text", ["ch 3", "ch 3 · 4", "ch 3 · 0", "Cast · 1", "Cast", "chapter 0 · 1"])
def test_a_position_without_a_real_story_scene_asks_which_scene(approved, text):
    with pytest.raises(ValueError, match=r"which scene\?"):
        parse_position(approved, text)


def test_an_unknown_label_never_lists_the_sections(approved):
    with pytest.raises(ValueError) as raised:
        parse_position(approved, "ch 9 · 1")
    message = str(raised.value)
    assert message == "I can't find that section. Name it the way the book heads it, like ch 1 · scene 1."
    assert "ch 9" not in message and "'" not in message.replace("can't", "")
    assert "ch 2" not in message and "ch 3" not in message


HIVE_FORMS = ["chapter 4", "Chapter 4", "CHAPTER 4", "ch4", "ch 4", "Ch. 4", "4", "bonds", "BONDS", "Bonds",
              "Chapter 4 bonds", "CHAPTER 4: Bonds", "ch 4 bonds", "“Bonds”"]


@pytest.mark.parametrize("text", HIVE_FORMS)
def test_a_hive_section_resolves_by_number_or_printed_heading(text):
    assert resolve_section(hive_approved(), text).section == "ch 4"


@pytest.mark.parametrize("text, label", [
    ("The Hive Opens", "The Hive Opens"), ("the hive opens", "The Hive Opens"), ("THE HIVE OPENS", "The Hive Opens"),
    ("the swarm", "The Swarm")])
def test_an_interlude_resolves_by_its_title_in_any_case(text, label):
    assert resolve_section(hive_approved(), text).section == label


@pytest.mark.parametrize("text, position", [
    ("ch 4 · scene 1", Position(5, 1)), ("chapter 4 · 2", Position(5, 2)), ("Bonds · 2", Position(5, 2)),
    ("bonds scene 1", Position(5, 1)), ("4/2", Position(5, 2)), ("the swarm · 1", Position(6, 1))])
def test_a_position_takes_the_section_as_the_book_heads_it(text, position):
    assert parse_position(hive_approved(), text) == position


@pytest.mark.parametrize("text", ["chapter 4", "Bonds", "Chapter 4 bonds"])
def test_a_bare_heading_asks_which_scene_by_label(text):
    with pytest.raises(ValueError, match=r'^which scene\? give it as "ch 4 · scene <k>"$'):
        parse_position(hive_approved(), text)


@pytest.mark.parametrize("text", ["12", "§12", "§ 12", "section 12", "Section 12"])
def test_a_section_sign_section_resolves_by_number(text):
    assert resolve_section(dune_approved(), text).section == "§12"


@pytest.mark.parametrize("text", ["The Preacher", "chapter 12", "ch 12", "13", "Saying number 12"])
def test_an_epigraph_or_another_scheme_never_names_a_section_sign_section(text):
    with pytest.raises(ValueError, match="^I can't find that section"):
        resolve_section(dune_approved(), text)


def test_an_exact_label_always_wins():
    hive = hive_approved()
    hive["sections"][5]["label"] = "§4"
    assert resolve_section(hive, "§4").order == 6
    assert resolve_section(hive, "chapter 4").order == 5


def test_an_epigraph_is_never_a_heading_key():
    assert resolve_section(hive_approved(), "arrival").section == "ch 1"


@pytest.mark.parametrize("text, relabel", [("wax", False), ("Wax · 1", False), ("4", True), ("4 · 1", True)])
def test_a_name_that_fits_two_sections_is_refused_without_listing_them(text, relabel):
    hive = hive_approved()
    if relabel:
        hive["sections"][5]["label"] = "§4"
    with pytest.raises(ValueError) as raised:
        parse_position(hive, text)
    assert str(raised.value) == ("That could be more than one section. "
                                 "Name it the way the book heads it, like ch 1 · scene 1.")
    with pytest.raises(ValueError, match="^That could be more than one section"):
        resolve_section(hive, text.split(" · ")[0])


def test_a_miss_gives_the_main_scheme_first_label_though_an_interlude_comes_first():
    with pytest.raises(ValueError) as raised:
        parse_position(hive_approved(), "chapter 9 · 1")
    assert str(raised.value) == "I can't find that section. Name it the way the book heads it, like ch 1 · scene 1."
    assert "Hive Opens" not in str(raised.value)
    with pytest.raises(ValueError, match="like §1 · scene 1"):
        parse_position(dune_approved(), "§99 · 1")


def test_chapter_0_is_refused_with_the_main_scheme_example():
    with pytest.raises(ValueError, match=r'^which scene\? a position is a story section and a scene; '
                                         r'give it as "ch 1 · scene <k>"$'):
        parse_position(hive_approved(), "Cast · 1")


def test_the_main_scheme_is_the_one_most_sections_use():
    assert main_scheme_first(hive_approved()) == "ch 1"
    assert main_scheme_first(dune_approved()) == "§1"
    tie = hive_approved()
    tie["sections"] = tie["sections"][:3] + tie["sections"][5:6]
    assert [u["label"] for u in tie["sections"]] == ["The Hive Opens", "ch 1", "ch 2", "The Swarm"]
    assert main_scheme_first(tie) == "ch 1"
    titled = copy.deepcopy(tie)
    for u in titled["sections"]:
        u["label"] = u["heading"][0]["text"]
    assert main_scheme_first(titled) == "The Hive Opens"


@pytest.mark.parametrize("approved, line", [
    (hive_approved(), "Chapters go by number, like ch 1; the other sections go by the title the book prints. "
                      "Add the scene too, like ch 1 · scene 1."),
    (dune_approved(), "Sections go by number, like §1. Add the scene too, like §1 · scene 1.")])
def test_the_scheme_line_names_only_the_first_label_of_each_numbered_scheme(approved, line):
    assert scheme_line(approved) == line
    first = main_scheme_first(approved)
    for label in (u["label"] for u in approved["sections"] if u["label"] != first):
        assert not re.search(rf"{re.escape(label)}(?![\d])", line, re.IGNORECASE), label


def test_a_titles_only_book_names_its_first_title_as_the_example():
    hive = hive_approved()
    for u in hive["sections"]:
        u["label"] = u["heading"][0]["text"]
    hive["sections"] = [u for u in hive["sections"] if u["order"] in (1, 6)]
    assert scheme_line(hive) == ("Sections go by the title the book prints; "
                                 "add the scene too, like The Hive Opens · scene 1.")


def test_position_line():
    assert position_line("ch 6", 3) == "Up to ch 6 · scene 3:"


def test_build_writes_the_four_files_and_the_position(data):
    path = build_cut(data, BOOK, Position(3, 2))
    assert path == cut_dir(data, BOOK) == data / BOOK / "cut"
    assert sorted(p.name for p in path.iterdir()) == FILES
    assert json.loads((path / "position.json").read_text(encoding="utf-8")) == {
        "book": BOOK, "label": "ch 3", "scene": 2, "order": 3, "line": LINE, "chapter0_labels": ["Cast"]}
    timeline = (path / "timeline.md").read_text(encoding="utf-8")
    assert "[ch 3 · 2]" in timeline and "[ch 3 · 3]" not in timeline
    assert "## Tamsin Rook\n- [ch 1 · 1] does quillfeather work, scene 1\n" in (
        path / "characters.md").read_text(encoding="utf-8")
    assert "## lanternwick\n- [Cast] a thing from chapter 0\n" in (path / "glossary.md").read_text(encoding="utf-8")


def test_the_cut_never_names_chapter_0_only_its_printed_labels(data):
    build_cut(data, BOOK, Position(3, 3))
    assert "[chapter 0]" not in cut_text(data)
    assert "## chapter 0" not in cut_text(data)


def test_a_cut_never_opens_a_file_past_the_position(data):
    (data / BOOK / "sections" / "s03.json").write_text("{ corrupt", encoding="utf-8")
    build_cut(data, BOOK, Position(2, 1))
    out = cut_text(data)
    assert "brambleglass" in out and "thornwick" not in out


def test_a_rebuild_at_an_earlier_position_drops_later_content(data):
    build_cut(data, BOOK, Position(3, 3))
    assert "thornwick" in cut_text(data)
    (cut_dir(data, BOOK) / "stray.md").write_text("thornwick", encoding="utf-8")
    build_cut(data, BOOK, Position(1, 1))
    assert sorted(p.name for p in cut_dir(data, BOOK).iterdir()) == FILES
    out = cut_text(data)
    for marker in ("thornwick", "brambleglass", "scene 2"):
        assert marker not in out, marker


def test_a_position_past_the_indexed_sections_is_refused(data):
    (data / BOOK / "sections" / "s02.json").unlink()
    with pytest.raises(ValueError, match="still indexing, at ch 2"):
        build_cut(data, BOOK, Position(3, 1))
    build_cut(data, BOOK, Position(1, 2))


def test_a_missing_chapter_0_is_refused(data):
    (data / BOOK / "sections" / "s00.json").unlink()
    with pytest.raises(ValueError, match="still indexing, at Cast"):
        build_cut(data, BOOK, Position(1, 1))


def test_build_refuses_a_position_the_book_does_not_have(data):
    with pytest.raises(ValueError, match=r"which scene\?"):
        build_cut(data, BOOK, Position(3, 4))
    with pytest.raises(ValueError, match="unknown section"):
        build_cut(data, BOOK, Position(9, 1))


def test_a_bracket_in_a_label_is_refused(tmp_path):
    split = fixture_split()
    split["units"][0]["label"] = "Cast [annotated]"
    write_split(tmp_path, BOOK, split)
    run(tmp_path, BOOK, INSTRUCTIONS, StubWorker())
    with pytest.raises(ValueError, match="bracket"):
        build_cut(tmp_path, BOOK, Position(1, 1))


@pytest.mark.parametrize("answer", [
    f"{LINE}\nTamsin crossed the bridge [ch 1 · 1], and Ilse counted knots [ch 3 · 2].",
    f"{LINE}\nOrrin keeps a ledger [Cast].",
    f"{LINE}\n{FALLBACK}",
    f"{LINE}\n\n{FALLBACK}\n",
])
def test_check_accepts(approved, answer):
    assert check_answer(answer, approved, Position(3, 2)) == []


@pytest.mark.parametrize("answer, error", [
    ("Up to ch 3 · scene 3:\nIlse [ch 3 · 1].", "first line"),
    (f"{LINE}\nIlse [ch 9 · 1].", "unknown citation"),
    (f"{LINE}\nIlse [ch 3 · scene 1].", "unknown citation"),
    (f"{LINE}\nOrrin [chapter 0].", "unknown citation"),
    (f"{LINE}\nTamsin [ch 1 · 3].", "a scene the section doesn't have"),
    (f"{LINE}\nIlse [ch 3 · 3].", "a scene past the reader's"),
    (f"{LINE}\nIlse [ch 3 · 4].", "a scene past the reader's"),
    (f"{LINE}\nTamsin crossed a bridge.", "no citation"),
    (f"{LINE}\n", "no citation"),
    (f"{LINE}\n{FALLBACK} Tamsin crossed a bridge.", "the whole answer"),
    (f"{LINE}\n{FALLBACK} [ch 1 · 1]", "the whole answer"),
])
def test_check_rejects(approved, answer, error):
    errors = check_answer(answer, approved, Position(3, 2))
    assert any(error in e for e in errors), errors


def test_a_section_past_the_reader_never_reveals_its_scene_count(approved):
    errors = check_answer("Up to ch 2 · scene 1:\nIlse [ch 3 · 9].", approved, Position(2, 1))
    assert errors == ["[ch 3 · 9]: a section past the reader's"]


def test_every_tag_the_cut_writes_passes_the_check(data, approved):
    for upto in (Position(1, 1), Position(3, 2), Position(3, 3)):
        build_cut(data, BOOK, upto)
        tags = tags_in_cut(data)
        assert tags
        line = json.loads((cut_dir(data, BOOK) / "position.json").read_text(encoding="utf-8"))["line"]
        assert check_answer(line + "\n" + " ".join(tags), approved, upto) == [], upto


def cli(capsys, monkeypatch, *argv, stdin=""):
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_build_prints_the_cut_and_the_line(data, capsys, monkeypatch):
    code, out, err = cli(capsys, monkeypatch, "build", BOOK, "ch 3 · 2", "--data-dir", str(data))
    assert (code, err) == (0, "")
    assert json.loads(out) == {"cut": str(cut_dir(data, BOOK).resolve()), "line": LINE}


@pytest.mark.parametrize("position, message", [("ch 3", "which scene?"), ("ch 9 · 1", "I can't find that section")])
def test_cli_build_exits_2_on_a_bad_position(data, capsys, monkeypatch, position, message):
    code, out, err = cli(capsys, monkeypatch, "build", BOOK, position, "--data-dir", str(data))
    assert (code, out) == (2, "") and message in err


def test_cli_build_exits_2_without_an_approved_split(tmp_path, capsys, monkeypatch):
    code, _, err = cli(capsys, monkeypatch, "build", BOOK, "ch 1 · 1", "--data-dir", str(tmp_path))
    assert code == 2 and err


def test_cli_build_exits_2_while_indexing(data, capsys, monkeypatch):
    (data / BOOK / "sections" / "s03.json").unlink()
    code, _, err = cli(capsys, monkeypatch, "build", BOOK, "ch 3 · 1", "--data-dir", str(data))
    assert code == 2 and "still indexing, at ch 3" in err


def test_cli_check_exit_codes(data, capsys, monkeypatch):
    assert cli(capsys, monkeypatch, "build", BOOK, "ch 3 · 2", "--data-dir", str(data))[0] == 0
    good = f"{LINE}\nIlse counted knots [ch 3 · 2]."
    assert cli(capsys, monkeypatch, "check", BOOK, "--data-dir", str(data), stdin=good) == (0, "", "")
    code, out, err = cli(capsys, monkeypatch, "check", BOOK, "--data-dir", str(data), stdin=f"{LINE}\nIlse [ch 3 · 3].")
    assert (code, out) == (1, "") and "[ch 3 · 3]: a scene past the reader's" in err


def test_cli_check_exits_2_without_a_cut(data, capsys, monkeypatch):
    code, _, err = cli(capsys, monkeypatch, "check", BOOK, "--data-dir", str(data), stdin=f"{LINE}\n{FALLBACK}")
    assert code == 2 and "build" in err


def test_citations_are_parsed_as_section_and_scene():
    answer = f"{LINE}\nIlse [ch 3 · 1], Orrin [Cast], the glass [§12 · 3] and [ch 6 · x] [ch 6 ·2]."
    assert citations(answer) == [("ch 3", 1), ("Cast", None), ("§12", 3), ("ch 6 · x", None), ("ch 6 ·2", None)]
    assert citations(f"{LINE}\n{FALLBACK}") == []


def test_strip_citations_removes_every_tag_and_tidies_the_spacing():
    draft = (f"{LINE}\n"
             "Ilse sells rope [ch 3 · 1], and Orrin waits [ch 3 · 2] [Cast].\n"
             "\n"
             "[ch 1 · 1] Tamsin crosses  the bridge (she runs [ch 1 · 1]) ; then rests [§12 · 3] !   \n"
             "  indented [ch 2 · 1] line\n")
    assert strip_citations(draft) == (f"{LINE}\n"
                                      "Ilse sells rope, and Orrin waits.\n"
                                      "\n"
                                      "Tamsin crosses the bridge (she runs); then rests!\n"
                                      "  indented line\n")


def test_strip_citations_keeps_the_position_line_and_text_with_no_tags_as_it_is():
    text = f"{LINE}\nNothing to strip here.\nOr here."
    assert strip_citations(text) == text
    assert strip_citations(f"{LINE}\n{FALLBACK}") == f"{LINE}\n{FALLBACK}"


def test_strip_citations_leaves_a_stray_bracket_for_the_caller_to_find():
    assert strip_citations("a [ch 1 · 1] b [open") == "a b [open"
    assert "]" in strip_citations("closed] here")


def test_read_cut_opens_with_the_position_line_and_keeps_only_what_matches(data):
    move_to(data, BOOK, Position(3, 2))
    out = read_cut(data, BOOK, ["who", "is", "Tamsin?", "quillfeather"])
    assert out.splitlines()[0] == LINE
    assert "## Tamsin Rook" in out and "## quillfeather" in out
    for absent in ("## Corvin Ashby", "## Orrin Vale", "## brambleglass", "Corvin Ashby does the brambleglass work"):
        assert absent not in out, absent
    assert "- [ch 1 · 2] Tamsin Rook does the quillfeather work" in out


def test_read_cut_always_holds_the_readers_own_section_up_to_the_scene(data):
    move_to(data, BOOK, Position(3, 2))
    out = read_cut(data, BOOK, [])
    assert "## ch 3\n- [ch 3 · 1]" in out and "[ch 3 · 2]" in out and "[ch 3 · 3]" not in out
    assert "  - Ilse Marrow meets the thornwick" in out
    assert "## ch 1" not in out


@pytest.mark.parametrize("section, held", [("ch 1", "## ch 1\n- [ch 1 · 1]"), ("chapter 1", "## ch 1\n- [ch 1 · 1]"),
                                          ("1", "## ch 1\n- [ch 1 · 1]"), ("Cast", "## Cast\n- [Cast]")])
def test_read_cut_gives_a_named_section_whole(data, section, held):
    move_to(data, BOOK, Position(3, 2))
    out = read_cut(data, BOOK, [], section=section)
    assert held in out
    if held.startswith("## ch 1"):
        assert "[ch 1 · 2]" in out


@pytest.mark.parametrize("section", ["ch 3", "chapter 3", "ch 9"])
def test_read_cut_refuses_a_section_not_in_the_cut_without_saying_why(data, section):
    move_to(data, BOOK, Position(2, 1))
    with pytest.raises(ValueError, match="is not in what you've read so far") as raised:
        read_cut(data, BOOK, [], section=section)
    assert "past" not in str(raised.value) and "unknown" not in str(raised.value)


def test_read_cut_is_capped_at_its_budget(data):
    move_to(data, BOOK, Position(3, 3))
    full = read_cut(data, BOOK, ["nightfall", "Tamsin", "Ilse"])
    assert MORE_NOTE not in full
    out = read_cut(data, BOOK, ["nightfall", "Tamsin", "Ilse"], budget=len(full) // 2)
    assert len(out) <= len(full) // 2 and out.endswith(MORE_NOTE)
    assert out.splitlines()[0] == "Up to ch 3 · scene 3:"


def test_read_cut_reads_only_the_cut(data):
    move_to(data, BOOK, Position(3, 2))
    for path in (data / BOOK / "sections").glob("*.json"):
        path.write_text("{ corrupt", encoding="utf-8")
    assert read_cut(data, BOOK, ["Tamsin"]).startswith(LINE)


def test_read_cut_heals_a_cut_ahead_of_the_saved_position(data):
    move_to(data, BOOK, Position(3, 2))
    build_cut(data, BOOK, Position(3, 3))
    out = read_cut(data, BOOK, ["thornwick"])
    assert out.startswith(LINE) and "[ch 3 · 3]" not in out


def test_read_cut_needs_a_saved_position(data):
    with pytest.raises(ValueError, match="no position yet"):
        read_cut(data, BOOK, ["Tamsin"])


def test_every_citation_read_cut_returns_passes_the_check(data, approved):
    move_to(data, BOOK, Position(3, 2))
    out = read_cut(data, BOOK, ["Tamsin", "Orrin", "lanternwick", "Corvin", "Ilse"], section="ch 1")
    assert "\n\n# Terms\n\n- **" in out
    tags = sorted(set(re.findall(r"\[[^\[\]]*\]", out)))
    assert "[Cast]" in tags and "[ch 2 · 1]" in tags
    assert check_answer(LINE + "\n" + " ".join(tags), approved, Position(3, 2)) == []


class ChangingWorker(StubWorker):
    """The stub, but ch 3 · scene 2 gives quillfeather a second meaning."""

    def __call__(self, step):
        reply = json.loads(super().__call__(step))
        if reply["section"] == "ch 3":
            reply["scenes"][1]["terms"].append({"term": "Quillfeather", "meaning": "a thing from ch 1, a rope bridge"})
        return json.dumps(reply, ensure_ascii=False)


@pytest.fixture
def changing(tmp_path):
    write_split(tmp_path, BOOK, fixture_split())
    run(tmp_path, BOOK, INSTRUCTIONS, ChangingWorker())
    return tmp_path


def terms_of(out):
    return out.split("\n\n# Terms\n\n")[1] if "\n\n# Terms\n\n" in out else ""


def test_read_cut_terms_hold_the_newest_meaning_at_or_before_the_position(changing):
    move_to(changing, BOOK, Position(3, 2))
    terms = terms_of(read_cut(changing, BOOK, ["Tamsin"]))
    assert "- **Quillfeather**: a thing from ch 1, a rope bridge [ch 3 · 2]" in terms
    assert "- **thornwick**: a thing from ch 3 [ch 3 · 1]" in terms
    move_to(changing, BOOK, Position(3, 1))
    terms = terms_of(read_cut(changing, BOOK, ["Tamsin"]))
    assert "- **quillfeather**: a thing from ch 1 [ch 1 · 1]" in terms and "rope bridge" not in terms


def test_read_cut_terms_leave_out_a_term_defined_past_the_position(changing):
    move_to(changing, BOOK, Position(2, 1))
    out = read_cut(changing, BOOK, ["Tamsin", "thornwick"])
    assert "- **brambleglass**: a thing from ch 2 [ch 2 · 1]" in terms_of(out)
    assert "thornwick" not in out


def test_read_cut_terms_never_repeat_a_term_the_glossary_part_prints(data):
    move_to(data, BOOK, Position(3, 2))
    out = read_cut(data, BOOK, ["quillfeather"])
    assert "# Glossary\n\n## quillfeather\n- [ch 1 · 1] a thing from ch 1" in out
    assert "**quillfeather**" not in terms_of(out) and "- **thornwick**" in terms_of(out)


def test_read_cut_keeps_room_for_terms_when_the_rest_overflows(data, monkeypatch):
    assert READ_TERMS_ROOM == 1500
    move_to(data, BOOK, Position(3, 3))
    words = ["nightfall", "Tamsin", "Ilse"]
    body = read_cut(data, BOOK, words).split("\n\n# Terms\n\n")[0]
    monkeypatch.setattr("core.cut.READ_TERMS_ROOM", 300)
    out = read_cut(data, BOOK, words, budget=len(body))
    assert len(out) <= len(body) and out.endswith(MORE_NOTE)
    assert terms_of(out).startswith("- **thornwick**: a thing from ch 3 [ch 3 · 1]")
