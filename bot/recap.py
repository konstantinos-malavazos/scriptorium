"""Write a recap in code: draft it, check it, and post it in the book's thread only if it passes.

    python3 -m bot.recap <book> --data-dir ~/.openclaw/scriptorium      (launched by start, detached)

`bot.discuss recap` calls `start`, which launches this module and returns a line for the agent to
relay; the agent never sees the material, a draft or the recap. The job drafts with one model run,
checks the draft with code and a second model run, and hands the errors to the next draft, at most
MAX_CHECKS times. Only a safety problem withholds a recap; a clarity problem (CLARITY_KINDS) earns another
draft, never a refusal. It posts the first draft with no problem, else the safe one with the fewest clarity
problems, else what `decide` can save of the last one, or one line saying there is no recap. Outside the live
data folder (an evaluation run) it posts nothing and only writes the record.

The record is <book>/recap.json: `state` (writing, posted, gave_up, moved or failed), `position`,
`draft` (the tagged draft that was posted, without any cut sentence; the last one when none was), `cut` (the
sentences cut from it), `clarity` (the clarity errors left in it), `posted` (what the thread got) and
`checks`, one entry per attempt. `gave_up` is every ending without a safe draft; `failed` is a job that broke.
"""
import argparse
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from bot import openclaw
from bot.new_thread import book_name, thread_for
from core.brief import (_NAME_WORD, RECAP_WORDS_MAX, Position, build_brief, build_recap, recap_words, render_recap,
                        stray_names, term_lines, unglossed_terms)
from core.cut import FALLBACK, check_answer, position_line, strip_citations
from core.extract import _write_text, read_outputs
from core.reader import saved_position
from core.split import load_approved
from core.support import (RECAP_CLOSING, SUPPORT_INSTRUCTIONS, is_not_full, pair_sentences, rejected_sentences,
                          sentences, support_message, unsupported, without_sentences)

STARTED_LINE = "Writing your recap. I'll post it here in a few minutes, once it passes the spoiler check."
ALREADY_LINE = "I'm already writing your recap. I'll post it here once it passes the spoiler check."
GAVE_UP_LINE = "I couldn't write a recap that passed the spoiler check. Ask again to try afresh."
FAILED_LINE = "Something went wrong while I was writing your recap, so there isn't one. Ask again to try afresh."
MOVED_LINE = "You've moved since I started your recap, so I didn't post it. Ask again for one at your new place."
# The fallback's own words: outside the exact fallback they hint at what the reader hasn't seen.
HEDGES = ("so far", "what you've read", "not yet", "isn't named", "not named")
# The bot's own line under a recap that calls someone "they": one form, whose only open part is known names.
THEY_LINE = 'I wrote "they" for {} because my notes don\'t give their gender.'
THEY_ADVICE = (f'the "they" line has one form: {THEY_LINE.format("<names>")} Put it alone on its line, once, right '
               'before the closing line, with no citation. <names> is "A", "A and B" or "A, B and C": people under '
               '"Who is in play", each by a name your own sentences use.')
_LIKE_THEY_LINE = re.compile(r"\bI wrote\W+they\W+for\b", re.IGNORECASE)
_STRAIGHT_QUOTES = str.maketrans("“”’", "\"\"'")
# A name's leading article stands in either case; an article alone is never a name.
_ARTICLE = re.compile(r"(?:the|an?)(?!\S)", re.IGNORECASE)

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

UNSUPPORTED = "unsupported"
NO_ANSWER = "no support answer"
BAD_THEY_LINE = "they line"
STRAY_NAME, BOOK_TERM, TOO_LONG, HALF_SENTENCE = "stray name", "book term", "too long", "half sentence"
# The only kinds a posted recap may still have: every other kind is safety, one nobody has named included.
CLARITY_KINDS = frozenset((STRAY_NAME, BOOK_TERM, TOO_LONG, HALF_SENTENCE))
# What tells core's own errors (check_answer, pair_sentences) apart. None may map to a clarity kind: the
# errors quote the draft, so a draft could hold any of these words.
CORE_KINDS = (("the first line must be exactly", "wrong first line"), ("past the reader's", "citation past the reader"),
              ("unknown citation", "unknown citation"), ("a scene the section doesn't have", "unknown citation"),
              ("the material prints no line", "citation not printed"), ("no citation", "no citation"),
              ("the fallback must be", "hint"))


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


@dataclass(frozen=True)
class Problem:
    """One thing wrong with a draft: `error` is the writer's to read and may quote the draft, `kind` never does."""
    kind: str
    error: str


def kinds(problems: list[Problem]) -> list[str]:
    """The distinct kinds of `problems`, in order; they hold no draft text."""
    return list(dict.fromkeys(p.kind for p in problems))


@dataclass
class Checked:
    """What `check` found in `draft`. `posted` is the draft without its citations. `judged` means the support
    model answered for every sentence; without it no draft is safe, whatever `problems` says."""
    draft: str
    posted: str
    problems: list[Problem]
    notes: list[str] = field(default_factory=list)
    judged: bool = False

    @property
    def errors(self) -> list[str]:
        return [p.error for p in self.problems]

    @property
    def safety(self) -> list[Problem]:
        return [p for p in self.problems if p.kind not in CLARITY_KINDS]

    @property
    def clarity(self) -> list[Problem]:
        return [p for p in self.problems if p.kind in CLARITY_KINDS]

    @property
    def safe(self) -> bool:
        return self.judged and not self.safety

    @property
    def support_failed(self) -> bool:
        return any(p.kind == NO_ANSWER for p in self.problems)


def position_label(approved: dict, pos: Position) -> str:
    return next(u["label"] for u in approved["sections"] if u["order"] == pos.order)


ANSWER_HINT_ADVICE = ("stop after what you can cite and say nothing about what is missing; or make the whole answer "
                      f"after the first line exactly {FALLBACK!r}")
# A recap is never the fallback line, so its advice must not offer it.
RECAP_HINT_ADVICE = "remove it and state only what the cited lines say"


def hedges(answer: str, advice: str = ANSWER_HINT_ADVICE) -> list[str]:
    """An error for each of HEDGES in the answer after its first line, however its words are spaced, unless
    that is exactly FALLBACK. Each one quotes the hint and gives `advice`."""
    body = answer.strip().partition("\n")[2].strip()
    if body == FALLBACK:
        return []
    flat = " ".join(body.replace("’", "'").lower().split())
    return [f"{hedge!r}: {advice}" for hedge in HEDGES if hedge in flat]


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

def _core_problem(error: str) -> Problem:
    kind = next((kind for words, kind in CORE_KINDS if words in error), "other")
    # The one core error of this kind is about the fallback line, and offers it as the whole answer.
    return Problem(kind, f"{FALLBACK!r}: {RECAP_HINT_ADVICE}" if kind == "hint" else error)


def _name_pattern(name: str) -> str:
    """The pattern that finds `name`: as written, but for the case of a leading article."""
    if not _ARTICLE.match(name):
        return re.escape(name)
    return f"[{name[0].upper()}{name[0].lower()}]{re.escape(name[1:])}"


def _they_line(draft: str, key: list[dict]) -> tuple[str, bool] | None:
    """None unless the line before `draft`'s closing line is a whole THEY_LINE naming only "Who is in play"
    people. Else (the draft without it, whether the other sentences name everyone it names)."""
    lines = draft.strip().split("\n")
    # Line 1 is the position line.
    filled = [i for i in range(1, len(lines)) if lines[i].strip()]
    fields = [f for person in key for f in (person["name"], *person["aka"])]
    known = {n.translate(_STRAIGHT_QUOTES) for f in fields
             for n in (f, *(w for w in _NAME_WORD.findall(f) if w[:1].isupper())) if not _ARTICLE.fullmatch(n)}
    if not known or len(filled) < 2 or lines[filled[-1]].strip() != RECAP_CLOSING:
        return None
    at = filled[-2]
    # Names are matched against the known ones, never captured as free text.
    name = f"(?:{'|'.join(map(_name_pattern, sorted(known, key=len, reverse=True)))})"
    head, tail = map(re.escape, THEY_LINE.split("{}"))
    found = re.fullmatch(f"{head}({name}(?:(?:, {name})* and {name})?){tail}",
                         lines[at].strip().translate(_STRAIGHT_QUOTES))
    if not found:
        return None
    rest = "\n".join(lines[:at] + lines[at + 1:])
    told = " ".join(strip_citations(s) for s in sentences(rest)).translate(_STRAIGHT_QUOTES)
    return rest, all(re.search(rf"(?<!\w){_name_pattern(n)}(?!\w)", told) for n in re.findall(name, found[1]))


def _story(draft: str, key: list[dict]) -> str:
    """`draft` without its "they" line. A line that may not stand as one stays, a sentence like any other."""
    line = _they_line(draft, key)
    return line[0] if line and line[1] else draft


def _rules(draft: str, material: Material) -> tuple[str, list[Problem], list[dict]]:
    """(the draft without its citations, the problems under every rule code can check, the sentence pairs)."""
    problems = [_core_problem(e) for e in check_answer(draft, material.approved, material.position)]
    posted = strip_citations(draft).strip()
    story = _story(draft, material.recap["key"])
    told = strip_citations(story).strip()
    if _LIKE_THEY_LINE.search(told):
        problems.append(Problem(BAD_THEY_LINE, THEY_ADVICE))
    # On the posted text: a citation can split a hint in the draft.
    problems += [Problem("hint", e) for e in hedges(posted, RECAP_HINT_ADVICE)]
    # `hedges` lets the fallback line through: it answers a question, and is never a recap.
    if posted.partition("\n")[2].strip() == FALLBACK:
        problems.append(Problem("hint", f"{FALLBACK!r}: {RECAP_HINT_ADVICE}"))
    if "[" in posted or "]" in posted:
        problems.append(Problem("bracket", "a square bracket is left once the citations go: use brackets only for "
                                           "citations"))
    for word, name in stray_names(told, material.recap["key"], material.characters, material.text):
        problems.append(Problem(STRAY_NAME, f'"{word}" ({name}) is not in "Who is in play": leave them out, or say '
                                            'only what their cited line says they do ("the one who …"), never a role '
                                            'or title no line gives them'))
    for term in unglossed_terms(told, term_lines(material.text)):
        problems.append(Problem(BOOK_TERM, f'"{term}" is a book term: put its plain meaning right after its first use '
                                           "(after the whole name when it is part of one), in words from its Terms "
                                           "line, set off by dashes (—) or commas, or use those plain words instead "
                                           "of it"))
    words = recap_words(posted)
    if words > RECAP_WORDS_MAX:
        problems.append(Problem(TOO_LONG, f"the recap is {words} words after its first line: cut it to "
                                          f"{RECAP_WORDS_MAX} or fewer"))
    pairs, unpaired = pair_sentences(story, material.text, material.recap["key"])
    problems += [_core_problem(e) for e in unpaired]
    if not pairs and all(p.kind in CLARITY_KINDS for p in problems):
        problems.append(Problem("no sentence", "the recap has no sentence to check"))
    return posted, problems, pairs


def check(draft: str, material: Material) -> Checked:
    """Check a tagged draft against the material it was written from."""
    posted, problems, pairs = _rules(draft, material)
    checked = Checked(draft, posted, problems)
    if checked.safety:
        return checked
    # The model runs on every draft code finds safe, clear or not; a failed or unreadable run is retried
    # once, a timed-out one is not, and the check fails closed rather than pass a recap nobody checked.
    try:
        found = _support_errors(pairs, checked.notes)
        if found is None:
            found = _support_errors(pairs, checked.notes)
    except SupportTimeout:
        found = None
    if found is None:
        problems.append(Problem(NO_ANSWER, SUPPORT_FAILED_LINE))
    else:
        problems += [Problem(HALF_SENTENCE if is_not_full(e) else UNSUPPORTED, e) for e in found]
        checked.judged = True
    return checked


@dataclass(frozen=True)
class CutSentence:
    """`n` is its number in the draft as written."""
    n: int
    sentence: str

    def reason(self) -> str:
        """Which sentence and why, without its text."""
        return f"sentence {self.n} (rejected by the support check)"


@dataclass
class Decision:
    """What becomes of a last draft. `posted` is the text that may be posted, None to give up, and then `why`
    says so without quoting the draft. `draft` is the tagged draft behind `posted`, or the one given up on.
    `safety` is every safety problem met, those a cut took out included; `clarity` is what is left in `draft`."""
    draft: str
    checked: Checked
    safety: list[Problem]
    clarity: list[Problem]
    cut: list[CutSentence] = field(default_factory=list)
    posted: str | None = None
    why: str = ""

    @property
    def posts(self) -> bool:
        return self.posted is not None


def _renumbered(halves: list[Problem], gone: list[int]) -> list[Problem]:
    """The half-sentence problems of the sentences not in `gone`, under their numbers once those are out."""
    out = []
    for p in halves:
        m = re.match(r"sentence (\d+)", p.error)
        n = int(m[1]) if m else 0
        if n not in gone:
            new = n - sum(g < n for g in gone)
            out.append(Problem(p.kind, p.error.replace(f"sentence {n}", f"sentence {new}", 1)))
    return out


def decide(checked: Checked, material: Material) -> Decision:
    """What to do with a draft when there is no other to fall back on and none to come, given what `check`
    said of it on the same `material`. No model runs here.

    A safe draft posts as it is. When the support model's rejections are its only safety problems, those
    sentences are cut, at most MAX_CUT and never the opening, and the code's safety rules run on the rest:
    the model judged each sentence by itself, so every one that stays has passed. Anything else gives up."""
    result = Decision(checked.draft, checked, checked.safety, checked.clarity)
    if checked.safe:
        result.posted = checked.posted
        return result
    if not checked.judged:
        result.why = SUPPORT_FAILED_LINE if checked.support_failed else "a safety rule is broken"
        return result
    going = rejected_sentences([p.error for p in checked.safety])
    if not going:
        result.why = "a safety problem names no sentence to cut"
        return result
    before = sentences(_story(checked.draft, material.recap["key"]))
    cut = [CutSentence(n, before[n - 1]) for n in going]
    would_go = ", ".join(c.reason() for c in cut)
    if 1 in going:
        result.why = f"the opening sentence would go: {would_go}"
        return result
    if len(going) > MAX_CUT:
        result.why = f"more than {MAX_CUT} sentences would go: {would_go}"
        return result
    # A "they" line counts here as the sentence after the last judged one, so `going` never holds it.
    kept = without_sentences(checked.draft, going)
    line = _they_line(kept, material.recap["key"])
    if line and not line[1]:
        # The cut took the story's last mention of someone the line names, so the line goes too.
        kept = without_sentences(line[0], ())
    posted, problems, pairs = _rules(kept, material)
    left = Checked(kept, posted, problems)
    # Each sentence left must be the very one that was judged.
    if left.safety or [p["sentence"] for p in pairs] != [s for n, s in enumerate(before, 1) if n not in going]:
        result.safety = checked.safety + left.safety
        result.why = f"what is left breaks a safety rule once these go: {would_go}"
        return result
    result.draft, result.posted, result.cut = kept, posted, cut
    result.clarity = left.clarity + _renumbered([p for p in checked.clarity if p.kind == HALF_SENTENCE], going)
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
    """The checked recap, ready to post, or None when no attempt gave one. Keeps the draft it came from, else
    the last one, and every attempt's errors in `record`."""
    draft, errors, recheck = "", [], False
    safe: list[Checked] = []
    checked: Checked | None = None
    for n in range(1, MAX_CHECKS + 1):
        checked = None
        if not recheck:
            try:
                draft = _draft(writer_message(material.text, draft, errors))
            except DraftFailed as e:
                record["checks"].append({"n": n, "draft": "", "errors": [str(e)], "notes": []})
                continue
        record["draft"] = draft
        checked = check(draft, material)
        record["checks"].append({"n": n, "draft": draft, "errors": checked.errors, "notes": checked.notes})
        if checked.safe:
            safe.append(checked)
            if not checked.clarity:
                break
        # A support run that never answered says nothing against the draft: the next check takes it as it is.
        recheck = checked.support_failed
        if not recheck:
            errors = checked.errors
    if safe:
        # min takes the first of equals, so the newest goes first.
        checked = min(reversed(safe), key=lambda c: len(c.clarity))
    if checked is None:
        return None
    decision = decide(checked, material)
    if decision.posts:
        record.update(draft=decision.draft, cut=[c.sentence for c in decision.cut],
                      clarity=[p.error for p in decision.clarity])
    return decision.posted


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
    else:
        _finish(data_dir, book, record, "gave_up", GAVE_UP_LINE)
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
                               "clarity": [], "posted": "", "checks": []})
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
