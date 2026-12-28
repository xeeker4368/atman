# The server runs note passes itself, after a quiet spell (2026-12-28)

Branch `cc/quiet-notes`. Decision #72: Lyle approved building it, not yet merging. Tier 2. Nothing the model reads, no schema, no
dependency. Three new settings under `[notes]`.

**Before.** With the server running no note pass could run (both commands refuse beside a server), and idle conversations closed only when
somebody chatted. With Notes on, nothing said became a proposal until the server was stopped.

**Now**, only with Notes on (`program/engine/quiet_notes.py`, one thread inside the server):
- After `quiet_minutes` (20) without a turn it closes idle conversations, finishes one closed but not chunked, and runs one pass. It looks
  every `quiet_check_seconds` (60) and starts at most one pass a look.
- Before every call it looks again. If anybody has chatted, it waits for a new quiet spell, so a turn waits for at most the call in flight.
- A conversation that fails rests for `quiet_retry_minutes` (60) while others go, and is given up after `pass_max_attempts` (3). With Ollama
  down no pass starts, so no attempt is used up.
- The server stops it before anything else, waits up to 30 s for the call in flight, then abandons it. Nothing of a stopped pass is kept.

**Unchanged:** both commands, what a pass sends and writes, approval for every note, and the post-turn sweep, which still runs no pass.

**Tested** (`tests/test_quiet_notes.py`, scripted model, scratch stores): each point above, the startup and shutdown order, and the command.

**Limitations**
- Somebody who comes back during a pass waits for its call: 23 s is typical, 108 s the largest measured, 300 s the timeout.
- The quiet spell is the whole household's. The numbers are judgments, not measurements, and it has not run on a live server.
- The situation block says that apart from any run the record shows, nothing was running in a gap. A note pass can now run in one, and no
  record the entity sees shows it. Changing that sentence is model-facing text, so it is left for a decision.
