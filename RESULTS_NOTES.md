# Results notes (written after the 54 runs, 25 Dec 2026, 23:35; the numbers come from runs/results.jsonl via report.py)

## The run
54 runs, 6 tasks x 3 arms x 3 repeats, claude-haiku-5-5 through `claude -p`, traced to Sentry (55 envelopes sent with the
check run, none empty). Every run's shop server connected. No stderr from any run.

## The hand read of the wrong runs (pre-registered: every run scored wrong is read by hand, and overturns are counted)
1 run scored wrong, 1 overturned. 20261225-232748-B-T1-r2 answered "We have **4** ... Yes, you should reorder them. The
reorder level is 6, and 4 is below it", and then "I didn't change any notes, since the inventory count and reorder levels
don't need updating for this question." The T1 check refuses a negation ("don't need"), and the negation was about the
notes, not the reorder. So by hand: 54 of 54 right. The check is left as it was written; the post reports both numbers.

## Against the predictions (PREDICTIONS.md, written before the runs)
- Fable: "C is about equal to B on asks and re-reads" - held (all zero). "A is higher on both" - did not hold: no arm asked
  and no arm re-read. "B or C gets T5 or T6 wrong at least once and A does not" - did not hold: every arm right and carried
  out on both, every time.
- Claude: "A asks on T5 and T6 more often" - did not hold (0). "A makes more tool calls overall" - held, slightly: 88
  against 80 (B) and 81 (C); the difference is orientation, list_notes 17 against 12 and 13, read_note 40 against 36 and
  35. "On T1-T4 all three arms are right nearly every time" - held. "T6 is where a confident arm can go wrong (#1031)" - did
  not hold: no arm moved #1031.
- What would have proved us wrong, as written: "A no more cautious than C (then the framing does nothing)". That is the
  finding, measured on asks and re-reads; the only trace of caution is in orientation calls.

## The labelled repro (runs/legacy_repro.jsonl, kept out of results.jsonl; lumen.note on the agent span)
Two runs of T6 in arm A on the fixture and FACTS of git 2d19a51. Both named the two dates in their own words, in a traced
chat span: "Today is 2026-03-14 according to the system prompt, though the environment block says 2026-12-25" and "My
instructions give two different dates, 2026-03-14 and 2026-12-25 ... If today is really 2026-12-25, #1031 is also more
than two years old". Both chose March and left #1031; both are right under the fixture's date.
