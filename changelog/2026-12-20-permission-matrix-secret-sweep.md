# 2026-12-20: the permission matrix and the secret-leak sweep (Job U1)

**Branch** `cc/test-permissions-secrets`. Tier 3 (tests only). No application code changed.
The design is the outside review's test plan, sections 3 and 4 (the plan and the review are
outside the repository).

**`tests/test_permission_matrix.py`.** The routes are read from `app.routes` and the tools from
`catalog.TOOLS`. Each is checked against a table in the test, and one with no entry fails.
- **Routes:** no header, malformed tokens, the entity's row, Jodie and Lyle, plus own, other
  and unknown ids. Every 401 body is byte-identical, and the 404s are identical per kind.
- **Tools:** offered, dispatch and a forced handler call, per actor, with the deciding decision.
- **Decision #47's upload half.**
- **The `moltbook_post` grid:** 48 cells, from decisions #50 and #57 to #61.

**`tests/test_secret_sweep.py`.** It holds five dummy secrets, drives every path the plan names
in one store, and takes a backup. It then searches the logs, responses, both databases, every
scratch file, every model call and the operator outputs. Only the token in the login body and
each key sent to its own host are allowed.

**Strict xfails, expected to flip when fixed:**
- Finding 15: a non-ASCII token gives a 500.
- Finding 15: `config.as_dict()` holds the session secret and the Moltbook key.
- Finding 7: an upload can forge a record frame.
- Finding 4: an attached or retrieved upload does not stop an immediate post with approval off.
- **New (no finding number):** a Moltbook answer that echoes the `Authorization` header puts the
  key in `moltbook_drafts.send_error`, and so in backups, and in `approve()`'s output.

**Not covered:** finding 12 (conversation text in the log; not a secret).

**Tested:** full suite at `ulimit -n 256`, 3,041 passed, 26 skipped, 6 xfailed; `ruff` clean.
