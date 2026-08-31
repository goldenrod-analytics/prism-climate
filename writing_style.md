# Writing style

How we want prose written in this project — documentation, design specs, review
comments, PR descriptions, commit messages, and anything else a person reads. The aim is
text that is easy to read the first time, prompts fewer clarifying questions, and needs
less editing before it is committed.

This applies to Claude's writing and to ours. It is a living document; add components as
conventions surface.

---

## Plain language over jargon

Write so a reader coming to the text cold — a teammate, or the original author a year
later — understands it without decoding. **Do not assume a term is "known" just because it
appeared in a document we wrote.** The author will not remember it in a week either, and a
reader who was not in the conversation never had it.

Guidelines:

- **Say what a named thing *does*, not just its name.** When you reference a rule, a field,
  a mechanism, or a mode, explain it in the same sentence. Don't make the reader hold an
  undefined label and hope it's explained later.
- **Prefer the plain word to the insider one** when they mean the same thing. Don't make
  the reader translate.
- **One idea per sentence.** Most re-reads and clarifying questions come from a single
  sentence that stacked three concepts into one clause. Break it up.
- **Expand a coined phrase or acronym the first time it appears — even our own.** Give the
  meaning, then the shorthand in parentheses if you'll reuse it.
- **Define a term where it's used, not elsewhere.** A reader should not have to hunt for a
  glossary or scroll to another section.
- **Cross-references count as names too.** "See §5" or "this is what F4 is for" makes the
  reader look something up before your sentence resolves. Say what lives there: "the section
  on the cache mechanism (§5)." The number is a locator, not the thing's identity.
- **Terseness is fine only for vocabulary the reader definitely already holds** — not
  merely because we defined it once. When unsure, expand. A few extra words now is a good
  trade against a clarifying question later.

Being clear usually makes the text a little longer. That is the correct trade. Length is
not the cost to minimize; re-reads and back-and-forth are.

### Example (from an actual review edit)

**Too terse:**

> Projected slices excluded from the suppression guardrail (§2) — projected ≠ imputed, and
> counting future climatology days would suppress spuriously.

**Plainer:**

> Future ("projected") days don't count toward the data-quality alarm that suppresses
> alerts (§2). That alarm is for too many *failed* weather fetches; projected days are
> normal forecast placeholders, so counting them would trip it every night.

The plainer version spells out what the "suppression guardrail" is instead of naming it,
splits the compressed clause into two sentences, and drops the `≠` shorthand. It's longer,
and it's the one a reader understands the first time — and still will a year from now.

---

## Avoid long noun strings

A noun string (or noun stack) is a chain of nouns piled up as modifiers — like
"shifted-prediction-notify question." The reader has to work out which noun modifies which
before the phrase resolves. Unpacking the chain into a short phrase built around a
preposition or a verb reads far more easily, even when it takes more words.

- **When three or more nouns stack up as modifiers, unpack them** — reach for "of," "for,"
  "when," or a verb to show how they relate.

### Examples from real reviews

Each is longer than the stack it replaces, and each reads more easily. Add to this list as
more surface in review.

1. **A question stacked in front of a noun** — unpack it into an actual question with a verb.

   > **Noun stack:** the shifted-prediction-notify question
   >
   > **Unpacked:** the question of how to notify when a prediction shifts

2. **A condition and its outcome both crammed ahead of the noun** — lead with the condition
   ("when … is refused"), then ask the plain question.

   > **Noun stack:** what HTTP status/body a refused second-same-file download returns
   >
   > **Unpacked:** When a second download of the same file is refused, what HTTP status/body
   > is returned?

   "refused second-same-file download" forces the reader to resolve four modifiers before the
   noun lands — it's a *download*, of the *same file*, for the *second* time, that was
   *refused*. Naming the condition first means nothing has to be held in suspense.

---

## Metaphor comes after the plain statement, never instead of it

Words like *load-bearing*, *blast radius*, or *the primary interface* are pictures standing
in for a plain fact. They read well **once the reader already holds the fact** — and read as
fog before that. State the fact first, then reach for the metaphor if it adds something.

- **Plain first, picture second.** "The mechanism the cloud job actually depends on" — *then*
  "it's the load-bearing wall here," if you want the image at all. A reader who doesn't share
  the picture is left holding nothing.
- **A metaphor is never the only version of a claim.** If deleting the figure of speech would
  leave the sentence meaningless, the sentence never made its point in plain words to begin
  with.

---

## Prefer active voice

*(Stub — replace this with a real before/after example when one comes up.)*

Prefer active voice: name who does the action, rather than leaving it implied. Passive voice
is fine when the actor is genuinely unknown or beside the point, but it should be the
exception, not the default.
