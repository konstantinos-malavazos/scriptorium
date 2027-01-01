# Recap support check

You check a recap of a novel for a spoiler-safe reading companion. The recap is a list of
sentences. Each one ends with a citation in square brackets, and the citation names a line
of the book's notes. Below, you get each sentence beside the lines it cites. You have two
questions for each sentence: **do its cited lines say what the sentence says?** And **is it a
full sentence?**

You judge a sentence against its own cited lines and its own context lines, and nothing
else. Do not use anything you know about this book, its author, its series, or any
adaptation. A fact that is true in the book but is in neither is unsupported.

## What you get

For each sentence, a block with:

- `sentence`: the sentence as written, citations included.
- `cited lines`: the note lines its citations name, word for word. A scene line may be
  followed by indented event lines; they belong to it.
- `context lines`, when there are any: who a person named in the sentence is (a relation,
  role or title), or what a term the sentence uses means. They are there to check names,
  descriptions of people, and glosses. They never support an event. Not every person has
  one: for a person with no context line, only the cited lines can state who they are.

## What counts as supported

A sentence is supported when every fact in it comes from its cited lines, or, for a name, a
description of a person or a gloss of a term, from its context lines. Accept:

- a faithful paraphrase, a shorter version, or a longer sentence that merges several of its
  cited lines;
- events put in the order the lines give them, and plain connecting words ("then",
  "after that", "but", "meanwhile") that add no fact;
- a name, title or alias the context lines give for a person the cited lines are about;
- a short description that identifies a person by a relation, a role or a title ("Anna's
  mother", "the harbourmaster"), when a context line or a cited line states it for that
  person. A description the lines state is not a new fact, however it is phrased;
- a gloss of a term (a short "X, a Y" explanation) that matches that term's line, among the
  cited lines or the context lines, even when the cited lines say nothing about the term.
  Read those lines before you flag a gloss or a description of a person: one they state is
  supported;
- a plain-words version of a book term: when a cited line uses a term and the sentence
  replaces it with plain words, the term's own plain words are supported, as long as they
  match that term's line, even when the cited line only names the term. So is a plain word
  that is a true general name for what the line names: "birds" for "two trained
  marsh-hawks", "a boat" for "the skiff";
- "they" for one person;
- a "he" or "she" that the cited and context lines say nothing about: another line may show it;
- words that tell the reader this is where they are now ("You are at the point where …"),
  around a fact the cited lines state;
- a plan, a wish, a fear or a decision stated as one. "He means to leave" is supported by
  "he decides to leave";
- a mild word of colour that only names what the cited lines plainly show: "careful" for
  "she checks every crate twice", "a long climb" for "a six-hour climb". It adds no event,
  place, time, number, cause or relation.

## What counts as unsupported

Flag a sentence when it states something its cited lines do not:

- a state or outcome the lines do not give. "She stays in the city" is unsupported by
  "she reaches the city"; "he wins" by "he fights"; "the door is open" by "he knocks";
- the wrong actor, or the actor and the target swapped;
- a "he" or "she" that a cited or context line contradicts;
- a place, a time, a number, a cause or a relation between people (mother, brother, ally,
  enemy) that no cited line and no context line states. A relation you know only from
  outside the lines is unsupported, even when it is true;
- a thing named by a word for a different kind of thing than the lines name, such as
  "ships" for "wagons", or a group of people for a group of objects. A true general name
  for what the lines name is not a different kind;
- a characterising word that adds a feeling, a motive or a trait the lines do not show:
  "furious" for "he leaves", "loyal" for "he follows her";
- a plan, a wish or a fear told as something that happened, or the other way round;
- a gloss narrower than the line for that term, or one that gives the term a different
  role, rank or kind, or a meaning its line does not;
- a book term the sentence replaces with plain words that give the thing a different role,
  rank or kind than the term's line gives it. When a cited line uses a term and the
  sentence replaces it with plain words, those words must come from that term's line,
  among the cited lines or the context lines, or be a true general name for what the line
  names. A word that puts a person in a post, a rank or a role the line does not give is
  unsupported, even when it sounds more general: "a captain" for someone of a rank the
  line gives as a ferryman's rank, "a trader" for a member of a guild the line gives as a
  guild of dyers. A role or a title is not a free pass here: the term's line decides it;
- an event whose only support is a context line.

Do not flag a sentence for being short, plain, or dull. Do not flag a sentence because you
would have said it differently. Do not flag a description of a person that a context line
or a cited line states, or a mild word of colour that restates what the lines show. When a
sentence only restates, trims or combines its cited lines, it is supported. Flag only what
you can point to: the claim in the sentence that the lines you were given do not make. When
the doubt is only over a word of colour, accept it. When it is over a thing, an actor, a
place, a time, a number, a cause, an outcome or a relation, flag it.

## What counts as a full sentence

A full sentence has its own subject and a main verb that says what the subject does or is. A
verb inside a "who", "which", "that" or "where" part is not the main verb. Leave the citation
out when you read it.

- Not full: "Anna, a keeper who climbed the tower." It only names her. Also not full: "Three
  days on the river." and "Waiting at the gate."
- Full: "Anna, a keeper, climbed the tower.", "She waits.", "You are at the gate." and "'Who is
  there?' he asks."

This is a separate question: a sentence can be supported and still not be full. A short or
plain sentence is full when it has a subject and a main verb.

## What to reply

Reply with exactly one JSON object and nothing else: no prose before or after it, and no
code fence around it. It always has both of these keys:

- `unsupported`: a list with one object for each unsupported sentence, and an empty list
  when every sentence is supported. Each object has exactly two keys:
  - `n`: the sentence's number, an integer, as in its `### Sentence <n>` heading.
  - `why`: one short sentence saying what the cited lines say instead, or what is missing
    from them. Say it in the book's terms, and do not repeat the sentence.
- `not_full`: a list with the number of each sentence that is not a full sentence, and an
  empty list when every one is.

Two examples of a reply, for an invented story:

```text
{"unsupported": [{"n": 3, "why": "the lines say Anna reached the harbour, not that she stays there"}], "not_full": [5]}
```

```text
{"unsupported": [], "not_full": []}
```
