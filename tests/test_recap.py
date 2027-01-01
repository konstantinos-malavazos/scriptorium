import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bot import openclaw, recap
from core.brief import RECAP_WORDS_MAX, Position, recap_words
from core.extract import run as index
from core.reader import move_to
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
                             "draft": "", "cut": [], "posted": "", "checks": []})
    code = recap.run(data, BOOK)
    return code, recap.read_record(data, BOOK)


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
    fake = models([THREE] * 3, [verdict(2, not_full=[3])] * 3)
    assert job(data)[0] == 0
    assert fake.posts[0][1] == ("Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge.\n\n"
                                "Ask me about anyone else.")


@pytest.mark.parametrize("draft, rejects", [
    (THREE, verdict(1)),
    (THREE.replace("She won [ch 1 · 1].", "She won [ch 1 · 1]. She slept [ch 1 · 1]. She ate [ch 1 · 1]."), verdict(2, 3, 4)),
    # The cut would take the only explanation of a book term with it.
    (THREE.replace("She won", "She carries quillfeather — a thing from ch 1 —").replace("far bank", "far bank with quillfeather"),
     verdict(2))])
def test_a_draft_that_a_cut_cannot_save_still_gives_up(data, models, draft, rejects):
    fake = models([draft] * 3, [rejects] * 3)
    code, record = job(data)
    assert code == 1 and fake.posts == [(f"channel:{THREAD}", recap.GAVE_UP_LINE)]
    assert record["state"] == "gave_up" and record["cut"] == []


def test_only_errors_the_support_model_gave_lead_to_a_cut_of_what_it_rejects(data, models):
    fake = models()
    material = recap.gather(data, BOOK, AT)
    by_rules = recap.check(UNCITED, material)
    assert by_rules.errors and recap.save_by_cutting(UNCITED, by_rules, material).posted is None
    rejected_by_model = 'sentence 2 ("She won…") says more than [ch 1 · 1] does: x'
    checked = recap.Checked(POSTED, [rejected_by_model], judged=True)
    assert recap.save_by_cutting(THREE, checked, material).posted is not None
    for bad in (recap.Checked(POSTED, [rejected_by_model]), recap.Checked(POSTED, []),
                recap.Checked(POSTED, [rejected_by_model, *by_rules.errors], judged=True),
                recap.Checked(POSTED, [recap.SUPPORT_FAILED_LINE], support_failed=True)):
        assert recap.save_by_cutting(THREE, bad, material).posted is None
    assert fake.judged == []


# At this place Orrin Vale is known but not in play.
STRAY_AT = Position(1, 2)
STRAY = ("Up to ch 1 · scene 2:\nTamsin Rook crossed the bridge [ch 1 · 1]. Orrin watched her [ch 1 · 1].\n\n"
         "She slept [ch 1 · 2]. She woke [ch 1 · 2].\n\nAsk me about anyone else.")


def stray_job(data) -> tuple[int, dict]:
    move_to(data, BOOK, STRAY_AT)
    return job(data, STRAY_AT)


def test_a_sentence_with_a_stray_name_is_cut_on_the_last_check_and_the_rest_is_checked_then_posted(data, models):
    fake = models([STRAY] * 3, [SUPPORTED])
    code, record = stray_job(data)
    assert code == 0
    assert [text for _, text in fake.posts] == ["Up to ch 1 · scene 2:\nTamsin Rook crossed the bridge.\n\n"
                                                "She slept. She woke.\n\nAsk me about anyone else."]
    assert len(fake.written) == 3 and '"Orrin" (Orrin Vale) is not in "Who is in play"' in fake.written[2]
    [judged] = fake.judged
    assert "Orrin watched" not in judged
    assert all(f"sentence: {s}" in judged for s in ("Tamsin Rook crossed the bridge [ch 1 · 1].",
                                                    "She slept [ch 1 · 2].", "She woke [ch 1 · 2]."))
    assert record["cut"] == ["Orrin watched her [ch 1 · 1]."] and "Orrin" not in record["draft"]
    assert record["checks"][-1]["draft"] == STRAY
    assert record["checks"][-1]["after_cut"] == {"errors": [], "notes": []}


def test_a_sentence_the_support_check_rejects_after_a_stray_name_cut_is_cut_too(data, models):
    # The check numbers the sentences that are left, so its 2 is "She slept".
    fake = models([STRAY] * 3, [verdict(2)])
    code, record = stray_job(data)
    assert code == 0 and len(fake.judged) == 1
    assert fake.posts[0][1] == ("Up to ch 1 · scene 2:\nTamsin Rook crossed the bridge.\n\nShe woke.\n\n"
                                "Ask me about anyone else.")
    assert record["cut"] == ["Orrin watched her [ch 1 · 1].", "She slept [ch 1 · 2]."]


def test_a_name_broken_over_two_sentences_takes_both(data, models):
    draft = STRAY.replace("Orrin watched her [ch 1 · 1].", "She saw Orrin [ch 1 · 1]. Vale’s lamp was lit [ch 1 · 1].")
    fake = models([draft] * 3, [SUPPORTED])
    code, record = stray_job(data)
    assert code == 0 and "Orrin" not in fake.posts[0][1] and "Vale" not in fake.posts[0][1]
    assert len(record["cut"]) == 2


@pytest.mark.parametrize("verdicts", [[BROKEN, BROKEN], ["no json here", BROKEN], [DEADLINE]])
def test_no_answer_from_the_support_check_after_a_stray_name_cut_posts_nothing(data, models, verdicts):
    fake = models([STRAY] * 3, verdicts)
    code, record = stray_job(data)
    assert code == 1 and fake.verdicts == []
    assert fake.posts == [(f"channel:{THREAD}", recap.GAVE_UP_LINE)]
    assert (record["state"], record["cut"], record["draft"]) == ("gave_up", [], STRAY)
    assert record["checks"][-1]["after_cut"]["errors"] == [recap.SUPPORT_FAILED_LINE]


@pytest.mark.parametrize("draft, verdicts", [
    # The name is in the opening.
    (STRAY.replace("crossed the bridge", "crossed the bridge with Orrin"), []),
    # Three sentences hold one.
    (STRAY.replace("She slept", "Vale slept").replace("She woke", "Orrin woke"), []),
    # The support check's rejections take the count over two.
    (STRAY, [verdict(2, 3)]),
    (STRAY.replace("She slept", "Vale slept"), [verdict(2)]),
    # The support check rejects the opening.
    (STRAY, [verdict(1)]),
    # Another rule is broken: a sentence with no citation, then the word cap.
    (STRAY.replace("She slept [ch 1 · 2].", "She slept."), []),
    (STRAY.replace("She slept", "She slept" + " well" * 400), []),
    # The cut takes the only explanation of a book term.
    (STRAY.replace("Orrin watched her", "Orrin has quillfeather — a thing from ch 1 —").replace(
        "She woke", "She woke with quillfeather"), [])])
def test_a_stray_name_draft_that_a_cut_cannot_save_gives_up(data, models, draft, verdicts):
    fake = models([draft] * 3, verdicts)
    code, record = stray_job(data)
    assert code == 1 and len(fake.judged) == len(verdicts)
    assert fake.posts == [(f"channel:{THREAD}", recap.GAVE_UP_LINE)]
    assert (record["state"], record["cut"], record["draft"]) == ("gave_up", [], draft)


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
    assert fake.posts == [(f"channel:{THREAD}", recap.FAILED_LINE)]
    assert record["state"] == "failed" and record["draft"] == ""
    assert len(record["checks"]) == 3 and all(c["errors"] for c in record["checks"])


def test_a_support_check_that_cannot_run_fails_closed_and_rechecks_the_same_draft(data, models):
    fake = models([DRAFT], [BROKEN, "no json here", DEADLINE, SUPPORTED])
    code, record = job(data)
    assert code == 0 and len(fake.written) == 1 and len(fake.judged) == 4
    assert [c["errors"] for c in record["checks"]] == [[recap.SUPPORT_FAILED_LINE]] * 2 + [[]]
    assert record["checks"][0]["notes"] == ["the support run failed: exit 1: stub",
                                            "the support run's reply was not readable"]


def test_a_support_check_that_never_runs_posts_no_recap(data, models):
    fake = models([DRAFT], [DEADLINE] * 3)
    code, record = job(data)
    assert code == 1 and fake.posts == [(f"channel:{THREAD}", recap.FAILED_LINE)]
    assert record["state"] == "failed"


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
    assert recap.read_record(data, BOOK)["state"] == "failed"


def test_a_post_that_fails_is_recorded_as_failed(data, models, monkeypatch):
    fake = models([DRAFT], [SUPPORTED])

    def call(args):
        if args[0] == "message":
            raise BROKEN
        return fake(args)
    monkeypatch.setattr(openclaw, "call", call)
    with pytest.raises(openclaw.OpenClawError):
        job(data)
    record = recap.read_record(data, BOOK)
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


# --- the check's own rules: none of these reaches the support model ---

def rejected(data, models, draft: str, at: Position = AT) -> list[str]:
    fake = models()
    checked = recap.check(draft, recap.gather(data, BOOK, at))
    assert fake.judged == []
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
    errors = rejected(data, models, draft, Position(1, 2))
    assert [e.partition(" is not in ")[0] for e in errors] == ['"Orrin" (Orrin Vale)', '"Vale" (Orrin Vale)']
    assert all('is not in "Who is in play": leave them out' in e for e in errors)


@pytest.mark.parametrize("carried", ["quillfeather", "the Great Quillfeather, where ninety died,"])
def test_a_book_term_without_its_gloss_is_rejected(data, models, carried):
    draft = f"Up to ch 1 · scene 2:\nTamsin Rook carries {carried} over the bridge [ch 1 · 1].\n"
    [error] = rejected(data, models, draft, Position(1, 2))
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
    assert rejected(data, models, long_draft(401)) == [
        "the recap is 401 words after its first line: cut it to 400 or fewer"]
    models(verdicts=[SUPPORTED])
    checked = recap.check(long_draft(400), recap.gather(data, BOOK, AT))
    assert checked.errors == [] and recap_words(checked.posted) == RECAP_WORDS_MAX


def test_two_citations_on_a_sentence_are_both_taken_out(data, models):
    models(verdicts=[SUPPORTED])
    draft = "Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge [ch 1 · 1] [ch 2 · 1]."
    assert recap.check(draft, recap.gather(data, BOOK, AT)).posted == (
        "Up to ch 2 · scene 1:\nTamsin Rook, a ferry hand, crossed the bridge.")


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
    assert time.monotonic() - started > 0.5
    assert (record["state"], record["position"]) == ("failed", {"order": 2, "scene": 1})
    assert len(record["checks"]) == 3
    assert "failed after 3 checks" in (data / BOOK / recap.LOG_FILE).read_text(encoding="utf-8")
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
    assert (record["position"], record["state"]) == ({"order": 1, "scene": 1}, "failed")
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
