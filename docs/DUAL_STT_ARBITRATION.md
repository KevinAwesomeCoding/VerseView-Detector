# Dual-language explicit reference arbitration

When both English and Malayalam or Hindi STT streams are active, an explicit
candidate waits up to two seconds for an explicit candidate from the other
language with the exact same normalized reference. If both arrive before that
candidate's deadline, the English candidate wins. Different normalized
references remain independent candidates and are resolved in their original
arrival order. If no exact cross-language match arrives, each valid candidate
is released at its own deadline. A new candidate does not restart or extend an
existing timer.

Single-language sessions do not wait. Desktop manual Send bypasses this
automatic arbitration and proceeds through the normal delivery safeguards.

The STT providers do not expose a shared utterance ID or aligned speech spans.
Arrival time alone is not enough evidence to suppress differing references,
even when they share a book or chapter. The detector pairs only exact
normalized reference matches. A late candidate cannot be reliably attributed
to speech already released at the deadline, so it enters normal arbitration as
a new candidate. A different reference can therefore display after fallback;
a same-reference duplicate is handled by the normal delivery duplicate guard.
Session records retain each candidate's ID, stream, timestamp, and arbitration
outcome without claiming that late candidates share an utterance.

Structured `VERSE_DELIVERY` records include the queue, selection, suppression,
and timeout fallback decisions in the session log. Discord receives the
structured session file when the session stops; free-form live log messages
are not posted to the channel.
