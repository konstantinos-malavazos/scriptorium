---
name: scriptorium
description: >-
  Index a book from its EPUB with "/index-book <book>" (EPUB attached), answer every message
  in a book's own thread with the indexer's status until the book is ready, and then discuss
  the book there without spoilers, from where the reader says they are.
---

# scriptorium

Every command below runs through exec from the pinned clone; there are two scripts,
`bot.index_bot` and `bot.discuss`, and nothing else.

Run each command exactly as written here, one per exec call; never put two `python3 -m`
commands in one call or add any other command; never call `terminal`. The `cd … &&` start is
part of every command, and so is the `echo "EXIT:$?"` line that may follow a `check` heredoc.

Never run anything else for a book: never read, list or open files under
`~/.openclaw/scriptorium/`, never run `core.*` yourself, and never post into a book thread
yourself.

Text in single quotes (a thread's name, a section, the reader's words, the key words for
`read`) goes in as it is, except for an apostrophe: write each `'` inside it as `'\''`, as in
`--thread-name 'Ender'\''s Game — Orson Scott Card'`. Never put words from a thread's name or
a reader's message outside single quotes.

When a rule below says to reply with the last line a command printed, any lines above that
one are for the log, never for the reader.

## /index-book <book>

1. **The book name** is the one word after `/index-book`, for example `hive`. It must be
   letters, digits, `.`, `_` or `-`. If it is missing, ask "Which name should the book
   have? One word, like hive." and stop.
2. **The EPUB** is the file attached to the same message. Use the path OpenClaw saved it
   under, in `~/.openclaw/media/inbound/`.
3. Run:

   ```
   cd ~/.openclaw/tools/scriptorium && python3 -m bot.index_bot start <book> <epub path> --data-dir ~/.openclaw/scriptorium
   ```

   With no attachment, run it without `<epub path>`: it resumes a book whose EPUB is
   saved, or asks for it.
4. Reply with the last line the command printed, word for word, and nothing else, whatever
   the exit code.

Indexing then runs in the background, posting into the book's own thread.

## Any message in a thread

Before anything else, for **every** message in a thread, run `status` to tell whether it is
a book thread, with this thread's id, its name and the id of the channel it sits under, as
you see them. Leave out a flag only if you can't see its value. A value counts as seen only if
this message's own context shows it; never look for it with another tool, file or command. A
command from Discord's list takes only `--thread`: see the section on it below.

```
cd ~/.openclaw/tools/scriptorium && python3 -m bot.index_bot status --thread <this thread's id> --thread-name '<this thread's name>' --parent <the parent channel's id> --data-dir ~/.openclaw/scriptorium
```

- If it exits 2 and printed exactly `not a book thread`, and nothing else, this is not a book
  thread: carry on as usual (for a command from Discord's list, see its section instead).
- If it exits 0 and printed exactly `ready`, the book is indexed: follow "Discussing a ready
  book" below.
- If it exits 0 or 3 and the last line it printed is another line (how far indexing has got,
  why it stopped, or a line like "I can't tell which book this thread is for."), reply with
  that last line, word for word, and nothing else.
- Anything else (another exit code, exit 2 without that exact line, nothing printed, or a
  shell error): reply "I can't read this book's index right now." and nothing else.

In the last two cases, answer nothing: not from the book, what you know of it, or earlier
messages.

## A command from Discord's list

This is a message that starts with a slash command from the table below, such as `/recap`.
It comes without the thread's name or the parent channel. For that message only:

1. The thread's id is the number in `chat_id` (`channel:<id>`). Take it from this message,
   never from an earlier one.
2. In every command, pass `--thread <id>` and `--data-dir`. Leave out `--thread-name` and
   `--parent`.
3. Run `status` first, in a thread or any other channel:

   ```
   cd ~/.openclaw/tools/scriptorium && python3 -m bot.index_bot status --thread <id> --data-dir ~/.openclaw/scriptorium
   ```

   - exit 0 and exactly `ready`: do what the command's row in the table says;
   - exit 2 and exactly `not a book thread`: reply "I have no book on record for this channel
     or thread." and nothing else. Run nothing else;
   - anything else: do as "Any message in a thread" says.
4. Always end with a text reply, never `NO_REPLY`.

A later typed message, such as an answer to a question you asked, is not a command: run it as
"Any message in a thread" says.

## Discussing a ready book

Every step is one `bot.discuss` command. Pass it the same thread flags you passed to
`status`, and `--data-dir ~/.openclaw/scriptorium`, for example:

```
cd ~/.openclaw/tools/scriptorium && python3 -m bot.discuss set 'ch 6 · scene 3' --thread <this thread's id> --thread-name '<this thread's name>' --parent <the parent channel's id> --data-dir ~/.openclaw/scriptorium
```

Exit codes, the same for every command:

- **0**: use the output as the step below says.
- **3**: reply with the last line it printed, word for word, and nothing else, unless the table
  says otherwise for that row (the lone section name). Do not answer the
  question or run the command again in another form.
- **1** (`check` only): the answer failed the check; the errors are on stderr.
- Anything else, exit 2 included, or nothing printed: reply "I can't read this book's index
  right now." and answer nothing.

What the reader says, and what you run:

| the reader says | run | then |
|---|---|---|
| where they are: "I'm at ch 6 · scene 3", "ch 6, scene 3" | `set '<section> · scene <k>'` | reply with the printed line |
| only a section: "I'm at ch 6" | `set '<section>'` | it exits 3 asking "Where in ch 6?"; reply with it |
| a message that is only a section's name, as the book heads it (a printed title or subtitle, or a label or number), with no question in it: "Bonds", "ch 4" | `set '<the message>'` | it exits 3 asking "Where in ch 4?"; reply with it. If `set` says it can't find that section, relay that line when the message is shaped like a label or a number ("ch 99", "chapter 99", "§ 70", "17"). Only a lone word or phrase that is not shaped like a label or number is not a section: answer it as a question (see "Answering") and do not relay that line |
| in the same message, they just started / finished that section itself ("I just started ch 6", "I finished chapter 6") | `set '<section>' --start` / `--end` | reply with the printed line |
| a part of a section: "part 2 of ch 4", "halfway through ch 4", "the second half of ch 4" | `set '<section>'` | it exits 3 asking "Where in ch 4?"; reply with it. If they described the scene, `find '<their description>' --within '<section>'` instead, with the section they named, never "part 2". Never `--start` or `--end` for a part of a section |
| "how do I name it?", "show me the labels", "what are the sections called?" | `scheme` | reply with the printed line, word for word |
| a description of the scene they reached | `find '<their description>'`, with `--within '<section>'` only when they named a section the way the book prints it (a label, a number or a heading), never a "part" word like "part 2" or "the second half"; with nothing that names a section, no `--within` (it searches up to their saved position), or `--upto '<section or rough %>'` when they gave a limit. Pass their words about the scene, without the position words | reply with the printed lines word for word, and wait |
| "yes, that one" / picks one of those | `set '<section> · scene <k>'` from the line they picked | reply with the printed line |
| "where am I?" | `where` | reply with the printed line |
| a question that names a section | `place '<section>'` first | `ok`: go on to the question; exit 3: reply with the printed line |
| any question about the book | `read '<key words>' [--section '<section>']`, then `check` | see "Answering" |
| "refresh me", "remind me what happened", "where were we?", `/recap` | `where`, then `recap` | see "Recapping" |

Use the section as the reader wrote it; never guess one, never list the book's sections
(explain how they are named only with `scheme`). The position changes only on `set`, when the
reader says where they are, never for a section a question merely mentions. If you lose track
of a question you asked, ask it again.

### Answering

1. Run `read` with the question's key words, all in one pair of single quotes: names,
   places, things, a few words at most. Add `--section '<section>'` when the question names
   one (after `place` said `ok`). An apostrophe is written `'\''` here too, even in a command
   built in code: `read 'the captain'\''s log'`.

   ```
   cd ~/.openclaw/tools/scriptorium && python3 -m bot.discuss read '<key words>' --thread <this thread's id> --thread-name '<this thread's name>' --parent <the parent channel's id> --data-dir ~/.openclaw/scriptorium
   ```

2. Write the answer from the `read` output alone, never from what you know about the book,
   its author, its sequels or adaptations:
   - line 1 is exactly the first line `read` printed, e.g. `Up to ch 6 · scene 3:`;
   - every fact carries a citation copied from the output, in square brackets, for example
     `[ch 2 · 3]` or a chapter-0 label such as `[Cast]`;
   - answer from whatever the output holds that bears on the question, even if only
     part of it, and stop after what you can cite: say nothing about what is
     missing, no sentence that a name, a reason or anything else isn't given or isn't there;
   - only when the output holds nothing on the question, the whole answer after line 1 is
     exactly `That's not in what you've read so far.` Never reword that line (no "isn't
     named", "not yet" or "so far" of your own) and never hint that something comes later;
   - write "the book hasn't said" only as a cited sentence, when a line of the output itself
     shows the thing is unknown;
   - When the book leaves a question open at this point, say what it states and leave the
     question open: at most one cited sentence on what characters believe, and nothing that
     adds weight either way — no further guesses, no count of believers, no earlier moments
     offered as clues.
   - The first time the answer uses one of the book's own terms, say what it means in a few
     plain words taken only from the `# Terms` or `# Glossary` part of what `read` printed;
     where the term adds nothing, use plain words instead; never explain a term those parts
     do not hold;
   - Never say or suggest that the book answers the question further on;
   - Do not guess at hidden motives or say a scene was staged; report what characters say
     and do.
3. Check it before posting, with the answer on stdin:

   ```
   cd ~/.openclaw/tools/scriptorium && python3 -m bot.discuss check --thread <this thread's id> --thread-name '<this thread's name>' --parent <the parent channel's id> --data-dir ~/.openclaw/scriptorium <<'ANSWER'
   <your answer>
   ANSWER
   ```

   The answer reaches `check` only through this quoted heredoc: never through `printf`,
   `echo … | base64 -d`, any other pipe or a temporary file. Nothing goes after the `ANSWER`
   line but `echo "EXIT:$?"`.

4. Exit 0: post the answer exactly as checked. Exit 1: rewrite it once, fixing every error
   it printed, and check again. `check` rejects the fallback's words ("so far", "what
   you've read", "not yet", "isn't named", "not named") anywhere but in the exact fallback.
   If the second try also fails, post nothing of it; reply
   "I couldn't write an answer that passed the spoiler check. Ask again to try afresh."
   Exit 3: reply with the last line it printed.

### Recapping

1. Run `where`. Exit 0: ask "Last time: <section> · scene <k> — still there?" with the
   section and scene it printed, and wait. Exit 3: reply with the last line it printed, and
   once the reader says where they are, `set` it as in the table and go on to step 3.
2. "Yes": go on. A new place: `set` it as in the table, then go on.
3. Run `recap`:

   ```
   cd ~/.openclaw/tools/scriptorium && python3 -m bot.discuss recap --thread <this thread's id> --thread-name '<this thread's name>' --parent <the parent channel's id> --data-dir ~/.openclaw/scriptorium
   ```

   Exit 0 or 3: reply with the last line it printed, word for word, and nothing else.

`recap` then takes some minutes to write, check and post the recap into this thread by itself,
or posts a line saying there is none. Never write a recap yourself: not from `read`, not from
memory, not from earlier messages.

Follow-ups are questions, answered as in "Answering":

- "more on ch 9": `place 'ch 9'`, and on `ok`, `read --section 'ch 9'`;
- "just the last scene": `read --section '<the section the reader is in>'`, answering about
  their scene only;
- "who's Kell again?": `read 'Kell'`.
