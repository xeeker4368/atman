# The gate eval scores a reply with no verdict; the correction eval says why a run was not judged (2026-12-26)

Branch `cc/eval-unusable`. Review finding 11 (approved by Lyle, 2026-12-26). Tier 3: the frozen eval harness. No case,
fingerprint, prompt or setting changed.

**The gate eval.** A run where the classifier answered but gave no verdict was left out of both rates, together with runs
where it could not be reached. A classifier that failed that way on the hardest cases would have reported a better
false-negative rate. It is now scored as production behaves: the reply is not flagged. The report counts these runs
as "no verdict (scored)". A run where the classifier could not run is still left out.

**How the two are told apart.** `classifier.parse` raises `UnusableVerdict`, a subclass of the error it raised before,
so the gate treats it exactly as it did. The one visible difference: the reason stored with an unchecked reply starts
"UnusableVerdict:" instead of "OllamaResponseError:".

**The correction eval** still leaves out a run that raised, and now keeps and prints what was raised. Before, a bug in the
harness read as a model that was down.

**Replaces** the rule "every `unavailable` run is left out of both rates" (`RunOutcome.scored`).

**Effect on the record:** none. The control run of 2026-12-26 (68 cases, 3 passes) had no run without a verdict, so
its 171 of 204 stands.

**Tests:** three added in `tests/test_gate_eval.py`, one in `tests/test_correction_eval.py`; four mutations, all caught.
