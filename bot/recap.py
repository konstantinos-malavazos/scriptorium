"""Write a recap in code: draft it, check it, and post it in the book's thread only if it passes.

    python3 -m bot.recap <book> --data-dir ~/.openclaw/scriptorium      (launched by start, detached)

`bot.discuss recap` calls `start`, which launches this module and returns a line for the agent to
relay; the agent never sees the material, a draft or the recap. The job drafts with one model run,
checks the draft with code and a second model run, and hands the errors to the next draft, at most
MAX_CHECKS times. When all the last check rejects is a sentence or two, those are cut (`save_by_cutting`).
It posts the checked text, or one line saying there is no recap. Outside the live
data folder (an evaluation run) it posts nothing and only writes the record.

The record is <book>/recap.json: `state` (writing, posted, gave_up, moved or failed), `position`,
`draft` (the last tagged draft, without any cut sentence), `cut` (the sentences cut from it), `posted`
(what the thread got) and `checks`, one entry per attempt; the last has `after_cut`, the errors and notes
of the check on what a stray name cut left, when there was one.
"""
import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from bot import openclaw
from bot.new_thread import book_name, thread_for
from core.brief import (RECAP_WORDS_MAX, Position, build_brief, build_recap, recap_words, render_recap, stray_names,
                        term_lines, unglossed_terms)
from core.cut import FALLBACK, check_answer, position_line, strip_citations
from core.extract import _write_text, read_outputs
from core.reader import saved_position
from core.split import load_approved
from core.support import (SUPPORT_INSTRUCTIONS, pair_sentences, rejected_sentences, sentences, support_message,
                          unsupported, without_sentences)

STARTED_LINE = "Writing your recap. I'll post it here in a few minutes, once it passes the spoiler check."
ALREADY_LINE = "I'm already writing your recap. I'll post it here once it passes the spoiler check."
GAVE_UP_LINE = "I couldn't write a recap that passed the spoiler check. Ask again to try afresh."
FAILED_LINE = "Something went wrong while I was writing your recap, so there isn't one. Ask again to try afresh."
MOVED_LINE = "You've moved since I started your recap, so I didn't post it. Ask again for one at your new place."
# The fallback's own words: outside the exact fallback they hint at what the reader hasn't seen.
HEDGES = ("so far", "what you've read", "not yet", "isn't named", "not named")

LIVE_DATA = Path("~/.openclaw/scriptorium").expanduser()
CLONE_ROOT = Path(__file__).resolve().parent.parent
WRITER_INSTRUCTIONS = CLONE_ROOT / "prompts" / "recap-writer.md"
RECORD_FILE = "recap.json"
LOCK_FILE = "recap.lock"
LOG_FILE = "recap.log"
MAX_CHECKS = 3
MAX_CUT = 2
STOP_WAIT_S = 20
# The bot's own chat model. Recap runs alone pass --thinking; answers and indexing keep the config's default, max.
MODEL = "deepseek/deepseek-v4-flash"
THINKING = "high"
WRITER_TIMEOUT_S = 900
SUPPORT_TIMEOUT_S = 450
SUPPORT_DEADLINE_TEXT = "deadline"  # what `openclaw agent exec` says when --timeout runs out
SUPPORT_FAILED_LINE = "the support check could not run"


class SupportTimeout(Exception):
    """The support run hit its deadline."""


class DraftFailed(Exception):
    """The writer's run gave no draft that may be used."""


@dataclass(frozen=True)
class Material:
    approved: dict
    position: Position
    recap: dict
    text: str
    characters: list[dict]


@dataclass
class Checked:
    """`posted` is the draft without its citations; it may be posted only when `judged` (the support model
    answered for every sentence) and `errors` is empty."""
    posted: str
    errors: list[str]
    notes: list[str] = field(default_factory=list)
    support_failed: bool = False
    judged: bool = False


def position_label(approved: dict, pos: Position) -> str:
    return next(u["label"] for u in approved["sections"] if u["order"] == pos.order)


def hedges(answer: str) -> list[str]:
    """An error for each of HEDGES in the answer after its first line, unless that is exactly FALLBACK."""
    body = answer.strip().partition("\n")[2].strip()
    if body == FALLBACK:
        return []
    flat = body.replace("’", "'").lower()
    return [f"{hedge!r}: stop after what you can cite and say nothing about what is missing; or make the "
            f"whole answer after the first line exactly {FALLBACK!r}" for hedge in HEDGES if hedge in flat]


def gather(data_dir: Path, book: str, upto: Position) -> Material:
    """Everything a recap at `upto` may draw on; nothing past it is read."""
    approved = load_approved(data_dir, book)
    chapter0, sections = read_outputs(data_dir, book, approved, upto)
    recap = build_recap(chapter0, sections, upto, chapter0_labels=[u["label"] for u in approved["chapter0"]])
    text = render_recap(recap, position_line(position_label(approved, upto), upto.scene)).rstrip("\n")
    return Material(approved, upto, recap, text, build_brief(chapter0, sections, upto)["characters"])


# ---- the two model runs ----

def _model_run(message: str, timeout_s: int) -> str:
    """The stdout of one throwaway `openclaw agent exec` session given `message`; raises OpenClawError."""
    # `agent exec`, as in bot.index_bot: a throwaway session the exec tool's OPENCLAW_SHELL=exec allows. The
    # message sits outside the empty cwd, so the session's workspace holds nothing of the book.
    with tempfile.TemporaryDirectory(prefix="scriptorium-recap-") as tmp:
        prompt, cwd = Path(tmp) / "message.md", Path(tmp) / "cwd"
        prompt.write_text(message, encoding="utf-8")
        cwd.mkdir()
        return openclaw.call(["agent", "exec", "--message-file", str(prompt), "--model", MODEL,
                              "--cwd", str(cwd), "--timeout", str(timeout_s), "--thinking", THINKING, "--json"])


def writer_message(material: str, rejected: str = "", errors: list[str] | None = None) -> str:
    """The writer's instructions, the material, and the last rejected draft with its errors, if any."""
    parts = [WRITER_INSTRUCTIONS.read_text(encoding="utf-8").rstrip(), "# The material", material]
    if rejected:
        parts += ["# Your last draft", rejected, "# What the check rejected in it",
                  "\n".join(f"- {e}" for e in errors or [])]
    return "\n\n".join(parts) + "\n"


def _draft(message: str) -> str:
    try:
        out = _model_run(message, WRITER_TIMEOUT_S)
        text = openclaw.reply_text(out).strip()
    except openclaw.OpenClawError as e:
        raise DraftFailed(f"the writer's run failed: {str(e)[:200]}") from e
    # Tools could reach text outside the material, so a draft from a run that used one is never checked.
    if openclaw.used_tools(out):
        raise DraftFailed("the draft was thrown away: the writer used a tool")
    if not text:
        raise DraftFailed("the writer's run gave no text")
    return text


def _support_errors(pairs: list[dict], reasons: list[str]) -> list[str] | None:
    """The support model's errors for `pairs` ([] when it finds every sentence supported); None when its
    run failed or its reply was unreadable, which the caller must never read as a pass. Why it failed goes
    onto `reasons`; raises SupportTimeout when the run hit its deadline, which is not worth a second run."""
    message = support_message(pairs, SUPPORT_INSTRUCTIONS.read_text(encoding="utf-8"))
    try:
        reply = openclaw.reply_text(_model_run(message, SUPPORT_TIMEOUT_S))
    except openclaw.OpenClawError as e:
        reasons.append(f"the support run failed: {str(e)[:200]}")
        if SUPPORT_DEADLINE_TEXT in str(e).lower():
            raise SupportTimeout from e
        return None
    found = unsupported(reply, pairs)
    if found is None:
        reasons.append("the support run's reply was not readable")
    return found


# ---- the check ----

def _strays(text: str, material: Material) -> list[tuple[str, str]]:
    return stray_names(text, material.recap["key"], material.characters, material.text)


def _stray_errors(posted: str, material: Material) -> list[str]:
    return [f'"{word}" ({name}) is not in "Who is in play": leave them out, or say only what their cited '
            'line says they do ("the one who …"), never a role or title no line gives them'
            for word, name in _strays(posted, material)]


def _rules(draft: str, material: Material) -> tuple[str, list[str], list[dict]]:
    """(the draft without its citations, the errors of every rule code can check, the sentence pairs)."""
    errors = check_answer(draft, material.approved, material.position) + hedges(draft)
    posted = strip_citations(draft).strip()
    if "[" in posted or "]" in posted:
        errors.append("a square bracket is left once the citations go: use brackets only for citations")
    errors += _stray_errors(posted, material)
    for term in unglossed_terms(posted, term_lines(material.text)):
        errors.append(f'"{term}" is a book term: put its plain meaning right after its first use (after the '
                      "whole name when it is part of one), in words from its Terms line, set off by dashes (—) "
                      "or commas, or use those plain words instead of it")
    words = recap_words(posted)
    if words > RECAP_WORDS_MAX:
        errors.append(f"the recap is {words} words after its first line: cut it to {RECAP_WORDS_MAX} or fewer")
    pairs, unpaired = pair_sentences(draft, material.text, material.recap["key"])
    errors += unpaired
    if not errors and not pairs:
        errors.append("the recap has no sentence to check")
    return posted, errors, pairs


def check(draft: str, material: Material) -> Checked:
    """Check a tagged draft against the material it was written from."""
    posted, errors, pairs = _rules(draft, material)
    if errors:
        return Checked(posted, errors)
    # The model runs only on a draft every mechanical check passed; a failed or unreadable run is retried
    # once, a timed-out one is not, and the check fails closed rather than pass a recap nobody checked.
    notes: list[str] = []
    try:
        found = _support_errors(pairs, notes)
        if found is None:
            found = _support_errors(pairs, notes)
    except SupportTimeout:
        found = None
    if found is None:
        return Checked(posted, [SUPPORT_FAILED_LINE], notes, support_failed=True)
    return Checked(posted, found, notes, judged=True)


@dataclass(frozen=True)
class CutSentence:
    """`n` is its number in the draft as written; `words` the stray names in it, empty when it was the
    support check that rejected it."""
    n: int
    sentence: str
    words: tuple[str, ...]

    def reason(self) -> str:
        """Which sentence and why, without its text: only the stray names are quoted."""
        names = ", ".join(f'"{w}"' for w in self.words)
        return f"sentence {self.n} ({f'stray name {names}' if names else 'rejected by the support check'})"


@dataclass
class CutResult:
    """`posted` is the text that may be posted, None when the draft cannot be saved, and then `why` says so
    without quoting the draft. `checked` is the last check that ran, on `draft` or on it before the last cut."""
    draft: str
    checked: Checked
    cut: list[CutSentence] = field(default_factory=list)
    posted: str | None = None
    why: str = ""


def _cut(result: CutResult, found: dict[int, tuple[str, ...]], material: Material) -> str | None:
    """Take the sentences numbered in `found` (with their stray names) out of `result.draft`. The text that is
    left once every code rule passes on it, or None, with `result.why` set and nothing taken out."""
    before = sentences(result.draft)
    gone = {c.n for c in result.cut}
    numbers = [n for n in range(1, len(before) + len(gone) + 1) if n not in gone]
    going = [CutSentence(numbers[n - 1], before[n - 1], words) for n, words in sorted(found.items())]
    would_go = ", ".join(c.reason() for c in result.cut + going)
    if not going:
        result.why = "no sentence holds what the check rejects"
    elif 1 in found:
        result.why = f"the opening sentence would go: {would_go}"
    elif len(result.cut) + len(going) > MAX_CUT:
        result.why = f"more than {MAX_CUT} sentences would go: {would_go}"
    else:
        kept = without_sentences(result.draft, found)
        posted, broken, pairs = _rules(kept, material)
        # Each sentence left must be the very one that was, or is to be, judged.
        if not broken and [p["sentence"] for p in pairs] == [s for n, s in enumerate(before, 1) if n not in found]:
            result.draft, result.cut = kept, result.cut + going
            return posted
        result.why = f"what is left breaks a rule once these go: {would_go}"
    return None


def save_by_cutting(draft: str, checked: Checked, material: Material) -> CutResult:
    """What can be posted of `draft`, given what `check` said of it; at most MAX_CUT sentences are cut.

    When stray names are its only errors, every sentence with one goes and the support model judges the rest.
    Sentences the support model rejects, then or in `checked`, go without another run: it judges each sentence
    by itself and ran on all of them, so every one that stays has passed. The opening is never cut."""
    result = CutResult(draft, checked)
    if checked.errors and checked.errors == _stray_errors(checked.posted, material):
        words = {n: tuple(word for word, _ in _strays(strip_citations(sentence), material))
                 for n, sentence in enumerate(sentences(draft), 1)}
        if _cut(result, {n: tuple(dict.fromkeys(w)) for n, w in words.items() if w}, material) is None:
            return result
        checked = result.checked = check(result.draft, material)
    if not checked.judged:
        result.why = SUPPORT_FAILED_LINE if checked.support_failed else "a rule other than stray names is broken"
    elif not checked.errors:
        result.posted = checked.posted
    else:
        result.posted = _cut(result, dict.fromkeys(rejected_sentences(checked.errors) or [], ()), material)
    return result


# ---- the job ----

def record_path(data_dir: Path, book: str) -> Path:
    return data_dir / book / RECORD_FILE


def read_record(data_dir: Path, book: str) -> dict | None:
    path = record_path(data_dir, book)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _save(data_dir: Path, book: str, record: dict) -> None:
    _write_text(record_path(data_dir, book), json.dumps(record, ensure_ascii=False, indent=1) + "\n")


def write_recap(material: Material, record: dict) -> str | None:
    """The checked recap, ready to post, or None when no attempt gave one. Keeps the last draft and every
    attempt's errors in `record`."""
    draft, errors, recheck = "", [], False
    for n in range(1, MAX_CHECKS + 1):
        if not recheck:
            try:
                draft = _draft(writer_message(material.text, draft, errors))
            except DraftFailed as e:
                record["checks"].append({"n": n, "draft": "", "errors": [str(e)], "notes": []})
                continue
        record["draft"] = draft
        checked = check(draft, material)
        record["checks"].append({"n": n, "draft": draft, "errors": checked.errors, "notes": checked.notes})
        if not checked.errors:
            return checked.posted
        # A support run that never answered says nothing against the draft: the next check takes it as it is.
        recheck = checked.support_failed
        if not recheck:
            errors = checked.errors
        if n == MAX_CHECKS:
            saved = save_by_cutting(draft, checked, material)
            if saved.checked is not checked:
                record["checks"][-1]["after_cut"] = {"errors": saved.checked.errors, "notes": saved.checked.notes}
            if saved.posted is not None:
                record["draft"], record["cut"] = saved.draft, [c.sentence for c in saved.cut]
            return saved.posted
    return None


def _live(data_dir: Path) -> bool:
    return os.path.realpath(data_dir) == os.path.realpath(LIVE_DATA)


def _finish(data_dir: Path, book: str, record: dict, state: str, text: str) -> None:
    try:
        if _live(data_dir):
            thread = thread_for(data_dir, book)
            if thread is None:
                raise ValueError(f"no thread recorded for {book}")
            openclaw.post(thread, text)
        record.update(state=state, posted=text)
    except Exception:
        record["state"] = "failed"
        raise
    finally:
        _save(data_dir, book, record)


def run(data_dir: Path, book: str) -> int:
    """Write the recap `start` recorded. 0 = posted, 1 = no recap, and the thread was told."""
    record = read_record(data_dir, book)
    if record is None:
        raise ValueError(f"no recap was started for {book}")
    upto = Position(record["position"]["order"], record["position"]["scene"])
    try:
        text = write_recap(gather(data_dir, book, upto), record)
        # The recap is safe only at the position it was written for.
        moved = saved_position(data_dir, book) != upto
    except Exception:
        _finish(data_dir, book, record, "failed", FAILED_LINE)
        raise
    if moved:
        _finish(data_dir, book, record, "moved", MOVED_LINE)
    elif text is not None:
        _finish(data_dir, book, record, "posted", text)
    elif any(c["draft"] and c["errors"] != [SUPPORT_FAILED_LINE] for c in record["checks"]):
        _finish(data_dir, book, record, "gave_up", GAVE_UP_LINE)
    else:
        _finish(data_dir, book, record, "failed", FAILED_LINE)
    print(f"{record['state']} after {len(record['checks'])} checks", flush=True)
    return 0 if record["state"] == "posted" else 1


def _stop_job(path: Path) -> bool:
    """Ask the job whose pid the lock file holds to stop; False when it holds no running recap job."""
    try:
        pid = int(path.read_text(encoding="utf-8"))
        # The pid could by now be another process: only a recap job is ever signalled.
        if b"bot.recap" not in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0"):
            return False
        os.killpg(pid, signal.SIGTERM)
    except (ValueError, OSError):
        return False
    return True


def start(data_dir: Path, book: str, upto: Position) -> str:
    """Launch the job for a recap at `upto`; returns the line to relay. A job already running for `upto`
    is left alone; one for another position is stopped and replaced."""
    path = data_dir / book / LOCK_FILE
    position = {"order": upto.order, "scene": upto.scene}
    # The job inherits this open file, so the lock lasts until the job ends, however it ends.
    with open(path, "a", encoding="utf-8") as lock:
        deadline, stopped = time.monotonic() + STOP_WAIT_S, False
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                running = read_record(data_dir, book) or {}
                if running.get("state") == "writing" and not stopped:
                    if running.get("position") == position:
                        return ALREADY_LINE
                    stopped = _stop_job(path)
                if time.monotonic() > deadline:
                    raise TimeoutError(f"the running recap job for {book} did not stop") from None
                time.sleep(0.05)
        lock.truncate(0)
        _save(data_dir, book, {"state": "writing", "position": position, "draft": "", "cut": [],
                               "posted": "", "checks": []})
        with open(data_dir / book / LOG_FILE, "a", encoding="utf-8") as log:
            job = subprocess.Popen([sys.executable, "-m", "bot.recap", book, "--data-dir", str(data_dir.resolve())],
                                   cwd=CLONE_ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                   start_new_session=True, pass_fds=(lock.fileno(),))
        lock.write(str(job.pid))
    return STARTED_LINE


def wait(data_dir: Path, book: str) -> dict | None:
    """Block until no recap job runs for the book, then its record; None when none was started."""
    path = data_dir / book / LOCK_FILE
    if path.exists():
        with open(path, "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
    return read_record(data_dir, book)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m bot.recap", description="Write the recap bot.discuss started.")
    parser.add_argument("book", type=book_name)
    parser.add_argument("--data-dir", required=True, type=lambda p: Path(p).expanduser())
    args = parser.parse_args(argv)
    # Stopped by a newer request: unwind, so a model run is killed and its message file removed, and post nothing.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return run(args.data_dir, args.book)


if __name__ == "__main__":
    sys.exit(main())
