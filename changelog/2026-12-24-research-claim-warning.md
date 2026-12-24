# Research: a warning-only claim check (2026-12-24)

Branch `cc/research-claim-warning` from `1ba2b16`. **It did not pass its bars**: 7 wrong flags on 60 good
sentences, limit 6. Lyle approved it as an exception (decision #65). Tier 3. **Not to be merged until R18's
validation passes.** New model-facing text: S16 and S17 only, byte for byte as measured.

**What changed**
- `program/research/claims.py`: cuts a note into sentences, asks `gemma4:26b` about each citation, reads the
  label. It runs after the gate, on its own 300 s. No migration, dependency or config key.
- The run record gains `claim_check`: positions, labels and reasons, never text.
- `run`, `show`, `report` and `index` print "Check these sentences"; `index --night` adds counts. The report's
  model seconds include the check.
- Ctrl-C during the check now keeps the note. At any other step it still records a failed run.
- The client's "prompt may have been cut" warning is dropped for this step's calls only: page text would set it
  off on about half of them. Here a count at 95% of the window, at Ollama's cut-off value, or missing means
  not checked.
- Docs: the fetch fixes marked merged (`1ba2b16`); the checker measurement recorded.

**Tested**: 75 new tests (73 in `tests/test_research_claims.py`), stubs only. 57 mutations: 54 caught, two change
nothing, one was an unreachable guard, now tested. Outside the suite, on the three saved notes and with no model:
80 citations, 76 of them word for word the hand-made claims, as the prototype gave. A test found a fault the
prototype had too: a citation after a line's last full stop was cut from its sentence. Fixed.

**Limitations**: often wrong (12 of 19 flags on real sentences were right). The Summary usually cites nothing, so
it is never checked. Flagged claims enter memory unmarked. A sentence with a word straight after a marker is
listed as not checked. A kill still loses a note not yet stored.

**Follow-up**: the validation (R18), then the numbers in the printed caveat.
