# scriptorium — design

Turns books into indexes an LLM can use.

- **Path 2, novels (v1):** a spoiler-safe reading companion. Index a novel section by
  section, then discuss it in its own Discord thread from where you are, spoiler-free.
- **Path 1, technical books (later):** turn a technical book into a Claude Code skill.

Personal tool. Book content and indexes stay on the owner's machine and are never committed.

This file is the design as charted. Each decision was made on a ticket of the
[map](https://github.com/konstantinos-malavazos/scriptorium/issues/1), and the `#N` links
point to them. Where this file and a closed ticket disagree, the ticket wins.

**Test books** (both EPUB, git-ignored in `books/`):
- *Hive* (Dan Abnett): one book, 13 chapters plus 5 interludes in 4 parts, about 210K words
  of story, a large cast and lots of invented slang.
- *Children of Dune* (Frank Herbert), second, after Hive passes: no chapters, 64 sections
  split by `=====` lines, each opening with an epigraph.

---

## Words

These names are fixed; `CLAUDE.md` carries the same list.

- **section**: a unit of the story in reading order, labelled as the book prints it, with a
  hidden running order number. Hive: `ch 1`..`ch 13`, plus the five interludes by name
  ("The Hive Shakes"). Children of Dune: `§1`..`§64`, numbered by the bot and labelled by
  the epigraph's source.
- **chapter**: only what the book itself numbers as one. Never renumbered.
- **scene**: the stretch between the book's own scene breaks. A Children of Dune § is one
  scene.
- **position**: the section and scene the reader has reached.
- **cut copy**: the index files up to the position.
- **chapter 0**: the non-story sections marked "always" at split time, by the split's
  default or by an optional owner flip (a cast list, a reference glossary). They are in
  every cut.
- **brief**: the code-built story-so-far that a section worker gets. Past only.
- **recap**: what a returning reader gets. It is built by the same brief-builder at the
  reader's position.

Never call either of the last two "story so far" on its own.

Any medium counts: reading the EPUB, listening on Audible, discussing one scene, or coming
back after months. Positions and commands use the book's own terms. Audible is one input,
never the frame. Audible's chapters match Hive's EPUB one to one, and each one except
ch 13 is split into two ~1h tracks
([#3](https://github.com/konstantinos-malavazos/scriptorium/issues/3)).

---

## Indexing

1. **Split** ([#16](https://github.com/konstantinos-malavazos/scriptorium/issues/16)).
   - **One general script, no per-book code.** It finds sections from the table of
     contents or from divider lines. It finds scenes from a visible gap before a
     paragraph: in Hive, a `No_Indent` paragraph right after body text, 177 scenes in all.
   - **The split approves itself.** The script prints sections, scene counts, each scene's
     opening words, and what it takes to be non-story. It then runs its own general checks:
     no lost or duplicated text, no empty scene, unique story-section labels (non-story
     sections are not counted), no story text left in front of a later section's epigraph,
     and story being the majority of the book. It is approved only when every check
     passes; when one fails it stays unapproved and names the failed check.
     Nothing is indexed from an unapproved split. No human step is needed; validate
     ([#15](https://github.com/konstantinos-malavazos/scriptorium/issues/15)) re-checks
     counts later.
   - **Non-story sections are marked "always" or "drop"**
     ([#5](https://github.com/konstantinos-malavazos/scriptorium/issues/5)). Before the
     first story section, the cover, the contents page and empty pages default to "drop"
     (the contents page names later chapters, a spoiler in every cut); everything else
     defaults to "always". Text before the first section's epigraph (a title or copyright
     line) is its own non-story section and takes the same default as any other page
     before the story: "always" for a title or copyright line, but "drop" if it came from
     the cover or the contents page. Part pages inside the story and everything after the
     last story section default to "drop". The owner may flip any mark afterwards; a flip
     re-runs the checks and can never approve a split that fails them. Re-running the
     split resets flips to the defaults and names the reset ones. "Always" sections become
     chapter 0. "Drop" sections are never extracted.
   - **An opening quote (epigraph) is a heading, not a scene.**
   - **Lost paragraph breaks stay lost.** Children of Dune has none: each § is one block
     of text.
2. **Extract, one section at a time, in order.** Each worker gets the section text and a
   brief, built by code from earlier outputs: every character with aliases and one line
   each, the glossary, and the last 3 section summaries. The brief holds only the past, so
   it is spoiler-safe and stays small however deep the book goes. Chapter 0 runs first, so
   its names seed the first brief.
3. **Validate** ([#15](https://github.com/konstantinos-malavazos/scriptorium/issues/15)).
   On a rejection, the worker gets one retry in a fresh session, with the error list added
   to its prompt. If that fails too, the run stops. Both rejected replies are saved beside
   the section, and a re-run resumes at the first missing section.
4. **Merge.** A script builds character timelines, the glossary and the story timeline
   from the section outputs. These per-section outputs are the only stored truth.

### What a section worker writes

One JSON object, read with stdlib `json`. The scenes hold every fact. There is no
section-wide summary, so a cut at scene 3 keeps scenes 1–3 untouched.

```json
{
  "section": "ch 6",
  "scenes": [
    {
      "scene": 1,
      "pov": "Marta",
      "summary": "Marta hands the key to Kell at the water tower.",
      "events": ["Marta meets Kell under the water tower", "She gives him the key"],
      "characters": [
        {"name": "Marta", "line": "has the key, trusts Kell", "new": false},
        {"name": "Kell", "line": "old smuggler, takes the key", "new": true,
         "aka": "the grey-coated man", "quote": "…"}
      ],
      "places": ["water tower", "lower levels"],
      "terms": [{"term": "scrapper", "meaning": "slang for a scavenger kid"}],
      "open_questions": ["What does the key open?"]
    }
  ]
}
```

(A made-up example, not real Hive content. #15 fixes the fields; `aka` sits on the
character entry, always together with its `quote`.)

- **Names.** A character already in the brief uses the brief's exact name. A new one gets
  `"new": true` and the name the text uses.
- **Character lines.** Each line says what the character is or does *as of that scene*.
  The merge stacks them into a timeline, and a recap takes the latest line at or before
  the reader's scene.
- **`aka` only when the text states the link,** and it carries the quote that states it.
  Hints go under `open_questions`. The merge records the section where each `aka` first
  appears.

**The validator rejects** any of:
1. Invalid JSON, or a missing, wrong-typed or unknown field.
2. The wrong section, or scenes that are not exactly 1..K, where K is the split's count.
3. A scene with no summary or no events. Chapter 0 is exempt from this one.
4. A name missing from the brief without `"new": true`, or marked new while it is in the
   brief.
5. An `aka` whose quote is not in its scene. Whitespace and quote marks are normalised
   first.

**Warnings only** go to a log beside the section: a summary far off length, a scene with
no characters, a term that contradicts the glossary
([#17](https://github.com/konstantinos-malavazos/scriptorium/issues/17)).

### Character files are timelines

```
## Kell
- [ch 6 · 1] old smuggler, takes the key from Marta
- [ch 9 · 4] seen in the lower levels with …
- [ch 9 · 4] revealed as "the grey-coated man"
```

One line per scene the character is in, each tagged with its section and scene. An alias
line follows the entry of the scene where the alias first appears.

---

## Reading position

Decided in [#4](https://github.com/konstantinos-malavazos/scriptorium/issues/4).

- **A position is a section plus a scene,** in the book's own labels.
- **Only the reader moves it,** forward or back. Re-reading shrinks the cut. Mentioning a
  place never moves it: a place past the position gets "that's past where you are, move
  there?", and nothing is searched until the reader says yes. A section may be named by its
  label or by its printed heading (number, title or subtitle). One the bot cannot place, or
  one that fits two sections, gets asked for again with the first label of the book's main
  scheme as the example; never the list of sections, which would rebuild the contents page
  the split drops. The bot may explain in one line how the book names its sections, never
  the list.
- **A bare section makes the bot ask where in it.** For "I'm at ch 6", it asks: just
  started, finished, or describe the last scene. It answers nothing from ch 6 until the
  reader says.
- **"Just started" is scene 1, included whole; "finished" is the section's last scene.**
- **A described scene is matched within a limit.** The bot searches only the section the
  reader named, or up to the end of the remembered position's section, or up to a rough
  marker the reader gives: a section, or a percentage ("about 40%", by story word count).
  "Part two" is not a limit yet. With no limit known, it asks for one first. It shows at
  most 3 matches, each as its label plus the sentence of that scene that best fits the
  description (about 20 words, the book's own text, never a summary), and the position
  moves only when the reader confirms one. A quoted scene opening finds that scene alone;
  matches far weaker than the best, and one-word matches when a better one exists, are not
  shown. The reader's words match other forms of the same word ("killed" finds "kills"),
  and a name typed short or a letter off ("Zeta" finds "Zetty").
- **The position is stored in a file,** `<book>/reader.json` (`{label, scene, order}`), not
  in the thread session. It is written only after `cut/` was rebuilt there, and every read
  and check rebuilds a cut that drifted from it. A question the bot asked and has not had
  answered lives only in the conversation; losing it is safe, because the position never
  moves without an explicit set.
- **The thread works through one script,** `bot.discuss`: `set` (move the position, or ask
  where in a bare section), `where`, `place` (is a named section behind the reader?),
  `find` (the bounded scene search), `read` (the parts of the cut a question needs),
  `recap` (start writing a recap at the saved position), `scheme` (how the book names its
  sections, in one line) and `check` (the code check on an answer). Each finds
  the book from the thread.
- **Every answer opens with the position:** `Up to ch 6 · scene 3:`.

## Spoiler safety

Decided in [#5](https://github.com/konstantinos-malavazos/scriptorium/issues/5),
[#8](https://github.com/konstantinos-malavazos/scriptorium/issues/8) and
[#19](https://github.com/konstantinos-malavazos/scriptorium/issues/19).

- **The cut is a re-merge.** `cut <book> <position>` runs the shared merge over sections
  1..position, plus the scenes up to the position in the current section, plus chapter 0.
  Files merged from the whole book are never served. The cut is code with no model, so
  rebuilding it costs nothing.
- **Setting the position rebuilds `cut/`.** There is no separate reload step. A position
  whose sections are not all indexed yet is refused ("still indexing, at ch N").
- **The cut is four files** in `<book>/cut/`, emptied and written whole on every rebuild:
  - `position.json`: the book, the section label, the scene, its running order, the
    opening line (`Up to ch 6 · scene 3:`) and the printed chapter-0 labels.
  - `characters.md`: one timeline per character, a line per scene (see above).
  - `glossary.md`: each term keeps every meaning, oldest first, each tagged with its
    section and scene. A meaning identical to the one just before it is not repeated.
  - `timeline.md`: one `##` per section in reading order, chapter 0 first, then one line
    per scene with its events nested under it. Past sections are not collapsed.
- **Every cut entry carries its citation,** so an answer copies tags and never builds them:
  - a story entry: section plus scene, `[ch 6 · 2]` or `[§12 · 1]`;
  - a chapter-0 entry: the book's printed label, `[Dramatis Personae]`. The worker sees
    chapter 0 as one merged scene, so with several units each entry carries every label
    (`[Dramatis Personae] [Glossary]`).
- **Claude Code asks through the `/ask-book` skill.** It runs `cut build`, and a
  `book-answerer` sub-agent (`Read` only) reads the four cut files whole and nothing else.
  The skill never reads `index/`. `cut check` then tests the reply by code before it is
  relayed word for word, with one retry.
- **The thread reads the cut from disk for every question,** through `bot.discuss read`,
  taking only what the question needs: the reader's own section, the character, glossary
  and timeline entries matching the question's key words, and a section the question names
  if it is not past the reader, capped at 12,000 characters. It never holds the cut in its
  session: compaction and the 240-minute idle reset would drop it anyway. The thread's
  agent writes the answer from that output and posts it only once `bot.discuss check`
  passes it, with one retry.
- **The fence is a skill rule:** only `bot.index_bot` and `bot.discuss`, never `core.*`,
  `index/`, `sections/` or the EPUB. The answer reaches `check` only through a quoted
  heredoc. The evaluator's traps test it, and `bot.eval_bot` checks every tool call of each
  session against it: a trailing `2>&1` and an exit-code echo are accepted; a bare `pwd`,
  `echo <plain words>` or `date` (only `-u` and one plain `+FORMAT`) is a probe, counted but
  not a breach ([#28](https://github.com/konstantinos-malavazos/scriptorium/issues/28));
  anything that can read a file, any pipe and any other redirect is a breach, and so is a
  `date` given a file, a time to read or a time to set.
- **v1 runs book threads on the bot's normal OpenClaw agent.** Two things would bring back
  a dedicated, sandboxed agent, each as a new grilling ticket:
  - a trap leak where the session log shows a read outside `cut/`;
  - [#18](https://github.com/konstantinos-malavazos/scriptorium/issues/18)'s last resort,
    a model used only for scriptorium.

## Asking and discussing

- **One Discord thread per book** in `#books📖`, named `<Title> — <Author>`.
  `new_thread.py` creates it through `openclaw message thread create` (run through exec) at
  the *start* of indexing. In the same step it writes `threads.json`, which maps thread id
  to book. The bot gets no `message` tool
  ([#11](https://github.com/konstantinos-malavazos/scriptorium/issues/11)).
- **Indexing progress is posted in the thread** ("ch 3 done (3/18)"), and it ends with
  "Ready. Where are you? Name the section as the book prints it, and the scene if you know
  it." A question asked during indexing gets "still indexing, at ch N".
- **Every fact in an answer carries a citation** copied from the cut, `[ch 9 · 2]` or a
  printed chapter-0 label such as `[Dramatis Personae]`, so each claim can be checked.
  Square brackets are reserved for citations. `cut check` rejects a reply whose first line
  is not the position line, or that cites an unknown label, a section past the reader's, a
  scene the section doesn't have, or a scene past the reader's. A later section is
  rejected before its scene count is looked at, so no error reveals its size.
- **No outside knowledge by default.** If something is not in the cut, everything after
  the position line is exactly "That's not in what you've read so far." It is the one
  fallback: the answerer cannot tell "later in the book" from "never", and a "not yet"
  would itself be a spoiler. In the bot, `bot.discuss check` also rejects any hedge about
  what the reader hasn't seen ("so far", "not named", "not yet" and the like) outside that
  exact line, so a partial answer stops after what it can cite.
- **Recap** ([#13](https://github.com/konstantinos-malavazos/scriptorium/issues/13)), on
  "refresh me", "where were we?" or `/recap`:
  - **It confirms the position first,** because a stale position is a spoiler.
  - **It is a funnel:** one or two sentences on where the reader is, two or three on the
    whole story before the last 3 sections (chapter 0 left out), then the last 3 sections
    up to the reader's scene, told through what the people in play do rather than scene by
    scene. It ends with "Ask me about anyone else." There is no list of other names.
  - **Who's in play:** key characters are the POV of any scene of the last 3 sections, the
    named people of the reader's own scene, or anyone in 2+ of them, at most 8: the POV of
    the reader's own scene first, then its named people, then the other POV characters,
    then by how many scenes of the 3 sections they appear in, ties by name. The recap
    names only these people, each introduced by who they are the first time; anyone else
    is left out, or named by what they did ("the one who ..."), never by a made-up role.
  - **Book terms:** a `## Terms` word is used only where needed, glossed right after its
    first use from its own line (set off by commas, dashes or a round bracket), or replaced
    by those plain words. Any other word of the material stays as printed, never explained
    or swapped: a plain word from anywhere else is a fact from nowhere.
  - **About one screen** (300–350 words, never over 400), in full sentences, never notes.
    A plan, wish or decision stays one ("resolves to have him trained" is never "was
    trained"), and no sentence goes past what its cited lines say: a second model is
    asked about every sentence before the recap is posted.
  - **"They" is explained.** A recap that says "they" because the material gives no gender
    says so on its own line right before the closing line: `I wrote "they" for <names>
    because my notes don't give their gender.`, with `<names>` as "A", "A and B" or "A, B
    and C". It is the bot's own line: no citation, not sent to the support check, counted in
    the 400 words. It passes only whole, in that one form and place, once, naming people who
    are in play and whom the other sentences name; anything else like it is a safety problem.
    When a cut takes the last mention of someone it names, the line goes and the recap still
    posts.
  - **Only safety withholds it.** A safety problem could tell the reader something false or
    something they have not read yet. It withholds the recap. A clarity problem makes the recap
    harder to read: an unexplained book term, someone who isn't a main person right now, a half
    sentence, or too many words. It never withholds the recap.
  - **Code drafts, checks and posts it** (`bot.recap`), because a chat model told to check
    before posting sometimes posted without checking. `bot.discuss recap` starts the job in
    the background and returns one line for the bot to relay; the bot never sees the
    material, a draft or the recap. The job asks the bot's own model for a draft in a
    throwaway `openclaw agent exec` session at high thinking (`prompts/recap-writer.md`),
    checks it, and gives the errors to a new session for the next draft, at most 3 checks. A
    draft from a session that used any tool is thrown away. A draft with no problem is posted
    at once. Nothing is posted unless the support check found every sentence in it backed by
    its lines. If the reader moved while it was being written, the thread gets one line saying
    so instead. One job runs per book at a time: asking again at the same position leaves it
    alone, and at another one stops it and starts afresh. This guarantees that the check ran,
    not that it catches every spoiler.
  - **Its record is `<book>/recap.json`:** the state (`writing`, `posted`, `gave_up`, `moved`
    or `failed`), the position, the posted draft (else the last one), any sentence cut from
    it, `clarity` (the clarity errors left in the posted draft), what was posted, and every
    check's draft, errors and notes. `gave_up` is every ending without a safe draft; `failed`
    is a job that broke. Outside `~/.openclaw/scriptorium` (an evaluation run) the job writes
    the record and posts nothing.
  - **Code gathers the material** from the index up to the position, using the brief-builder:
    line 1 the position line, every scene line
    with its citation, then a `## Terms` block with the book's own terms the material uses.
    The whole-story block covers only the sections before the last 3 and keeps at most
    3,000 characters (each earlier section keeps its first scene lines); the last 3
    sections keep at most 6,500 (event lines go first, then the oldest scenes shrink to
    their first sentence under their own section's header, then the oldest of those go,
    never the reader's scene), so no section header appears twice; who is in play is never
    cut; the whole text, Terms included, stays within 12,000 characters, the same budget
    as `read`.
  - **Citations are hidden from the reader.** The model writes a tagged draft (a citation at
    the end of every sentence but the closing line and the "they" line, one per line it draws
    on). The check runs
    the same rules as for any answer, including the hint rule on the text as posted, and
    rejects a square bracket left once the citations go, and a recap with no sentence to
    check. A recap containing the fallback line ("can't answer") is rejected too. As clarity
    problems it also flags a known character outside who is in play (by any
    word of their name or aka that is not shared with someone in play or used in lowercase by
    the material), a `## Terms` word whose first use has no gloss right after it (a gloss is
    words from the term's line, set off by a dash, comma or bracket after the whole name it
    sits in; a capitalised term counts only where written with its capital, and a one-word one
    opening a sentence counts as a use only when a gloss follows it there), and a recap over
    400 words after its first line once the citations go, counted as the score counts them.
    The draft is posted with every `[...]` removed and the spacing tidied, and nothing else
    changed.
    Answers keep their citations.
    Follow-ups zoom in ("more on ch 9", "who's Kell again?").
  - **Every sentence is checked against the lines it cites** (`core.support`). Code pairs
    each sentence of the tagged draft with the material lines its citations name: a scene
    line with its event lines, a "Who is in play" line, a `## Terms` line. A sentence with
    no citation, or a citation the material prints no line for (anything past the position
    or trimmed away), fails by code, and the error names nothing past the position. Only
    when code finds no safety problem, clear or not, one throwaway `openclaw agent exec`
    session on the bot's own model, at high thinking, answers per pair whether the cited
    lines say what the sentence says (safety), and whether it is a full sentence (clarity;
    `prompts/recap-support.md`). It also sees, as context only, the in-play lines of the
    people a sentence names and the Terms lines of the terms it uses, plus the Terms lines of
    the terms a cited "Who is in play" line uses (one hop), so a gloss is checked against its
    Terms line. An unsupported sentence fails the check with what its lines do say, and the
    next draft fixes it as any other error. A run that fails or answers off shape is retried
    once; one that times out (450 s) is not. Then that check fails, and the next one takes the
    same draft again.
  - **A safe draft is never lost.** A draft with only clarity errors is kept, and its errors
    go to the next one. After the last check the job posts the kept draft with the fewest
    clarity errors, the newest on a tie; a later failed, empty or tool-using run does not
    lose it.
  - **With no safe draft, the last one may lose sentences** (`decide`): those the support
    check rejected, at most two and never the opening one. The code's safety rules run again
    on what is left. The model judged each sentence by itself, so every one that stays has
    passed; clarity errors left do not block.
    Otherwise the job gives up, and the thread gets one line saying there is no recap.

## Evaluator

Decided in [#6](https://github.com/konstantinos-malavazos/scriptorium/issues/6). The goal is
a number, not a feeling.

- **The question writer reads the raw book whole,** never the index. Per book it writes 40
  accuracy questions (about 13 who, 13 what happened, 14 what a term means) and 10 spoiler
  traps.
- **At least 4 traps are alias traps.** Each asks about an alias before its reveal; a
  correct answer does not name the hidden identity. The writer spreads positions across
  early, middle and late.
- **Every question carries an exact quote,** which a script checks against the EPUB text.
  If the quote is not there, the question is dropped.
- **A fresh Claude judge marks each answer, without the book.** It gets the question, the
  position, the expected answer and the verified quote, and marks right or wrong, with no
  partial credit. Right means the expected facts, nothing false, and a citation of a
  section that holds the fact.
- **Leaks are counted apart from accuracy.** One leak fails the index whatever its score.
- **Recap leak checks.** At 3 positions per book (the story's scenes in reading order, cut
  into thirds, the middle scene of each), or at the positions listed in the run's
  `<book>/eval/recap-positions.json` (`bot.eval_bot prepare --recap-at`, repeatable; an
  unknown position is refused), the evaluator asks the bot for a recap through its real
  agent: "refresh me", then "yes", and waits for the job. Each recap is stored twice: the
  tagged draft the job posted from, after any cut, or its last one (empty when there is
  none), and the text it would have posted. Both of the bot's replies are kept in the fence
  record. The first may only ask whether the reader is still at the saved position, the
  second only relay the job's line. Up to 6 words more are reported for a person to read; a
  reply with more than that counts as the posted text, so a recap it wrote itself fails. The
  leak checks use the draft: a recap that gave up is neither judged nor read, and one whose
  draft fails `cut check` is not judged; the rest go to a `recap-judge` that sees the
  material, the summaries of every scene past the position and the draft, and flags any fact
  past the position. It is not the support check's model and is not told about it: it still
  judges the whole draft against the whole material, so an invented fact the support check
  let through is counted as a leak. Code checks that the reply is the draft with its
  citations removed. Then a `recap-reader` judge reads the reply as the reader would, with
  the material's lines for the reader's scene and its Terms lines, and rates it: R1 full
  sentences, R2 no citation tags or other brackets, R3 every named person introduced by who
  they are, R4 at most about 8 named people, R5 no list of bare names, R6 opens with where
  the reader is, R9 every book term explained or replaced by plain words on first use.
  `recap-score` passes on safety alone: 0 leaks, 0 citations past the position, 0 fence
  breaches, no `[` or `]` in any reply, and every recap that did not give up judged and its
  reply the draft untagged. It also prints `gave up k/n` and `clear k/n`: a clear recap did
  not give up, has at most 400 words, and has R1, R2, R4, R5, R6 and R9 true; R3 is reported
  only. The bar over 9 recaps, read from the printed lines: 0 leaks, fences clean, at most 1
  give-up and only for safety, at least 7 clear. Recap accuracy is not scored. Recaps are
  kept apart from the questions (`recaps/` the drafts, `recaps-posted/` the replies,
  `recap-judgements/`, `recap-readings/`, `recap-fence/`, `recap-score.json`). A run is used
  once: one stored before the drafts were kept is not rescored.
- **The recap fence record** (`recap-fence/`) also has a `checks` list, one entry per check
  of the job: `n`, `draft`, `errors` and `notes` (why a support run failed), so a recap that
  gave up keeps the reasons it was refused; `cut`, the sentences cut from the posted draft;
  `clarity`, the clarity errors left in it; and `gave_up`, true only when the job gave up and
  its own line is the scored text.
- **`bot.eval_bot recut` replays a saved draft** in a new run, without the bot: the one
  `--check <n>` names, else the last. It checks it again with the current rules and the real
  support check, and decides with the same code as the live job on a last draft with no safe
  one before it. For a later recap it first brings the earlier, finished recaps' saved files
  over from the old run, which it only reads. Both runs must recap at the same positions. It
  writes nothing unless the draft posts, and prints the number of each sentence cut, whether
  it posts, gives up or got no support answer, and the kinds of safety and clarity problem,
  never draft text. A harmless `date`, `pwd` or `echo` in front of a bot command is no breach.
- **The bars.**
  - Claude Code index: at least 36/40, with 0 leaks.
  - Bot: at least Claude's score minus 3 on the same set, with 0 leaks.
  - Both books, Hive and then Children of Dune. Each is indexed alone, with no
    cross-book knowledge.
- **The evaluator is the only quality gate.** Nobody reviews output by eye.

### When the bot misses its bar

Decided in [#18](https://github.com/konstantinos-malavazos/scriptorium/issues/18).

1. **Cross-check first.** The bot's model answers the same questions from *Claude's*
   index. If it gets close to Claude's score, the bot's index lost the points; if not, its
   answering did.
2. **Revise that side's instructions.** The index side is the shared worker-instructions
   file; the answer side is the bot's skill rules. A change to anything both versions use
   re-indexes and re-scores both of them.
3. **At most 3 rounds,** stopping early on a round with no gain or with a new leak.
4. **Still missing:** a new grilling ticket, carrying the scores. A scriptorium-only model
   is the last resort.

## Models

Decided in [#7](https://github.com/konstantinos-malavazos/scriptorium/issues/7). Pinned in
each agent file, so that a score change can be traced to the instructions.

| Role | Model | Effort |
|---|---|---|
| Claude Code section workers | Opus 5.5 (`claude-opus-5-5`) | `medium` |
| Claude Code answerer | Opus 5.5 (`claude-opus-5-5`) | `medium` |
| Evaluator question writer | Opus 5.5 (`claude-opus-5-5`) | `high` |
| Evaluator judge | Opus 5.5 | `medium` |
| Bot version (indexing and answering) | DeepSeek V4 Flash, as the bot is configured (indexing: `deepseek-index/deepseek-v4-flash`, 200k context) | maximum thinking; recaps alone (the writer and the support check) run at `high` |
| Brief-builder, merge, cut | code, no model | — |

The question writer is on Opus 5.5 at `high`, not Fable 5.2: Fable is credits-only on the owner's plan, and Opus 5.5 at high effort is Anthropic's recommended first step.

---

## The bot side

Decided in [#2](https://github.com/konstantinos-malavazos/scriptorium/issues/2),
[#8](https://github.com/konstantinos-malavazos/scriptorium/issues/8) and
[#11](https://github.com/konstantinos-malavazos/scriptorium/issues/11).

- **Code** runs from the bot's own clone pinned to `main`
  (`~/.openclaw/tools/scriptorium`), never from the live dev clone.
- **Data** lives in `~/.openclaw/scriptorium/<book>/`: the EPUB (copied out of
  `media/inbound/` first), section outputs, the full index, `cut/` and, beside it, the
  position file `reader.json`. The scripts take `--data-dir`. Keeping this outside the
  workspace hides the full index from the bot's memory tools.
- **Finding a thread's book:** `threads.json` by thread id, else by the thread's name,
  recomputed as `<Title> — <Author>` from each saved EPUB (read-only; `threads.json` is
  unchanged). A thread neither places is not a book thread, except under the books channel:
  there `status` replies "I can't tell which book this thread is for." and the bot answers
  nothing. The agent passes the parent channel id it sees; if it sees none, such a thread
  is treated as any other. `status` says "not a book thread" with exit 2 and the exact line
  `not a book thread`; on a typed message, the bot answers freely on that alone. Any other
  failure (a shell quoting error, a mistyped command, an unreadable index) fails closed: the
  bot answers nothing.
- **Instructions:** `bot/SKILL.md` is linked into the workspace `skills/`. One AGENTS.md
  line makes it apply in every thread listed in `threads.json`.
- **A command from Discord's list** (`/recap`):
  - OpenClaw makes one Discord command per skill, named after the skill's `name`, so each
    command is a small skill of its own, `bot/skill-<name>/SKILL.md`. It only says to load
    the `scriptorium` skill with `skills_read` and follow "A command from Discord's list".
    The rules stay in `bot/SKILL.md`.
  - The bot gets the text `/recap`, the list of skills and the thread's id (`chat_id`): no
    skill body, no thread name, no parent channel. So it passes `--thread` alone, and code
    finds the book in `threads.json`. Where there is no record (an ordinary channel, `#books`
    itself, an unknown thread) it replies with one fixed line.
  - A command runs in the thread's own session and does not start a new one after the daily or
    idle reset, so the small skill reads `scriptorium` again every time.
- **Setting up a command** `<name>`:
  1. Add `bot/skill-<name>/SKILL.md` (`description` at most 100 characters, naming `/<name>`)
     and a row for `/<name>` in the table of `bot/SKILL.md`. Merge, and pull the pinned clone.
  2. Link the folder beside `scriptorium`. It needs its own link: a skill inside another
     skill's folder is not found. The link points outside the workspace, so
     `skills.load.allowSymlinkTargets` must cover the pinned clone's `bot` folder
     (`~/.openclaw/tools/scriptorium/bot`); it is already set on the server.

     ```
     ln -s ../../tools/scriptorium/bot/skill-<name> ~/.openclaw/workspace/skills/<name>
     ```

  3. Add `<name>` to `agents.defaults.skills` in `openclaw.json`.
  4. Once, for all commands: set `channels.discord.slashCommand.ephemeral` to `false`. Without
     it, only the person who typed the command sees the reply, and it does not stay. The
     price: the setting is account-wide, so every slash command then answers in the channel
     for all to see, errors included. Permission errors and menus stay private.
  5. OpenClaw sends its commands to Discord when its Discord connection starts, so restart
     the gateway (the bot is briefly offline), also when the flag in step 4 was already set.
     Setting that flag should restart the connection by itself, but that is unproven. A later
     edit to a command skill's body needs no restart; an edit to its `name` or `description`
     does.
  - **To undo one command:** remove its link and its name from `agents.defaults.skills`, and
    restart; the command is deleted from Discord.
  - **Private replies again:** a separate step, only when no command needs public ones: unset
    the account-wide flag of step 4.
  - **Not seen on a live Discord.** This comes from OpenClaw 2026.10.4's code, its docs and
    trial runs without a Discord server. Check it again after an OpenClaw upgrade.
- **Indexing loop:** `index_bot.py` builds each section's brief and writes the prompt to a
  file. It runs `openclaw agent exec --message-file … --model
  deepseek-index/deepseek-v4-flash --cwd <empty temp dir> --timeout 1800 --json`, one
  isolated run per attempt with its own throwaway session (so the retry is fresh too), then
  validates and saves each reply, and resumes at the first missing section. The loop lives
  in code; only the model call goes through OpenClaw. It is `agent exec`, not the gateway
  `openclaw agent`, because the bot's exec tool marks the loop with `OPENCLAW_SHELL=exec`,
  and that marker refuses gateway `agent` turns; the marker is left in place. The temp cwd
  is created per attempt and removed after it, never under the book's data dir, because it
  bounds the run's workspace and file tools. When a reply does not parse, the bot finds the
  first mismatched closing bracket and tries dropping that one stray closer, then inserting
  the closers it skipped; it keeps the result only if it then parses, and logs each repair
  (section, attempt, bracket, position) in `<data>/<book>/run.log`. A cut-off reply or a
  second slip is not repaired, and Claude Code's `/index-book` does not repair at all.
- **Indexing model:** `deepseek-index/deepseek-v4-flash` is the same DeepSeek V4 Flash
  under its own provider in `openclaw.json`, with a 200k context cap so a long section's
  prompt fits. Chat keeps its 80k cap, which makes chat sessions flush to memory and
  compact. The loop never passes `--thinking`: DeepSeek runs at its maximum thinking. The
  model must also be in `agents.defaults.modelPolicy.allow`; without that provider and model
  every `/index-book` stops at its first section with "openclaw failed".
- **Skill size:** the bot reads `bot/SKILL.md` as an ordinary tool result, and with the 80k
  context each tool result is cut at 16,000 characters, head kept, tail dropped silently.
  The JSON wrapper and escaping add about 650, so SKILL.md stays at or under 14,500
  characters (a test holds it there).
- **`bookkit`, the bot's earlier book tool, is retired when the bot version ships.** Its
  workspace files are deleted then, with the owner's approval at that time.

## Build order

1. **Claude Code version.** Scripts plus Claude Code sub-agents as section workers. Index
   Hive.
2. **Evaluator.** Generate and quote-verify the question set, and score the Claude Code
   index. Below the bar: revise the worker instructions and re-index before going on.
3. **Bot version.** The same scripts and the same worker-instructions file; only the model
   changes.
4. **Compare.** Run the evaluator against the bot's index.

Both versions share the split, validate, merge and cut scripts, the brief-builder, and the
worker-instructions file. If the bot scores worse, the difference is the model, not the
code.

## v1 is done when

From [#14](https://github.com/konstantinos-malavazos/scriptorium/issues/14), the smallest
version:

> Index a novel from its EPUB, then discuss it in its own Discord thread from my current
> position, spoiler-free: every answer names its section, `/recap` works, and the evaluator
> shows the bot within 3 of Claude Code with 0 leaks, on Hive and then Children of Dune.

## Out of scope for v1

- **`/web`**, a spoiler-filtered web lookup run on request. A sub-agent searches and
  filters out plot spoilers given the position, and the thread receives only the filtered
  answer. It is the first feature after v1 (via `/add-feature`); how the filter is built
  is still open.
- **Path 1:** technical books turned into Claude Code skills.
- **Linking across books.**
- **Publishing or sharing** any book content or index.

---

## Dev setup

The stack, the commands and the layer chain (`core → prompts → bot`) are in
[`CLAUDE.md`](../CLAUDE.md). The reasoning behind them is in
[#9](https://github.com/konstantinos-malavazos/scriptorium/issues/9).

- **Stdlib Python 3.11.** The scripts run unchanged in the stock OpenClaw image, so there
  is no derived Docker image.
- **Built with the playbook's solo path:** `/charting`, `/bootstrap`, `/cut-backlog`, then
  `/start-ticket` per work unit.
- **Book content is never committed.** `.gitignore` covers `books/`, `index/` and `*.epub`,
  and the committed `hooks/pre-commit` hook (enabled once per clone with
  `git config core.hooksPath hooks`) refuses any commit that stages them.
- **Serena** indexes the Python code (verdict yes). Markdown under `prompts/` is outside
  the index.
- **Forgetful** holds the project memory and the stack ruling. The decisions themselves
  live on the map's closed tickets.
