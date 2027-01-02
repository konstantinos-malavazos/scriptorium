import json
import os
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import pytest

from bot import openclaw, recap
from core.brief import RECAP_WORDS_MAX, Position, recap_words
from core.cut import FALLBACK, check_answer, strip_citations
from core.extract import run as index
from core.reader import move_to
from core.split import load_approved
from core.support import RECAP_CLOSING, SUPPORT_INSTRUCTIONS
from tests.index_fixture import StubWorker, fixture_split, write_split

BOOK = "fx"
THREAD = "500"
AT = Position(2, 1)
DRAFT = ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]. She waits on the far "
         "bank [ch 2 · 1].\n\nAsk me about anyone else.")
POSTED = ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge. She waits on the far bank."
          "\n\nAsk me about anyone else.")
UNCITED = "Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]. She waits there."
SUPPORTED = '{"unsupported": [], "not_full": []}'
NOT_FULL = '{"unsupported": [], "not_full": [1]}'
UNSUPPORTED = '{"unsupported": [{"n": 2, "why": "the line has her sleep there, not wait"}], "not_full": []}'
DEADLINE = openclaw.OpenClawError("exit 1: Command reached its deadline")
BROKEN = openclaw.OpenClawError("exit 1: stub")
LATER = ("Ilse", "Marrow", "thornwick", "rope", "docks", "ch 3")


@pytest.fixture
def data(tmp_path, monkeypatch):
    """An indexed book with the reader at AT, in what counts as the live data folder."""
    write_split(tmp_path, BOOK, fixture_split())
    index(tmp_path, BOOK, "# Worker instructions\n\nReply with one JSON object.", StubWorker())
    (tmp_path / "threads.json").write_text(json.dumps({THREAD: BOOK}), encoding="utf-8")
    move_to(tmp_path, BOOK, AT)
    monkeypatch.setattr(recap, "LIVE_DATA", tmp_path)
    return tmp_path


class Models:
    """Stands in for openclaw: `drafts` answer the writer's runs and `verdicts` the support runs, in turn
    (an exception is raised; a dict is the whole `--json` envelope). Posts go to `.posts`."""

    def __init__(self, drafts=(), verdicts=()):
        self.drafts, self.verdicts = list(drafts), list(verdicts)
        self.written, self.judged, self.posts, self.runs = [], [], [], []

    def __call__(self, args):
        if args[:2] == ["message", "send"]:
            self.posts.append((args[args.index("--target") + 1], args[args.index("--message") + 1]))
            return "{}"
        assert args[:2] == ["agent", "exec"]
        cwd = Path(args[args.index("--cwd") + 1])
        message = Path(args[args.index("--message-file") + 1]).read_text(encoding="utf-8")
        self.runs.append((args, list(cwd.iterdir()), cwd))
        writer = message.startswith(recap.WRITER_INSTRUCTIONS.read_text(encoding="utf-8").rstrip())
        (self.written if writer else self.judged).append(message)
        result = (self.drafts if writer else self.verdicts).pop(0)
        if isinstance(result, Exception):
            raise result
        return json.dumps(result if isinstance(result, dict) else {"payloads": [{"text": result}]})


@pytest.fixture
def models(monkeypatch):
    def make(drafts=(), verdicts=()):
        fake = Models(drafts, verdicts)
        monkeypatch.setattr(openclaw, "call", fake)
        return fake
    return make


def job(data, at: Position = AT) -> tuple[int, dict]:
    """Run the job in this process, from the record `start` leaves."""
    recap._save(data, BOOK, {"state": "writing", "position": {"order": at.order, "scene": at.scene},
                             "draft": "", "cut": [], "clarity": [], "posted": "", "checks": []})
    code = recap.run(data, BOOK)
    return code, saved_record(data)


def saved_record(data) -> dict:
    record = recap.read_record(data, BOOK)
    assert record is not None
    return record


# --- what gets posted ---

def test_a_draft_that_passes_is_posted_once_without_its_citations(data, models):
    fake = models([DRAFT], [SUPPORTED])
    code, record = job(data)
    assert code == 0
    assert fake.posts == [(f"channel:{THREAD}", POSTED)]
    assert (record["state"], record["draft"], record["posted"]) == ("posted", DRAFT, POSTED)
    assert record["checks"] == [{"n": 1, "draft": DRAFT, "errors": [], "notes": []}]


def test_a_rejected_draft_goes_back_with_its_errors_and_only_the_passing_one_is_posted(data, models):
    fake = models([UNCITED, DRAFT, DRAFT], [UNSUPPORTED, SUPPORTED])
    code, record = job(data)
    assert code == 0 and fake.posts == [(f"channel:{THREAD}", POSTED)]
    first, second, third = fake.written
    assert "# Your last draft" not in first
    assert UNCITED in second and 'sentence 2 ("She waits there' in second and "no citation" in second
    assert DRAFT in third and "the line has her sleep there, not wait" in third and UNCITED not in third
    assert [len(c["errors"]) for c in record["checks"]] == [1, 1, 0]


def test_a_draft_with_a_sentence_that_is_not_full_is_rejected_and_never_posted(data, models):
    fragment = DRAFT.replace("a ferry hand, crossed", "a ferry hand who crossed")
    fake = models([fragment, DRAFT], [NOT_FULL, SUPPORTED])
    assert job(data)[0] == 0
    assert fake.posts == [(f"channel:{THREAD}", POSTED)]
    assert 'sentence 1 ("Tamsin Rook, a ferry hand who…") is not a full sentence' in fake.written[1]


THREE = ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]. She won [ch 1 · 1].\n\n"
         "She waits on the far bank [ch 2 · 1].\n\nAsk me about anyone else.")


def verdict(*numbers: int, not_full=()) -> str:
    return json.dumps({"unsupported": [{"n": n, "why": "the line does not say it"} for n in numbers],
                       "not_full": list(not_full)})


def test_a_sentence_the_last_check_rejects_is_cut_and_the_rest_is_posted(data, models):
    fake = models([THREE] * 3, [verdict(2)] * 3)
    code, record = job(data)
    assert code == 0 and len(fake.judged) == 3
    [(_, text)] = fake.posts
    assert text == ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge.\n\n"
                    "She waits on the far bank.\n\nAsk me about anyone else.")
    assert record["cut"] == ["She won [ch 1 · 1]."] and "She won" not in record["draft"]
    assert record["state"] == "posted" and record["checks"][-1]["errors"]


def test_a_paragraph_left_empty_by_the_cut_goes_too(data, models):
    fake = models([THREE] * 3, [verdict(2, 3)] * 3)
    assert job(data)[0] == 0
    assert fake.posts[0][1] == ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge.\n\n"
                                "Ask me about anyone else.")


def test_a_half_sentence_is_not_cut_and_is_recorded_under_its_number_in_the_posted_draft(data, models):
    fake = models([THREE] * 3, [verdict(2, not_full=[2, 3])] * 3)
    code, record = job(data)
    assert code == 0 and "She won" not in fake.posts[0][1] and "She waits on the far bank." in fake.posts[0][1]
    assert record["cut"] == ["She won [ch 1 · 1]."]
    [left] = record["clarity"]
    assert left.startswith('sentence 2 ("She waits on the far bank') and "is not a full sentence" in left


def test_a_cut_that_leaves_a_book_term_unexplained_still_posts(data, models):
    draft = THREE.replace("She won", "She carries quillfeather — a thing from ch 1 —").replace(
        "far bank", "far bank with quillfeather")
    fake = models([draft] * 3, [verdict(2)] * 3)
    code, record = job(data)
    assert code == 0 and "far bank with quillfeather" in fake.posts[0][1] and "carries" not in fake.posts[0][1]
    [left] = record["clarity"]
    assert left.startswith('"quillfeather" is a book term')


@pytest.mark.parametrize("draft, rejects", [
    (THREE, verdict(1)),
    (THREE, verdict(1, not_full=[2])),
    (THREE.replace("She won [ch 1 · 1].", "She won [ch 1 · 1]. She slept [ch 1 · 1]. She ate [ch 1 · 1]."), verdict(2, 3, 4))])
def test_a_draft_that_a_cut_cannot_save_still_gives_up(data, models, draft, rejects):
    fake = models([draft] * 3, [rejects] * 3)
    code, record = job(data)
    assert code == 1 and fake.posts == [(f"channel:{THREAD}", recap.GAVE_UP_LINE)]
    assert (record["state"], record["draft"], record["cut"], record["clarity"]) == ("gave_up", draft, [], [])


def test_the_safety_rules_run_again_on_what_a_cut_leaves(data, models, monkeypatch):
    monkeypatch.setattr(recap, "hedges", lambda text, advice: [] if "She won" in text else ["a hint"])
    fake = models([THREE] * 3, [verdict(2)] * 3)
    code, record = job(data)
    assert code == 1 and fake.posts == [(f"channel:{THREAD}", recap.GAVE_UP_LINE)]
    assert (record["state"], record["draft"], record["cut"]) == ("gave_up", THREE, [])


def test_a_hint_the_cut_joins_across_two_lines_gives_up(data, models):
    draft = ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1].\n\n"
             "She would not [ch 1 · 1]\nShe won [ch 1 · 1].\nyet she waits on the far bank [ch 2 · 1].")
    fake = models([draft] * 3, [verdict(3)] * 3)
    code, record = job(data)
    assert len(fake.judged) == 3
    assert code == 1 and fake.posts == [(f"channel:{THREAD}", recap.GAVE_UP_LINE)]
    assert (record["state"], record["draft"], record["cut"]) == ("gave_up", draft, [])


# --- safety withholds a recap, clarity never does ---

# At this place Orrin Vale is known but not in play, so each word of his name is a clarity error.
STRAY_AT = Position(1, 2)
CLEAR = ("Up to ch 1 · scene 2:\nTamsin Rook crossed the bridge [ch 1 · 1]. A man watched her [ch 1 · 1].\n\n"
         "She slept [ch 1 · 2].\n\nAsk me about anyone else.")
ONE = CLEAR.replace("A man", "Orrin")
ONE_LATER = ONE.replace("slept", "rested")
TWO = CLEAR.replace("A man", "Orrin Vale")
UNSAFE = CLEAR.replace("She slept [ch 1 · 2].", "She slept.")
USED_TOOL = {"payloads": [{"text": CLEAR}], "toolSummary": {"calls": 1, "tools": ["exec"]}}


def stray_job(data) -> tuple[int, dict]:
    move_to(data, BOOK, STRAY_AT)
    return job(data, STRAY_AT)


def posted_text(draft: str) -> str:
    return draft.replace(" [ch 1 · 1]", "").replace(" [ch 1 · 2]", "")


def test_a_clean_draft_after_an_unclear_one_posts_at_once(data, models):
    fake = models([ONE, CLEAR], [SUPPORTED] * 2)
    code, record = stray_job(data)
    assert code == 0 and fake.posts == [(f"channel:{THREAD}", posted_text(CLEAR))]
    assert ONE in fake.written[1] and '"Orrin" (Orrin Vale) is not in "Who is in play"' in fake.written[1]
    assert (record["draft"], record["clarity"], record["cut"]) == (CLEAR, [], [])


@pytest.mark.parametrize("drafts, verdicts, best", [
    # A safe draft, then two worse ones.
    ([ONE, UNSAFE, TWO], [SUPPORTED] * 2, ONE),
    ([ONE, CLEAR, CLEAR], [SUPPORTED, verdict(2), verdict(1)], ONE),
    # A third draft that a cut could save does not replace a safe one.
    ([TWO, UNSAFE, CLEAR], [SUPPORTED, verdict(2)], TWO),
    # Three unclear drafts: the clearest, and the newest on a tie.
    ([TWO, ONE, TWO], [SUPPORTED] * 3, ONE),
    ([ONE, TWO, ONE_LATER], [SUPPORTED] * 3, ONE_LATER),
    ([ONE, ONE_LATER, ONE], [SUPPORTED, SUPPORTED, verdict(3)], ONE_LATER),
    # A half sentence counts as one error.
    ([TWO, CLEAR, TWO], [SUPPORTED, verdict(not_full=[1]), SUPPORTED], CLEAR),
    # A third run that gives no draft that may be used.
    ([ONE, UNSAFE, USED_TOOL], [SUPPORTED], ONE),
    ([ONE, UNSAFE, ""], [SUPPORTED], ONE),
    ([ONE, UNSAFE, BROKEN], [SUPPORTED], ONE),
    ([ONE, USED_TOOL, USED_TOOL], [SUPPORTED], ONE),
    # The support check answers for the first draft only.
    ([ONE, CLEAR], [SUPPORTED, DEADLINE, DEADLINE], ONE)])
def test_without_a_clean_draft_the_clearest_safe_one_posts(data, models, drafts, verdicts, best):
    fake = models(drafts, verdicts)
    code, record = stray_job(data)
    assert code == 0 and fake.posts == [(f"channel:{THREAD}", posted_text(best))]
    assert fake.drafts == [] and fake.verdicts == [] and len(record["checks"]) == 3
    assert (record["state"], record["draft"], record["cut"]) == ("posted", best, [])
    chosen = [c for c in record["checks"] if c["draft"] == best and c["errors"] == record["clarity"]]
    assert chosen and record["clarity"]


@pytest.mark.parametrize("unclear", [
    TWO, CLEAR.replace("slept", "slept with quillfeather"), CLEAR.replace("slept", "slept" + " well" * 400)])
def test_every_clarity_problem_found_by_code_still_gets_the_support_check_and_posts(data, models, unclear):
    fake = models([unclear] * 3, [SUPPORTED] * 3)
    code, record = stray_job(data)
    assert code == 0 and len(fake.judged) == 3 and record["clarity"]
    assert "".join(text for _, text in fake.posts).replace("\n", "") == posted_text(unclear).replace("\n", "")


def test_an_unclear_draft_has_its_unsupported_sentence_cut_too(data, models):
    fake = models([ONE] * 3, [verdict(3)] * 3)
    code, record = stray_job(data)
    assert code == 0 and "She slept" not in fake.posts[0][1] and "Orrin watched her." in fake.posts[0][1]
    assert record["cut"] == ["She slept [ch 1 · 2]."] and len(record["clarity"]) == 1


@pytest.mark.parametrize("drafts, verdicts", [
    # Never answered, on a clean draft and on an unclear one.
    ([CLEAR], [DEADLINE] * 3), ([ONE], [BROKEN, "no json here"] * 3),
    # A wrong first line, whatever else is right.
    (["Here it is.\n" + CLEAR] * 3, []), ([CLEAR.replace("scene 2:", "scene 1:")] * 3, []),
    ([ONE.replace("Up to ch 1", "Tamsin died. Up to ch 1")] * 3, []),
    # Another safety error beside a clarity one.
    ([UNSAFE.replace("A man", "Orrin")] * 3, []),
    # The last run gave no draft, and no earlier one was safe.
    ([UNSAFE, UNSAFE, USED_TOOL], [])])
def test_a_job_without_a_safe_draft_gives_up(data, models, drafts, verdicts):
    fake = models(drafts, verdicts)
    code, record = stray_job(data)
    assert code == 1 and fake.posts == [(f"channel:{THREAD}", recap.GAVE_UP_LINE)]
    assert fake.verdicts == [] and len(record["checks"]) == 3
    assert (record["state"], record["cut"], record["clarity"]) == ("gave_up", [], [])


# --- the decision on a last draft, and the kinds of problem ---

def decided(data, models, draft: str, *verdicts, at: Position = STRAY_AT) -> recap.Decision:
    models(verdicts=verdicts)
    material = recap.gather(data, BOOK, at)
    return recap.decide(recap.check(draft, material), material)


def test_the_decision_on_a_last_draft_says_what_was_cut_and_what_kinds_of_problem_it_had(data, models):
    def told(d: recap.Decision):
        return d.posts, [c.n for c in d.cut], recap.kinds(d.safety), recap.kinds(d.clarity)
    assert told(decided(data, models, CLEAR, SUPPORTED)) == (True, [], [], [])
    assert told(decided(data, models, TWO, verdict(not_full=[1]))) == (True, [], [], ["stray name", "half sentence"])
    saved = decided(data, models, ONE, verdict(3))
    assert told(saved) == (True, [3], ["unsupported"], ["stray name"])
    assert saved.draft == ONE.replace("She slept [ch 1 · 2].\n\n", "") and saved.posted == posted_text(saved.draft)
    lost = decided(data, models, ONE, verdict(1))
    assert told(lost) == (False, [], ["unsupported"], ["stray name"])
    assert (lost.draft, lost.posted) == (ONE, None) and lost.why and "crossed" not in lost.why
    assert told(decided(data, models, ONE, DEADLINE)) == (False, [], ["no support answer"], ["stray name"])
    assert told(decided(data, models, UNSAFE)) == (False, [], ["no citation"], [])


@pytest.mark.parametrize("old, new, kinds", [
    ("Up to", "Now up to", ["wrong first line"]),
    ("[ch 1 · 2]", "[nowhere]", ["unknown citation", "citation not printed"]),
    ("[ch 1 · 2]", "[ch 2 · 1]", ["citation past the reader", "citation not printed"]),
    (" [ch 1 · 2]", "", ["no citation"]),
    ("She slept", "She isn't named", ["hint"]),
    # Whole only in the text the thread would get.
    ("She slept", "She has not  yet slept", ["hint"]),
    ("She slept", "She has not [ch 1 · 2] yet slept", ["hint"]),
    ("She slept", "She [slept", ["bracket"]),
    (CLEAR, "Up to ch 1 · scene 2:\n[ch 1 · 1]", ["no sentence"])])
def test_each_safety_rule_has_its_kind_and_stops_the_draft_before_the_support_check(data, models, old, new, kinds):
    fake = models()
    checked = recap.check(CLEAR.replace(old, new), recap.gather(data, BOOK, STRAY_AT))
    assert (recap.kinds(checked.safety), checked.clarity, checked.judged) == (kinds, [], False)
    assert fake.judged == []


def code_checked(data, models, body: str) -> recap.Checked:
    """What `check` says at AT of a recap with this body, which the support model would pass."""
    models(verdicts=[SUPPORTED])
    return recap.check(f"Up to ch 2 · scene 1:\n{body}", recap.gather(data, BOOK, AT))


@pytest.mark.parametrize("body", [
    "That's not in what you've read so far [ch 1 · 1].",
    "That's not in [ch 1 · 1] what you've read so far [ch 1 · 1].",
    "That's not in what you've  read [ch 1 · 1] so far [ch 1 · 1].",
    "That’s not in\t[ch 1 · 1] what you've read [ch 1 · 1]\nso far [ch 1 · 1].",
    "That's not in [ch 1 · 1] what you've read so far [ch 1 · 1].\n\nAsk me about anyone else.",
    "Tamsin Rook crossed the bridge [ch 1 · 1]. That's not in [ch 1 · 1] what you've read so far [ch 1 · 1]."])
def test_the_fallback_line_is_never_a_recap_alone_or_among_other_sentences(data, models, body):
    checked = code_checked(data, models, body)
    assert (recap.kinds(checked.safety), checked.judged) == (["hint"], False)


@pytest.mark.parametrize("gap", ["   ", "\t", "\n", "\n\n", " [ch 1 · 1]\n", "\n[ch 1 · 1] ", " \t\n  "])
@pytest.mark.parametrize("hedge", recap.HEDGES)
def test_a_hint_is_caught_however_its_words_are_spaced(data, models, hedge, gap):
    checked = code_checked(data, models, f"She said {hedge.replace(' ', gap)} [ch 1 · 1].")
    assert any(e.startswith(f"{hedge!r}:") for e in checked.errors) and not checked.judged


@pytest.mark.parametrize("body", [
    "She would not [ch 1 · 1]. Yet she crossed the bridge [ch 1 · 1].",
    "She would not [ch 1 · 1].\n\nYet she crossed the bridge [ch 1 · 1].",
    "Tamsin Rook thought so [ch 1 · 1]. Far off, she waits [ch 2 · 1].",
    "She is not, yet [ch 1 · 1], on the far bank [ch 2 · 1].",
    "She has done nothing yet [ch 1 · 1].",
    "She left the sofa remembering the bridge [ch 1 · 1].",
    "What she read [ch 1 · 1] isn't a name [ch 1 · 1]."])
def test_parts_of_a_hint_in_ordinary_text_still_pass(data, models, body):
    checked = code_checked(data, models, body)
    assert (checked.errors, checked.judged) == ([], True)


FIX_A_HINT = "remove it and state only what the cited lines say"


@pytest.mark.parametrize("body, quoted", [
    *[(f"She said {hedge} [ch 1 · 1].", hedge) for hedge in recap.HEDGES],
    (f"{FALLBACK} [ch 1 · 1]", FALLBACK),
    ("That's not in what you've read so far [ch 1 · 1].", FALLBACK),
    (f"Tamsin Rook crossed the bridge [ch 1 · 1]. {FALLBACK}", FALLBACK)])
def test_a_recap_hint_error_says_to_remove_it_and_never_offers_the_fallback_line(data, models, body, quoted):
    checked = code_checked(data, models, body)
    hints = [p.error for p in checked.safety if p.kind == "hint"]
    assert f"{quoted!r}: {FIX_A_HINT}" in hints
    assert all(e.endswith(f": {FIX_A_HINT}") for e in hints), hints


def test_the_writer_is_told_to_remove_a_hint_on_its_next_draft(data, models):
    hinting = f"Up to ch 2 · scene 1:\nShe has not yet crossed [ch 1 · 1]. {FALLBACK}"
    fake = models([hinting, DRAFT], [SUPPORTED])
    job(data)
    second = fake.written[1]
    assert f"- {'not yet'!r}: {FIX_A_HINT}" in second and f"- {FALLBACK!r}: {FIX_A_HINT}" in second
    assert "whole answer" not in second.split("# What the check rejected in it")[1]


def test_an_answers_hint_error_still_offers_the_fallback_line():
    assert recap.hedges("Up to ch 2 · scene 1:\nShe has not yet crossed [ch 1 · 1].") == [
        "'not yet': stop after what you can cite and say nothing about what is missing; or make the whole answer "
        'after the first line exactly "That\'s not in what you\'ve read so far."']


@pytest.mark.parametrize("old, new, kind", [
    ("A man", "Orrin", "stray name"), ("slept", "slept with quillfeather", "book term"),
    ("slept", "slept" + " well" * 400, "too long")])
def test_each_clarity_rule_has_its_kind(data, models, old, new, kind):
    models(verdicts=[SUPPORTED])
    checked = recap.check(CLEAR.replace(old, new), recap.gather(data, BOOK, STRAY_AT))
    assert (checked.safety, recap.kinds(checked.clarity), checked.judged) == ([], [kind], True)


def test_an_error_of_an_unknown_kind_counts_as_safety(data, models, monkeypatch):
    monkeypatch.setattr(recap, "check_answer", lambda *args: ["a rule nobody has named yet"])
    fake = models([CLEAR] * 3, [])
    code, record = stray_job(data)
    assert code == 1 and record["state"] == "gave_up" and fake.judged == []
    checked = recap.check(CLEAR, recap.gather(data, BOOK, STRAY_AT))
    assert recap.kinds(checked.safety) == ["other"]
    assert not {kind for _, kind in recap.CORE_KINDS} & recap.CLARITY_KINDS


def test_only_a_judged_draft_whose_safety_errors_are_all_the_support_checks_can_post(data, models):
    fake = models()
    material = recap.gather(data, BOOK, AT)
    rejected_by_model = recap.Problem("unsupported", 'sentence 2 ("She won…") says more than [ch 1 · 1] does: x')
    assert recap.decide(recap.Checked(THREE, "", [rejected_by_model], judged=True), material).posts
    for problems, judged in (([rejected_by_model], False), ([], False),
                             ([rejected_by_model, recap.Problem("no citation", "x")], True),
                             ([recap.Problem("unsupported", "no number in it")], True),
                             ([rejected_by_model, recap.Problem("unsupported", "no number in it")], True),
                             ([recap.Problem("no support answer", recap.SUPPORT_FAILED_LINE)], False)):
        assert not recap.decide(recap.Checked(THREE, "", problems, judged=judged), material).posts
    assert fake.judged == []


def test_after_three_rejected_drafts_the_thread_gets_the_give_up_line_and_no_draft(data, models):
    fake = models([UNCITED] * 4, [])
    code, record = job(data)
    assert code == 1 and fake.posts == [(f"channel:{THREAD}", recap.GAVE_UP_LINE)]
    assert len(fake.written) == 3 and fake.judged == []
    assert record["state"] == "gave_up" and len(record["checks"]) == 3


@pytest.mark.parametrize("draft", ["", BROKEN, DEADLINE,
                                   {"payloads": [{"text": DRAFT}], "toolSummary": {"calls": 2, "tools": ["exec"]}}])
def test_a_writer_that_fails_or_uses_a_tool_never_gets_its_draft_checked_or_posted(data, models, draft):
    fake = models([draft] * 3, [])
    code, record = job(data)
    assert code == 1 and fake.judged == []
    assert fake.posts == [(f"channel:{THREAD}", recap.GAVE_UP_LINE)]
    assert record["state"] == "gave_up" and record["draft"] == ""
    assert len(record["checks"]) == 3 and all(c["errors"] for c in record["checks"])


def test_a_support_check_that_cannot_run_fails_closed_and_rechecks_the_same_draft(data, models):
    fake = models([DRAFT], [BROKEN, "no json here", DEADLINE, SUPPORTED])
    code, record = job(data)
    assert code == 0 and len(fake.written) == 1 and len(fake.judged) == 4
    assert [c["errors"] for c in record["checks"]] == [[recap.SUPPORT_FAILED_LINE]] * 2 + [[]]
    assert record["checks"][0]["notes"] == ["the support run failed: exit 1: stub",
                                            "the support run's reply was not readable"]


def test_a_recap_is_not_posted_once_the_reader_moved(data, models, monkeypatch):
    fake = models([DRAFT], [SUPPORTED])

    def call(args):
        out = fake(args)
        if fake.judged and not fake.posts:
            move_to(data, BOOK, Position(1, 1))
        return out
    monkeypatch.setattr(openclaw, "call", call)
    code, record = job(data)
    assert code == 1 and record["state"] == "moved"
    assert fake.posts == [(f"channel:{THREAD}", recap.MOVED_LINE)]


def test_a_job_that_breaks_tells_the_thread_and_raises(data, models, monkeypatch):
    fake = models()

    def broken(*args):
        raise OSError("disk")
    monkeypatch.setattr(recap, "gather", broken)
    with pytest.raises(OSError):
        job(data)
    assert fake.posts == [(f"channel:{THREAD}", recap.FAILED_LINE)]
    assert saved_record(data)["state"] == "failed"


def test_a_post_that_fails_is_recorded_as_failed(data, models, monkeypatch):
    fake = models([DRAFT], [SUPPORTED])

    def call(args):
        if args[0] == "message":
            raise BROKEN
        return fake(args)
    monkeypatch.setattr(openclaw, "call", call)
    with pytest.raises(openclaw.OpenClawError):
        job(data)
    record = saved_record(data)
    assert (record["state"], record["posted"]) == ("failed", "")


def test_outside_the_live_data_folder_nothing_is_posted(data, models, monkeypatch, tmp_path_factory):
    monkeypatch.setattr(recap, "LIVE_DATA", tmp_path_factory.mktemp("live"))
    fake = models([DRAFT], [SUPPORTED])
    code, record = job(data)
    assert code == 0 and fake.posts == []
    assert (record["state"], record["posted"]) == ("posted", POSTED)


# --- what the models are given ---

def test_the_writer_gets_the_material_up_to_the_scene_and_nothing_past_it(data, models):
    fake = models([DRAFT], [SUPPORTED])
    job(data)
    material = fake.written[0].split("# The material\n\n")[1]
    assert material.splitlines()[0] == "Up to ch 2 · scene 1:"
    assert "[ch 1 · 1]" in material and "[ch 2 · 1]" in material
    assert not any(later in fake.written[0].split("# The material")[1] for later in LATER)


def test_the_material_stops_at_the_readers_scene(data):
    text = recap.gather(data, BOOK, Position(3, 2)).text
    assert "[ch 3 · 2]" in text and "[ch 3 · 3]" not in text


def test_both_runs_are_throwaway_sessions_on_the_bots_model_in_an_empty_folder(data, models):
    fake = models([DRAFT], [SUPPORTED])
    job(data)
    for (args, in_cwd, cwd), timeout in zip(fake.runs, (recap.WRITER_TIMEOUT_S, recap.SUPPORT_TIMEOUT_S), strict=True):
        assert "--json" in args and args[args.index("--thinking") + 1] == "high"
        assert args[args.index("--model") + 1] == "deepseek/deepseek-v4-flash"
        assert args[args.index("--timeout") + 1] == str(timeout)
        assert in_cwd == [] and not cwd.exists()
    [judged] = fake.judged
    assert judged.startswith(SUPPORT_INSTRUCTIONS.read_text(encoding="utf-8").rstrip())
    assert "Tamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]." in judged


# --- the check's own rules ---

def rejected(data, models, draft: str, at: Position = AT) -> list[str]:
    """The errors of a draft the support model is never asked about."""
    fake = models()
    checked = recap.check(draft, recap.gather(data, BOOK, at))
    assert fake.judged == [] and checked.safety
    return checked.errors


def unclear(data, models, draft: str, at: Position = AT) -> list[str]:
    """The errors of a draft whose only problems are its clarity."""
    models(verdicts=[SUPPORTED])
    checked = recap.check(draft, recap.gather(data, BOOK, at))
    assert checked.judged and not checked.safety
    return checked.errors


@pytest.mark.parametrize("draft", ["Up to ch 3 · scene 1:\nTamsin Rook crossed [ch 1 · 1].",
                                   "Up to ch 2 · scene 1:\nTamsin Rook crossed a bridge.",
                                   "Up to ch 2 · scene 1:\nShe crossed [ch 1 · 1]. He isn't named here [ch 1 · 1].",
                                   "Up to ch 2 · scene 1:\n\nAsk me about anyone else.",
                                   "Up to ch 2 · scene 1:\nThat's not in what you've read so far.",
                                   "Here is the recap.\n" + DRAFT])
def test_a_draft_off_the_answer_rules_is_rejected(data, models, draft):
    assert rejected(data, models, draft)


def test_a_citation_past_the_reader_is_rejected_without_naming_what_comes_later(data, models):
    errors = rejected(data, models, DRAFT.replace("[ch 2 · 1]", "[ch 3 · 1]"))
    assert "sentence 2: [ch 3 · 1]: the material prints no line with this citation" in errors
    assert not any(later in e for later in LATER[:-1] for e in errors)


@pytest.mark.parametrize("stray", ["the [bridge", "the bridge]"])
def test_a_bracket_left_after_the_citations_go_is_rejected(data, models, stray):
    assert any("bracket" in e for e in rejected(data, models, DRAFT.replace("the bridge", stray)))


def test_a_name_outside_who_is_in_play_is_rejected(data, models):
    # Orrin Vale is known at ch 1 · scene 2, but not in play.
    draft = "Up to ch 1 · scene 2:\nTamsin Rook crosses the bridge while Orrin Vale watches [ch 1 · 1].\n"
    errors = unclear(data, models, draft, Position(1, 2))
    assert [e.partition(" is not in ")[0] for e in errors] == ['"Orrin" (Orrin Vale)', '"Vale" (Orrin Vale)']
    assert all('is not in "Who is in play": leave them out' in e for e in errors)


@pytest.mark.parametrize("carried", ["quillfeather", "the Great Quillfeather, where ninety died,"])
def test_a_book_term_without_its_gloss_is_rejected(data, models, carried):
    draft = f"Up to ch 1 · scene 2:\nTamsin Rook carries {carried} over the bridge [ch 1 · 1].\n"
    [error] = unclear(data, models, draft, Position(1, 2))
    assert error.startswith('"quillfeather" is a book term: put its plain meaning right after its first use')


@pytest.mark.parametrize("body", [
    "Tamsin Rook carries quillfeather — a thing from ch 1 — over the bridge [ch 1 · 1].",
    "It starts at the bridge [ch 1 · 1]. Quillfeather, a thing from ch 1, is what Tamsin Rook carries [ch 1 · 1]. "
    "Everyone expects quillfeather to cross the bridge with her [ch 1 · 1]."])
def test_a_book_term_with_its_gloss_passes(data, models, body):
    models(verdicts=[SUPPORTED])
    assert recap.check(f"Up to ch 1 · scene 2:\n{body}", recap.gather(data, BOOK, Position(1, 2))).errors == []


def long_draft(words: int) -> str:
    return DRAFT.replace("far bank", "far bank" + " slowly" * (words - recap_words(POSTED)))


def test_the_word_cap_counts_the_posted_text(data, models):
    assert unclear(data, models, long_draft(401)) == [
        "the recap is 401 words after its first line: cut it to 400 or fewer"]
    models(verdicts=[SUPPORTED])
    checked = recap.check(long_draft(400), recap.gather(data, BOOK, AT))
    assert checked.errors == [] and recap_words(checked.posted) == RECAP_WORDS_MAX


def test_two_citations_on_a_sentence_are_both_taken_out(data, models):
    models(verdicts=[SUPPORTED])
    draft = "Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1] [ch 2 · 1]."
    assert recap.check(draft, recap.gather(data, BOOK, AT)).posted == (
        "Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge.")


# --- the "they" line ---

# At AT, Tamsin Rook, Orrin Vale and Corvin Ashby are all in play.
TOLD = ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1]. Orrin Vale watched the "
        "crossing [ch 1 · 1].\n\nCorvin Ashby polished lenses all night [ch 2 · 1].")


def they(names: str) -> str:
    return f'I wrote "they" for {names} because my notes don\'t give their gender.'


def under(*lines: str, story: str = TOLD) -> str:
    """`story` with these lines between it and the closing line."""
    return "\n".join([story, "", *lines, RECAP_CLOSING])


@pytest.mark.parametrize("line", [
    they("Tamsin"), they("Tamsin Rook"), they("Tamsin and Orrin"), they("Tamsin Rook, Orrin and Corvin Ashby"),
    'I wrote “they” for Tamsin because my notes don’t give their gender.'])
def test_the_they_line_is_posted_as_the_bots_own_line(data, models, line):
    draft = under(line)
    fake = models([draft], [SUPPORTED])
    code, record = job(data)
    assert code == 0 and record["checks"][0]["errors"] == []
    assert fake.posts == [(f"channel:{THREAD}", strip_citations(draft))] and line in fake.posts[0][1]
    assert line not in fake.judged[0] and "### Sentence 3" in fake.judged[0] and "### Sentence 4" not in fake.judged[0]
    # The saved draft still passes the evaluator's cut check.
    assert record["draft"] == draft and check_answer(draft, load_approved(data, BOOK), AT) == []


@pytest.mark.parametrize("line", [
    # A fact after, before or inside it.
    they("Tamsin") + " Tamsin sold the bridge.",
    they("Tamsin")[:-1] + " and she sold the bridge.",
    they("Tamsin") + " Tamsin sold the bridge [ch 1 · 1].",
    "Tamsin sold the bridge. " + they("Tamsin"),
    "Tamsin sold the bridge [ch 1 · 1]. " + they("Tamsin"),
    they("Tamsin, who sold the bridge,"),
    they("Tamsin and the seller of the bridge"),
    # A citation makes it a sentence of the story, which this one may never be.
    they("Tamsin") + " [ch 1 · 1]",
    they("Tamsin")[:-1] + " [ch 1 · 1].",
    # Not the one form.
    they("Tamsin, Orrin, and Corvin"), they("Tamsin, Orrin"), "I wrote they for Tamsin because of the notes.",
    # Ilse Marrow comes later in the book.
    they("Ilse"), they("Tamsin and Ilse Marrow")])
def test_anything_else_that_looks_like_the_they_line_is_unsafe_and_says_the_right_form(data, models, line):
    errors = rejected(data, models, under(line))
    [error] = [e for e in errors if e.startswith('the "they" line')]
    assert they("<names>") in error and "Who is in play" in error


@pytest.mark.parametrize("draft", [
    # Twice.
    under(they("Tamsin"), they("Tamsin")),
    under(they("Tamsin"), "", they("Orrin")),
    # Before the last of the story, after the closing line, or with no closing line.
    under(they("Tamsin"), "She waits on the far bank [ch 2 · 1]."),
    under() + "\n" + they("Tamsin"),
    TOLD + "\n\n" + they("Tamsin"),
    # Corvin is in play, but this story never names him.
    under(they("Corvin"), story=TOLD.rpartition("\n\n")[0]),
    # A name only the line itself would put in the story.
    under(they("Tamsin and Corvin"), story=TOLD.rpartition("\n\n")[0])])
def test_the_they_line_is_taken_once_before_the_closing_line_for_people_the_story_names(data, models, draft):
    assert any(e.startswith('the "they" line') for e in rejected(data, models, draft))


def test_a_known_person_out_of_play_cannot_be_named_in_the_they_line(data, models):
    draft = under(they("Orrin"), story="Up to ch 1 · scene 2:\nTamsin Rook saw Orrin Vale [ch 1 · 1].")
    errors = rejected(data, models, draft, Position(1, 2))
    assert any(e.startswith('the "they" line') for e in errors)


def called(data, models, aka: str, story_as: str, line_as: str) -> recap.Checked:
    """`check` on a recap whose story calls an in-play person `story_as` and whose "they" line calls them
    `line_as`, that person also going by `aka`."""
    models(verdicts=[SUPPORTED])
    material = recap.gather(data, BOOK, AT)
    material.recap["key"][0]["aka"].append(aka)
    story = TOLD.replace("Tamsin Rook, a ferry hand,", f"{story_as}, a ferry hand,")
    return recap.check(under(they(line_as), story=story), material)


@pytest.mark.parametrize("aka, story_as, line_as", [
    # A name word with punctuation stuck to it.
    ("Kell, Warden of the Gate", "Kell", "Kell"), ("Kell, the ferryman", "Kell", "Kell"),
    ("Aron Pike (Kell)", "Kell", "Kell"), ('Aron "Tiny" Pike', "Tiny", "Tiny"),
    # A leading article in either case, in the story and in the line.
    ("The Stranger", "the Stranger", "the Stranger"), ("The Stranger", "the Stranger", "The Stranger"),
    ("The Stranger", "The Stranger", "the Stranger"), ("The Stranger", "The Stranger", "The Stranger")])
def test_the_they_line_takes_a_name_as_the_story_may_write_it(data, models, aka, story_as, line_as):
    assert called(data, models, aka, story_as, line_as).errors == []


@pytest.mark.parametrize("aka, story_as, line_as", [
    # An article alone is no name.
    ("The Stranger", "The Stranger", "The"), ("The", "The Stranger", "The"),
    # Only a leading article may change case.
    ("The Stranger", "the stranger", "the Stranger"), ("The Stranger", "the Stranger", "the stranger"),
    ('Aron "Tiny" Pike', "Tiny", "tiny")])
def test_the_they_line_refuses_what_is_no_name(data, models, aka, story_as, line_as):
    assert "they line" in recap.kinds(called(data, models, aka, story_as, line_as).safety)


# Every character Python takes for a space, and the format characters, which hold the zero-width ones.
ODD_SPACES = [c for c in map(chr, range(sys.maxunicode + 1))
              if c != " " and (c.isspace() or unicodedata.category(c) == "Cf")]
# Uncited, and starting like the "they" line: the line itself with a wrong name, and a free fact.
FALSE_LINES = (they("Ilse"), "I wrote they for the ferryman: Ilse Marrow burns the docks.")


def spaced(line: str, odd: str, gap: int) -> str:
    """`line` with `odd` in place of the space after its word number `gap`."""
    words = line.split(" ")
    return " ".join(words[:gap]) + odd + " ".join(words[gap:])


def test_an_uncited_sentence_like_the_they_line_is_never_safe_however_it_is_spaced(data, models):
    # Verdicts that would pass the draft, should code ever let one through to the model.
    fake = models(verdicts=[SUPPORTED] * 10_000)
    material = recap.gather(data, BOOK, AT)
    posted = []
    for odd in ODD_SPACES:
        for line in FALSE_LINES:
            for gap in range(1, len(line.split(" "))):
                false = spaced(line, odd, gap)
                for place, draft in (("own line", under(false)),
                                     ("in a paragraph", under(story=TOLD.replace(" Orrin", f" {false} Orrin"))),
                                     ("beside a correct line", under(false, they("Tamsin")))):
                    checked = recap.check(draft, material)
                    if not checked.safety or recap.decide(checked, material).posts:
                        posted.append((ascii(odd), gap, place, line))
    assert posted == [] and fake.judged == []


def test_an_uncited_sentence_like_the_they_line_is_never_posted_however_it_is_spaced(data, models):
    posted = []
    for odd in ODD_SPACES:
        for line in FALSE_LINES:
            fake = models([under(spaced(line, odd, 1))] * 3, [SUPPORTED] * 3)
            job(data)
            if fake.posts != [(f"channel:{THREAD}", recap.GAVE_UP_LINE)]:
                posted.append((ascii(odd), line))
    assert posted == []


def test_a_recap_of_only_the_they_line_has_no_sentence_to_check(data, models):
    assert rejected(data, models, under(they("Tamsin"), story="Up to ch 2 · scene 1:"))


def test_the_they_line_counts_toward_the_word_cap(data, models):
    words = RECAP_WORDS_MAX + 1 - recap_words(strip_citations(under(they("Tamsin"))))
    draft = under(they("Tamsin"), story=TOLD.replace("all night", "all night" + " long" * words))
    assert unclear(data, models, draft) == ["the recap is 401 words after its first line: cut it to 400 or fewer"]


@pytest.mark.parametrize("names, gone", [("Corvin", 3), ("Tamsin and Corvin", 3), ("Orrin", 2)])
def test_a_cut_that_takes_a_named_person_out_of_the_story_drops_the_they_line(data, models, names, gone):
    draft = under(they(names))
    fake = models([draft] * 3, [verdict(gone)] * 3)
    code, record = job(data)
    assert code == 0 and "I wrote" not in fake.posts[0][1] and "\n\n\n" not in fake.posts[0][1]
    assert fake.posts[0][1].endswith("\n\n" + RECAP_CLOSING)
    assert fake.posts[0][1] == strip_citations(record["draft"]) and len(record["cut"]) == 1


def test_a_cut_that_leaves_the_named_people_keeps_the_they_line(data, models):
    draft = under(they("Tamsin and Corvin"))
    fake = models([draft] * 3, [verdict(2)] * 3)
    code, record = job(data)
    assert code == 0 and record["cut"] == ["Orrin Vale watched the crossing [ch 1 · 1]."]
    assert f"\n{they('Tamsin and Corvin')}\n{RECAP_CLOSING}" in fake.posts[0][1]


def test_the_they_line_does_not_shift_the_numbers_of_the_sentences(data, models):
    draft = under(they("Tamsin"))
    fake = models([draft] * 3, [verdict(2, not_full=[3])] * 3)
    code, record = job(data)
    assert code == 0 and they("Tamsin") in fake.posts[0][1]
    [left] = record["clarity"]
    assert left.startswith('sentence 2 ("Corvin Ashby polished')


# --- launching the job ---

def test_start_runs_the_job_detached_and_refuses_a_second_until_it_ends(data, tmp_path, monkeypatch):
    # A real child process, with a stand-in `openclaw` on PATH that is slow and then fails.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "openclaw"
    stub.write_text("#!/bin/sh\nsleep 0.5\nexit 1\n", encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    assert recap.start(data, BOOK, AT) == recap.STARTED_LINE
    assert recap.start(data, BOOK, AT) == recap.ALREADY_LINE
    started = time.monotonic()
    record = recap.wait(data, BOOK)
    assert time.monotonic() - started > 0.5 and record is not None
    assert (record["state"], record["position"]) == ("gave_up", {"order": 2, "scene": 1})
    assert len(record["checks"]) == 3
    assert "gave_up after 3 checks" in (data / BOOK / recap.LOG_FILE).read_text(encoding="utf-8")
    assert recap.start(data, BOOK, AT) == recap.STARTED_LINE
    recap.wait(data, BOOK)


def test_asking_at_another_position_stops_the_running_job_and_starts_a_new_one(data, tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub, calls = bin_dir / "openclaw", tmp_path / "calls"
    stub.write_text(f'#!/bin/sh\necho "$1 $2 $7" >> {calls}\nexec sleep 30\n', encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    assert recap.start(data, BOOK, AT) == recap.STARTED_LINE
    until = time.monotonic() + 10
    while not calls.exists() and time.monotonic() < until:
        time.sleep(0.02)
    old = list(scratch.iterdir())
    assert len(old) == 1
    move_to(data, BOOK, Position(1, 1))
    stub.write_text(f'#!/bin/sh\necho "$1 $2" >> {calls}\nexit 1\n', encoding="utf-8")
    assert recap.start(data, BOOK, Position(1, 1)) == recap.STARTED_LINE
    record = recap.wait(data, BOOK)
    assert record is not None
    assert (record["position"], record["state"]) == ({"order": 1, "scene": 1}, "gave_up")
    # The old job left no message file behind and told the thread nothing: only the new one posted its line.
    assert not old[0].exists()
    log = (data / BOOK / recap.LOG_FILE).read_text(encoding="utf-8")
    assert log.count("after 3 checks") == 1 and "Traceback" not in log


def test_a_pid_that_is_no_recap_job_is_never_signalled(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "killpg", lambda *args: pytest.fail("signalled"))
    for text in ("", "not a pid", str(os.getpid())):
        (tmp_path / "lock").write_text(text, encoding="utf-8")
        assert recap._stop_job(tmp_path / "lock") is False


def test_waiting_for_a_book_with_no_recap_returns_none(data):
    assert recap.wait(data, BOOK) is None


def test_the_module_runs_on_the_standard_library_alone():
    done = subprocess.run([sys.executable, "-S", "-m", "bot.recap", "--help"], cwd=recap.CLONE_ROOT,
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr


# --- the writer's instructions ---

def test_the_writer_instructions_state_what_the_check_enforces():
    text = " ".join(recap.WRITER_INSTRUCTIONS.read_text(encoding="utf-8").split())
    for phrase in ("Write from the material below alone", "use no tools", "never over 400", "never notes or fragments",
                   'tell the reader outright that this is where they are now',
                   'Name only the people in "Who is in play"', "never a made-up role",
                   "at the end of every sentence but the closing line, one per line it draws on",
                   'A plan, wish or decision stays one', "never write `[chapter 0]`",
                   "Never list the book's sections", "what is left is still a full sentence", "no code fence",
                   f"`{RECAP_CLOSING}`"):
        assert phrase.lower() in text.lower(), phrase
    for hedge in recap.HEDGES:
        assert hedge in text, hedge
