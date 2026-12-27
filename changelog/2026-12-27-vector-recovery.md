# A damaged vector store is refused at start, and one command rebuilds it (2026-12-27)

Branch `cc/vector-recovery`. Review finding 22, approved by Lyle to build on a branch. Tier 2. Operator text only: nothing the model reads,
no schema, no setting, no dependency.

**Before.** A kill during a vector write can leave a store that crashes whoever opens it. The server opens it at start, so it died with no
message. Recovery meant moving a folder by hand.

**Now**
- **At start** a separate process opens the store first (`vectors.check_opens`, 0.4 s measured). If that process crashes or fails, the server
  does not start, says that no memory is lost, and names the command. A check that takes over 60 seconds is logged and not a refusal.
- **`python -m scripts.reconcile_vectors --rebuild`** asks the embedding model for one vector first, then moves the folder to
  `chromadb.damaged-<date>` and makes every vector again. It never deletes or opens the damaged folder. If the model does not answer,
  nothing is moved.
- **Without `--rebuild`** the same command now refuses a damaged store instead of crashing.

**Replaces** nothing: opening the store works as before once the check has passed.

**A behaviour to know:** a store that fails with an ordinary error is refused at start too. Before, the server started and searched by words
only, with a warning in the log.

**Tests:** `tests/test_vector_recovery.py`, ten, on a store that really crashes (1,100 vectors, the index header cut short). Seven
mutations, all caught. The slow test that shows how a kill damages the store still fails as expected: the damage itself is not prevented.
