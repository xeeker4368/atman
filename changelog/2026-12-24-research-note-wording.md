# Research: S6's new wording, and the claims the check held back (2026-12-24)

Branch `cc/research-note-wording` from `0956e68`. Tier 3. No model was run: neither change has been tried on a new
note. New model-facing text: S6 only, in the words Lyle approved on 2026-12-24.

**What changed**
- **S6** (`program/research/texts.py`, design R11) no longer asks where the sources agree and differ. It asks for each
  point as what one source says, for both sides where two sources differ on a point, and for no lines about which
  sources agree. In R18's validation 14 of 103 labelled rows were such lines: 7 bad, 7 dropped, none good.
- **The claim check** (`claims.split`) used to hold back any sentence with a word right after a marker. It now holds one
  back only when that word is "focuses", "provides" or "discusses" (or the plural) and the sentence has no "that" and
  no figure. A marker with a word after it stays in the sentence sent, so "[S1] states that ..." keeps its subject.
- The recorded revisions move to `research-v2` and `claim-check-v2`.
- Docs: the claim check marked merged (`0956e68`); R18 has the rule, its known faults and the next check.

**Tested**: 12 new tests, stubs only; 12 mutations, all caught. Outside the suite, with no model, on the seven
saved real notes: every sentence the old rule sent is sent unchanged. On R18's four notes 14 of the 16 held citations
are now sent and 2 are held.

**Limitations**: a claim using one of the three verbs with no "that" and no figure is still held back. A description
using another verb is sent. A sentence giving two sources' sides is checked whole against each page, so a true one can
be flagged, and S6 now asks for such sentences. The printed caveat's numbers were measured before both changes.

**Gate**: not re-measured, though `AGENTS.md` asks for it when the situation block changes. The frozen gate cases never
include S6, so a rerun would show nothing about it (R18).

**Follow-up**: the check in `docs/RESEARCH_DESIGN.md` R18, frozen before any run and owed before the merge.
