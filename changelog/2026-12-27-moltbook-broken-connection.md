# A Moltbook connection that breaks after sending is "not known", not "not posted" (2026-12-27)

Branch `cc/send-broken`. Approved by Lyle to build on a branch. Tier 3 (posting). No live Moltbook call, and no new words: the entity is told the
sentence it already gets when Moltbook does not answer in time.

**Before.** A connection that was made and then broke was recorded as `failed`, and the entity and Lyle were told "not posted",
though Moltbook may have the post. An answer that broke off half way was not caught at all: `approve` ended in an error and the
draft stayed at "sending".

**Now** both are recorded as `unknown`, with "the connection broke before an answer came" for Lyle. "Could not reach" is
kept for the cases where nothing can have left: no address, connection refused, or a bad certificate. The same rule covers the
answer to a verification challenge, which becomes "no answer". Nothing is ever sent again.

**Replaces** the rule that every connection error means the post was not sent.

**Not changed:** a timeout while connecting was already "not known", although nothing was sent; that is the safe side.

**Tests:** `tests/test_moltbook_broken_connection.py` breaks real connections to a server on this machine in five ways. Three existing
tests now use the error a refused connection really raises. Four mutations, all caught.
