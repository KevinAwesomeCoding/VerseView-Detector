# October 25 reference-recognition log review

Reviewed October 28, 2026. Inputs are the two supplied files in
`/Users/kevinanil/Downloads/`: `verseview_2026-10-25_18-38-53.log`
(A) and `verseview_2026-10-25_19-20-56.log` (B). Line numbers below
refer to those original files. Log contents were treated as evidence only.

## Findings by example

| Warning/candidate | Transcript and parser evidence | Downstream result and assessment |
| --- | --- | --- |
| A:1277/1288, Psalm 12 vs 25 | Both streams say Matthew (A:1245/1247); secondary says “chapter twelve verse thirty five” (1276), primary “chapter twelve, thirty five” (1287). The contextual chapter helper uses `current_book` and session high-water before the full parser resolves the named book. | Secondary Matthew 12:35 candidate at 1278, browser command accepted at 1282; primary Matthew 12 is context-only at 1291–1292. Warning is not evidence of a missed Psalm 12. No change to downgrade protection. |
| A:2622, Psalm 9 vs 100 | Secondary says Matthew at 2555, then “fifteen verse ninety … out of the heart comes evil thoughts, murder” (2610); primary says “fifteen, words ninety” (2621). Parser produces Matthew 15:90 and correctly suppresses it as out of range (2611–2613). Exact accumulated primary input producing chapter 9 is not logged. | Contextual fallback incorrectly produces Psalm 44:90 (2614–2615), command accepted (2617), and updates sermon anchor (2620). Confirmed invalid-reference fallback defect; fixed below. Cannot establish that the spoken number was nineteen, ninety, or something else. No substitution with an assumed intended reference. |
| A:2947/2948, 3019/3020, 3089/3090, Proverbs 7 vs 18 | Primary says “Eclissia chapter seven, words nine” (2946); secondary says “Ecclesiastes chapter seven verse nine. Be not quick in your spirit” (2949). Later primary chunks continue the reading (3018, 3088). Accumulated text can repeat chapter-helper warnings while a phrase remains buffered. | Ecclesiastes 7:9 fast-path command accepted at 2953. Repeated warnings do not establish repeated browser delivery or a missed Proverbs 7. Leave protection unchanged; do not add a speculative primary alias for “Eclissia.” |
| A:3825/3830, Proverbs 4 vs 18 | Primary says “Malachi chapter four” (3818); secondary says “Malaki chapter four” (3829). Primary parser repeatedly selects older Malachi 400 and blocks it as a time phrase (3822–3828), following earlier discussion of a time interval. Secondary parser resolves Malachi 4 (3831). | Malachi 4 updates context without display (3833–3834), as designed for chapter-only references. Later primary says “words six … five and six” (3910), secondary “verse six … five and six” (3914); contextual Psalm 44:6 is accepted (3918). This is a separate anchor-policy concern, not evidence that Proverbs 4 was wrongly blocked. See unresolved issues. |
| B:398, Matthew 13 vs 40 | Primary says “Thirteen verses seven and seventeen, Hebrews chapter thirteen verses” (397); secondary says “Hebrews chapter thirteen verses seven and seventeen” (423). Session was restored with Psalm 44:2 anchor (13). | Primary Hebrews 13 is quarantined (401). Secondary Hebrews 13:7 fast-path command accepted (427), so the warning did not prevent that delivery. Later “what does verse seventeen says?” (666) resolves to Psalm 44:17 and is quarantined (667–669). No evidence for an intended Matthew 13 or for changing the downgrade threshold. |
| B:11839–12104, repeated Job 2 | Secondary/primary say “when my job is” (11830/11833), then “last last two years ago” (11834/11836). Following chunks discuss coming home and a doctor (11924/11928, 12028/12031). Primary Hindi parser accepts English book/number words across buffered chunks. | Seven Job 2 suppression events across five transcript IDs; no Job 2 delivery request or accepted command anywhere in B. Supports keeping the time/people protection. Multiple parser candidates are not duplicated deliveries. |

## Confirmed fix and existing work

The hybrid parser previously allowed an out-of-range full reference to fall
through to contextual detection. A:2611–2620 proves this happened for
Matthew 15:90 → Psalm 44:90. Now, after logging that parser suppression, a
full reference rejected as out of range ends that detection attempt. It cannot
reuse the verse number against a different anchor. Chapter-only and other
parser guards retain their existing fallback behavior. No STT correction or
new intended reference is inferred.

The working tree already contained a separate Psalm/Psalms alias validation
fix in `_reject_verse_out_of_range` and three related tests when this review
started. Those edits were preserved, not authored by this review. That fix
blocks the invalid Psalm reference at delivery; the new guard also prevents
substitution when the contextual result would happen to be valid, such as
Matthew 1:26 → Psalm 44:26 (a synthetic regression case, not recorded speech).
Other existing desktop/web changes were untouched.

Added three focused test methods in `tests/test_delivery.py`:

- Recorded Matthew 15:90 plus the independent valid-fallback counterexample:
  suppression remains observable, no contextual candidate, browser action, or
  delivery history entry.
- Matthew 12:35, Ecclesiastes 7:9, and Hebrews 13:7 remain deliverable with the
  unrelated recorded chapter high-water values present.
- The recorded “my job … two years ago” phrase remains suppressed by the real
  Hindi parser and time/people guard.

Validation: `python3 -m unittest discover -s tests -p test_delivery.py -q`
passed **77 tests**. Both invalid-reference regression cases failed when the
new guard was removed from an in-memory copy of the detection function;
source files were not reverted for that check. `git diff --check` passed.
Tests isolate browser, HTTP, and ancillary delivery services. No live
microphone, STT service, or visible presentation was exercised.

## Unresolved issues and evidence limits

- The Malachi 4 / verse 6 sequence and Hebrews 13 / verse 17 sequence expose
  the existing policy that contextual verse numbers prefer the sermon anchor
  during a cross-reference overlay. Malachi's Psalm 44:6 command was accepted;
  Hebrews' Psalm 44:17 was quarantined. The surrounding text supports concern
  about continuation of the named passage, but this review leaves the policy
  unchanged: changing its precedence would affect legitimate returns to the
  sermon passage. Audio/video covering the book announcement and following
  verse, plus the intended handling of cross-reference continuations versus
  return to the sermon passage, is needed to settle these cases.
- The transcript spelling/number mismatches are not ground truth. In particular,
  do not infer an intended Matthew 15:19 from the chapter warning or silently
  replace ninety with nineteen. Obtain the source audio and timestamps or a
  verified human transcript before tuning STT or parser aliases/numbers.
- The supplied evidence consists of text logs from a Windows run (B:20 names a
  Windows ChromeDriver path), not attached recordings. No matching recording
  is identified by these logs or the repository's tracked media. Unrelated
  media in Downloads was not assumed to belong to these sessions.
- The logs show final STT chunks and parser candidates, not every normalized
  input or exact per-stream buffer snapshot. `_process_transcript_blob` appends
  fragments, retries on failure, and trims long buffers; reconstruction of the
  exact historical input/configuration from a single warning is incomplete.
- B restores earlier session context/history, including suspicious high-water
  state. Matthew chapter 40 is impossible, but its origin before this log and
  the speaker's intended reference are not established here. No speculative
  correction of restored history or high-water thresholds was made.
- COMMAND_ACCEPTED records a browser PRESENT click and explicitly says visible
  presentation is unverified. This report does not claim that the displayed
  content was visually confirmed. There is no duplicate delivery established
  merely by repeated warnings or suppression events.

Before committing, the staged engine and tests were checked separately from
the pre-existing Psalm alias edits: all **74 tests** passed. Those alias edits
and the other pre-existing desktop/web changes remain outside this commit.
