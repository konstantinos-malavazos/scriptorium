import json

import pytest

from core.brief import Position, build_recap, render_recap
from core.cut import check_answer, position_line
from core.support import (RECAP_CLOSING, SUPPORT_INSTRUCTIONS, cited_lines, is_not_full, pair_sentences,
                          rejected_sentences, sentences, support_message, unsupported, without_sentences)
from tests.index_fixture import _approved_unit

LABEL_STYLES = [lambda o: f"ch {o}", lambda o: f"§{o}"]
CH0_LABELS = ["Cast", "Glossary"]


def person(name, line, new=False):
    return {"name": name, "line": line, "new": new}


def scene(k, summary, characters=(), terms=(), pov=None, events=()):
    return {"scene": k, "pov": pov, "summary": summary, "events": list(events), "characters": list(characters),
            "places": [], "terms": list(terms), "open_questions": []}


def record(label, *scenes):
    return {"section": label, "scenes": list(scenes)}


CH0 = record("chapter 0", scene(1, "A glossary.", terms=[{"term": "Domne", "meaning": "a ruler of a hive"}]))


def book(label):
    return [
        (1, label(1), record(
            label(1),
            scene(1, "Corin reaches the city, where the Domne rules.", [person("Corin Vale", "a courier", True)],
                  pov="Corin Vale", events=["Corin gives the letter to Mara."]),
            scene(2, "Mara hides the letter from the ecclesiarch.", [person("Mara Quill", "a clerk", True)],
                  terms=[{"term": "ecclesiarch", "meaning": "the head of the temple"}]))),
        (2, label(2), record(
            label(2),
            scene(1, "A blind preacher walks into the Sietch market.", [person("the blind preacher", "a wanderer", True)],
                  terms=[{"term": "Sietch", "meaning": "a desert cave home"}]))),
        (3, label(3), record(
            label(3),
            scene(1, "Mara burns the letter.", [person("Mara Quill", "burns the letter")],
                  events=["The ash is swept away."]),
            scene(2, "Corin flees the city by night.", [person("Corin Vale", "on the run")]))),
    ]


def material_at(label, upto=Position(3, 1)):
    recap = build_recap(CH0, book(label), upto, chapter0_labels=CH0_LABELS)
    return recap, render_recap(recap, position_line(label(upto.order), upto.scene)).rstrip("\n")


def draft(label, *body):
    return position_line(label(3), 1) + "\n" + "\n".join(body)


def pairs_for(label, *body):
    recap, material = material_at(label)
    return pair_sentences(draft(label, *body), material, recap["key"])


# --- sentences ---

def test_sentences_skip_the_position_line_and_the_closing_line():
    text = f"Up to ch 3 · scene 1:\nOne [ch 1 · 1]. Two [ch 1 · 2].\n\n{RECAP_CLOSING}\n"
    assert sentences(text) == ["One [ch 1 · 1].", "Two [ch 1 · 2]."]
    assert sentences("Up to ch 3 · scene 1:") == []


def test_a_citation_after_the_end_mark_joins_the_sentence_before_it():
    text = "Up to ch 3 · scene 1:\nThe worm rises. [§12 · 1] It dives! [§12 · 2] [§12 · 3] Why?[§1 · 1]"
    assert sentences(text) == ["The worm rises. [§12 · 1]", "It dives! [§12 · 2] [§12 · 3]", "Why?[§1 · 1]"]


def test_no_split_inside_a_citation():
    text = "Up to ch 3 · scene 1:\nHe waits [Vol. 1 · 2]. She leaves [ch 1 · 1]."
    assert sentences(text) == ["He waits [Vol. 1 · 2].", "She leaves [ch 1 · 1]."]


def test_a_line_break_and_a_blank_line_end_a_sentence():
    text = "Up to ch 3 · scene 1:\nFirst part [ch 1 · 1]\nsecond part [ch 1 · 2]\n\nThird [ch 3 · 1]."
    assert sentences(text) == ["First part [ch 1 · 1]", "second part [ch 1 · 2]", "Third [ch 3 · 1]."]


def test_an_abbreviation_does_not_leave_an_uncited_fragment():
    text = "Up to ch 3 · scene 1:\nDr. Vale meets St. Mary at the gate [ch 1 · 1]. Mr. Quill waits [ch 1 · 2]."
    assert sentences(text) == ["Dr. Vale meets St. Mary at the gate [ch 1 · 1].", "Mr. Quill waits [ch 1 · 2]."]


def test_an_uncited_sentence_ending_in_a_short_name_is_not_joined_to_the_next():
    text = "Up to ch 3 · scene 1:\nKell fled to Ix. Leto stayed home [ch 1 · 1]."
    assert sentences(text) == ["Kell fled to Ix.", "Leto stayed home [ch 1 · 1]."]


def test_a_title_abbreviation_still_joins_the_name_after_it():
    text = "Up to ch 3 · scene 1:\nShe met Mrs. Hale and Prof. Orr [ch 1 · 1]."
    assert sentences(text) == ["She met Mrs. Hale and Prof. Orr [ch 1 · 1]."]


def test_an_ellipsis_inside_a_sentence_does_not_end_it():
    text = "Up to ch 3 · scene 1:\nHe left... Then he returned [ch 1 · 1]. She waited... [ch 1 · 2]"
    assert sentences(text) == ["He left... Then he returned [ch 1 · 1].", "She waited... [ch 1 · 2]"]


def test_a_quoted_question_does_not_leave_an_uncited_fragment():
    text = 'Up to ch 3 · scene 1:\nShe asks "Who?" and he answers [ch 1 · 1]. He nods [ch 1 · 2].'
    assert sentences(text) == ['She asks "Who?" and he answers [ch 1 · 1].', "He nods [ch 1 · 2]."]
    text = 'Up to ch 3 · scene 1:\n"Who?" she asks [ch 1 · 1]. He nods [ch 1 · 2].'
    assert sentences(text) == ['"Who?" she asks [ch 1 · 1].', "He nods [ch 1 · 2]."]


def test_a_cited_sentence_is_never_joined_to_the_next():
    text = "Up to ch 3 · scene 1:\nShe waits [ch 1 · 1]. and so on [ch 1 · 2]."
    assert sentences(text) == ["She waits [ch 1 · 1].", "and so on [ch 1 · 2]."]


def test_a_line_of_only_a_citation_is_not_a_sentence():
    assert sentences("Up to ch 3 · scene 1:\nShe waits.\n[ch 1 · 1]") == ["She waits."]


# --- cited_lines ---

@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_scene_citation_gives_its_line_with_the_event_lines_under_it(label):
    _, material = material_at(label)
    lines = cited_lines(material, f"{label(1)} · 1")
    assert lines[0] == f"- [{label(1)} · 1] (pov: Corin Vale) Corin reaches the city, where the Domne rules."
    assert lines[1] == "  - Corin gives the letter to Mara."
    assert f"- **Corin Vale**: a courier [{label(1)} · 1]" in lines


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_chapter_0_tag_gives_the_terms_lines_that_carry_it(label):
    _, material = material_at(label)
    assert cited_lines(material, "Glossary") == ["- **Domne**: a ruler of a hive [Cast] [Glossary]"]
    assert cited_lines(material, "Cast") == cited_lines(material, "Glossary")


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_story_tag_also_gives_the_terms_line_it_set(label):
    _, material = material_at(label)
    assert f"- **Sietch**: a desert cave home [{label(2)} · 1]" in cited_lines(material, f"{label(2)} · 1")


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_citation_the_material_does_not_print_gives_nothing(label):
    _, material = material_at(label)
    assert cited_lines(material, f"{label(3)} · 2") == []
    assert cited_lines(material, f"{label(4)} · 1") == []
    assert cited_lines(material, "Appendix") == []


def test_a_citation_matches_the_whole_bracket_only():
    sections = [(1, "ch 1", record("ch 1", *[scene(k, f"Scene number {k}.") for k in range(1, 11)]))]
    material = render_recap(build_recap(None, sections, Position(1, 10)), "Up to ch 1 · scene 10:")
    assert cited_lines(material, "ch 1 · 1") == ["- [ch 1 · 1] Scene number 1."]
    assert cited_lines(material, "ch 1 · 10") == ["- [ch 1 · 10] Scene number 10."]


# --- pair_sentences ---

@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_cited_sentence_pairs_with_the_lines_its_citation_names(label):
    pairs, errors = pairs_for(label, f"Corin reaches the city [{label(1)} · 1]. Mara burns the letter [{label(3)} · 1].",
                              "", RECAP_CLOSING)
    assert errors == []
    assert [p["n"] for p in pairs] == [1, 2]
    assert pairs[0]["sentence"] == f"Corin reaches the city [{label(1)} · 1]."
    assert pairs[0]["citations"] == [f"{label(1)} · 1"]
    assert pairs[0]["cited"][:2] == [f"- [{label(1)} · 1] (pov: Corin Vale) Corin reaches the city, where the Domne rules.",
                                     "  - Corin gives the letter to Mara."]
    assert pairs[1]["cited"][0] == f"- [{label(3)} · 1] Mara burns the letter."
    assert "  - The ash is swept away." in pairs[1]["cited"]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_the_closing_line_needs_no_citation(label):
    pairs, errors = pairs_for(label, f"Mara burns the letter [{label(3)} · 1].", RECAP_CLOSING)
    assert errors == [] and [p["n"] for p in pairs] == [1]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_sentence_with_no_citation_is_an_error_and_has_no_pair(label):
    pairs, errors = pairs_for(label, f"Corin reaches the city [{label(1)} · 1]. Mara burns the old letter in the yard "
                                     "while the rain comes down.")
    assert [p["n"] for p in pairs] == [1]
    assert errors == ['sentence 2 ("Mara burns the old letter in…"): no citation: '
                      "end it with the citation of the line it comes from"]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_citation_past_the_position_is_an_error_that_names_no_later_content(label):
    pairs, errors = pairs_for(label, f"Corin flees the city [{label(3)} · 2].", f"Someone arrives [{label(4)} · 1].")
    assert pairs == []
    assert errors == [f"sentence 1: [{label(3)} · 2]: the material prints no line with this citation",
                      f"sentence 2: [{label(4)} · 1]: the material prints no line with this citation"]
    assert not any("flee" in e or "night" in e for e in errors)


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_citation_the_material_trimmed_away_is_the_same_error(label):
    recap, material = material_at(label)
    trimmed = "\n".join(line for line in material.splitlines() if f"[{label(1)} · 2]" not in line)
    pairs, errors = pair_sentences(draft(label, f"Mara hides it [{label(1)} · 2]."), trimmed, recap["key"])
    assert pairs == []
    assert errors == [f"sentence 1: [{label(1)} · 2]: the material prints no line with this citation"]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_sentence_with_two_citations_pairs_with_the_lines_of_both(label):
    pairs, errors = pairs_for(label, f"Corin reaches the city [{label(1)} · 1] [{label(1)} · 2].")
    assert errors == []
    assert pairs[0]["citations"] == [f"{label(1)} · 1", f"{label(1)} · 2"]
    assert f"- [{label(1)} · 2] Mara hides the letter from the ecclesiarch." in pairs[0]["cited"]
    assert len(set(pairs[0]["cited"])) == len(pairs[0]["cited"])


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_citation_after_the_full_stop_pairs_the_same(label):
    pairs, errors = pairs_for(label, f"Corin reaches the city. [{label(1)} · 1]")
    assert errors == [] and pairs[0]["sentence"] == f"Corin reaches the city. [{label(1)} · 1]"


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_sentence_may_cite_a_chapter_0_tag_and_gets_the_terms_line(label):
    pairs, errors = pairs_for(label, "A Domne is a ruler of a hive [Glossary].")
    assert errors == []
    assert pairs[0]["cited"] == ["- **Domne**: a ruler of a hive [Cast] [Glossary]"]
    assert pairs[0]["context"] == []


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_sentence_may_cite_the_story_tag_of_a_terms_line(label):
    pairs, errors = pairs_for(label, f"A Sietch is a desert cave home [{label(2)} · 1].")
    assert errors == []
    assert f"- **Sietch**: a desert cave home [{label(2)} · 1]" in pairs[0]["cited"]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_context_holds_who_is_in_play_lines_of_the_people_named(label):
    pairs, _ = pairs_for(label, f"Corin reaches the city [{label(1)} · 1]. Mara hides the letter [{label(1)} · 2].")
    assert not any(line.startswith("- **Corin Vale**") for line in pairs[0]["context"])  # already cited
    assert pairs[1]["context"] == [f"- **Mara Quill**: burns the letter [{label(3)} · 1]"]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_context_holds_the_terms_line_of_a_term_the_sentence_uses(label):
    pairs, _ = pairs_for(label, f"Mara hides the letter from the ecclesiarch, the head of the temple [{label(3)} · 1].")
    assert f"- **ecclesiarch**: the head of the temple [{label(1)} · 2]" in pairs[0]["context"]
    assert "- **Domne**: a ruler of a hive [Cast] [Glossary]" not in pairs[0]["context"]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_context_never_repeats_a_cited_line(label):
    pairs, _ = pairs_for(label, f"A sietch is a desert cave home [{label(2)} · 1].")
    assert pairs[0]["context"] == []


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_context_holds_the_terms_line_of_a_term_the_cited_scene_uses_and_the_sentence_puts_in_plain_words(label):
    pairs, _ = pairs_for(label, f"Corin reaches the city where a ruler of a hive holds power [{label(1)} · 1].")
    assert "- **Domne**: a ruler of a hive [Cast] [Glossary]" in pairs[0]["context"]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_context_holds_the_who_line_of_a_person_the_cited_scene_names_and_the_sentence_does_not(label):
    pairs, _ = pairs_for(label, f"The courier hands the letter to the clerk [{label(1)} · 1].")
    assert f"- **Mara Quill**: burns the letter [{label(3)} · 1]" in pairs[0]["context"]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_context_takes_nothing_from_a_cited_terms_line(label):
    _, material = material_at(label)
    material = material.replace("the head of the temple", "the head of the temple, set over the Domne")
    recap, _ = material_at(label)
    pairs, _ = pair_sentences(draft(label, f"The head of the temple rules [{label(1)} · 2]."), material, recap["key"])
    assert "- **Domne**: a ruler of a hive [Cast] [Glossary]" not in pairs[0]["context"]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_context_holds_the_terms_line_of_a_term_a_cited_who_line_uses_and_the_sentence_puts_in_plain_words(label):
    recap, material = material_at(label)
    material = material.replace("- **Mara Quill**: burns the letter", "- **Mara Quill**: Domne's clerk, burns the letter")
    pairs, _ = pair_sentences(draft(label, f"The clerk of a ruler of a hive burns the letter [{label(3)} · 1]."),
                              material, recap["key"])
    assert any(line.startswith("- **Mara Quill**: Domne's clerk") for line in pairs[0]["cited"])
    assert "- **Domne**: a ruler of a hive [Cast] [Glossary]" in pairs[0]["context"]


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_context_takes_no_who_line_for_a_person_only_a_cited_who_line_names(label):
    recap, material = material_at(label)
    material = material.replace("- **Mara Quill**: burns the letter", "- **Mara Quill**: Corin's clerk, burns the letter")
    pairs, _ = pair_sentences(draft(label, f"The clerk burns the letter [{label(3)} · 1]."), material, recap["key"])
    assert not any(line.startswith("- **Corin Vale**") for line in pairs[0]["context"])


@pytest.mark.parametrize("label", LABEL_STYLES)
def test_a_name_in_lowercase_does_not_pull_the_persons_line(label):
    pairs, _ = pairs_for(label, f"The corin of the market waits [{label(1)} · 2].")
    assert not any(line.startswith("- **Corin Vale**") for line in pairs[0]["context"])


# --- support_message ---

def test_the_message_is_the_instructions_then_the_numbered_pairs():
    pairs = [{"n": 2, "sentence": "Mara hides it [ch 1 · 2].", "citations": ["ch 1 · 2"],
              "cited": ["- [ch 1 · 2] Mara hides the letter.", "  - She runs."],
              "context": ["- **Mara Quill**: a clerk [ch 1 · 2]"]},
             {"n": 5, "sentence": "A Domne rules [Glossary].", "citations": ["Glossary"],
              "cited": ["- **Domne**: a ruler [Glossary]"], "context": []}]
    message = support_message(pairs, "RULES\n\n")
    assert message.startswith("RULES\n\n## Sentences to check\n\n### Sentence 2\n")
    assert "sentence: Mara hides it [ch 1 · 2].\n\ncited lines:\n- [ch 1 · 2] Mara hides the letter.\n  - She runs.\n" in message
    assert "- **Mara Quill**: a clerk [ch 1 · 2]" in message
    first, second = message.split("### Sentence 5")
    assert "context lines" in first and "context lines" not in second
    assert message.endswith("- **Domne**: a ruler [Glossary]\n")


def test_the_instructions_file_is_prompts_recap_support_md():
    assert SUPPORT_INSTRUCTIONS.name == "recap-support.md"
    assert SUPPORT_INSTRUCTIONS.parent.name == "prompts"


# --- unsupported ---

PAIRS = [{"n": 1, "sentence": "The Preacher remains in Arrakeen [§8 · 1].", "citations": ["§8 · 1"],
          "cited": ["- [§8 · 1] A blind Preacher reached Arrakeen."], "context": []},
         {"n": 3, "sentence": "A priest of the old faith is hanged now [§9 · 2] [§9 · 3].",
          "citations": ["§9 · 2", "§9 · 3"], "cited": ["- [§9 · 2] x", "- [§9 · 3] y"], "context": []}]


def reply(*items, not_full=()):
    return json.dumps({"unsupported": [{"n": n, "why": why} for n, why in items], "not_full": list(not_full)})


def test_an_unsupported_sentence_becomes_an_error_quoting_it_and_what_its_line_says():
    assert unsupported(reply((1, "it says he arrived, not that he stayed.")), PAIRS) == [
        'sentence 1 ("The Preacher remains in Arrakeen.…") says more than [§8 · 1] does: '
        "it says he arrived, not that he stayed. Say only what that line says, or leave it out"]


def test_several_citations_read_in_the_plural_and_errors_come_in_order_of_number():
    lines = unsupported(reply((3, "nothing about a hanging."), (1, "he arrived.")), PAIRS)
    assert lines is not None
    assert [line.split(" ")[1] for line in lines] == ["1", "3"]
    assert lines[1] == ('sentence 3 ("A priest of the old faith…") says more than [§9 · 2] [§9 · 3] do: '
                        "nothing about a hanging. Say only what those lines say, or leave it out")


def test_a_sentence_that_is_not_full_is_an_error_beside_any_other():
    errors = unsupported(reply((1, "he arrived."), not_full=[3, 1]), PAIRS)
    assert errors is not None and len(errors) == 3
    assert "says more than" in errors[0] and "sentence 1 " in errors[1] and "sentence 3 " in errors[2]
    assert all("is not a full sentence: give it its own subject and main verb" in e for e in errors[1:])


def test_an_empty_list_means_every_sentence_is_supported():
    assert unsupported(reply(), PAIRS) == []
    assert unsupported(reply(), []) == []


def test_a_reply_wrapped_in_a_code_fence_or_prose_is_read():
    body = reply((1, "he arrived."))
    assert len(unsupported(f"```json\n{body}\n```", PAIRS) or []) == 1
    assert len(unsupported(f"Here it is: {body} Done.", PAIRS) or []) == 1


def test_a_sentence_listed_twice_is_reported_once():
    assert len(unsupported(reply((1, "a."), (1, "b.")), PAIRS) or []) == 1


@pytest.mark.parametrize("bad", [
    '{"unsupported": []}', '{"not_full": []}', '{"unsupported": [], "not_full": 1}',
    '{"unsupported": [], "not_full": [2]}', '{"unsupported": [], "not_full": ["1"]}', '{"unsupported": [], "not_full": [true]}',
    "", "no json here", "{not json}", "[]", '"unsupported"', "{}", '{"unsupported": "all", "not_full": []}',
    '{"unsupported": [1], "not_full": []}', '{"unsupported": [{"n": 1}], "not_full": []}', '{"unsupported": [{"n": 1, "why": ""}], "not_full": []}',
    '{"unsupported": [{"n": 1, "why": 7}], "not_full": []}', '{"unsupported": [{"n": "1", "why": "x"}], "not_full": []}',
    '{"unsupported": [{"n": true, "why": "x"}], "not_full": []}', '{"unsupported": [{"n": 2, "why": "x"}], "not_full": []}',
    '{"unsupported": [{"n": 1, "why": "ok"}, {"n": 9, "why": "x"}], "not_full": []}',
])
def test_a_reply_that_is_not_the_agreed_shape_is_none(bad):
    assert unsupported(bad, PAIRS) is None


# --- the pairing follows the real material ---

@pytest.mark.parametrize("label", LABEL_STYLES)
def test_every_pair_cites_what_the_check_accepts(label):
    recap, material = material_at(label)
    upto = Position(3, 1)
    sections = [_approved_unit(o, label(o), [("title", label(o))], scenes=n) for o, n in ((1, 2), (2, 1), (3, 2))]
    chapter0 = [{"kind": "non-story", "id": f"x{i}", "label": name, "decision": "always", "paragraphs": ["A."]}
                for i, name in enumerate(CH0_LABELS, 1)]
    approved = {"book": "t", "sections": sections, "chapter0": chapter0}
    body = (f"Corin reaches the city [{label(1)} · 1]. Mara hides the letter [{label(1)} · 2]. "
            f"A Domne rules [Glossary]. Mara burns the letter [{label(3)} · 1].")
    answer = draft(label, body)
    assert check_answer(answer, approved, upto) == []
    pairs, errors = pair_sentences(answer, material, recap["key"])
    assert errors == [] and [p["n"] for p in pairs] == [1, 2, 3, 4]


def test_only_the_unsupported_sentences_are_named_to_be_cut():
    errors = unsupported(reply((1, 'it says "arrived".'), not_full=[3]), PAIRS) or []
    assert rejected_sentences(errors) == [1]
    assert rejected_sentences([]) is None and rejected_sentences([*errors, "the recap is 401 words"]) is None
    uncited = 'sentence 2 ("She waits there…"): no citation: end it with the citation of the line it comes from'
    assert rejected_sentences([uncited]) is None and not is_not_full(uncited)


def test_the_caller_can_tell_a_half_sentence_from_an_unsupported_one():
    errors = unsupported(reply((1, "he arrived."), not_full=[3, 1]), PAIRS) or []
    assert [is_not_full(e) for e in errors] == [False, True, True]
    assert rejected_sentences(unsupported(reply(not_full=[3]), PAIRS) or []) == []


def test_a_why_that_repeats_the_half_sentence_wording_stays_unsupported():
    why = ('") is not a full sentence: give it its own subject and main verb, from its cited lines, '
           "or join it to the sentence beside it")
    errors = unsupported(reply((1, why)), PAIRS) or []
    assert [is_not_full(e) for e in errors] == [False]
    assert rejected_sentences(errors) == [1]


def test_taking_sentences_out_keeps_every_other_one_word_for_word():
    draft = "Up to ch 1 · scene 1:\nDr. Vale ran [a · 1]. He \"won.\" [a · 2]\nThen rain [a · 3].\n\nDusk fell [a · 4].\n\n" + RECAP_CLOSING
    all_of_it = sentences(draft)
    assert len(all_of_it) == 4
    for gone in ({2}, {3}, {4}, {2, 4}, {1, 2}):
        assert sentences(without_sentences(draft, gone)) == [s for n, s in enumerate(all_of_it, 1) if n not in gone]
        assert without_sentences(draft, gone).endswith("\n\n" + RECAP_CLOSING)
