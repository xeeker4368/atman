# A damaged vector store no longer raises a macOS crash dialog (2026-12-28)

Branch `cc/quiet-crash`, approved by Lyle to build. Tier 2. Nothing the model reads, no schema, no setting, no dependency.

**Before.** The check at start opens the vector store in a child process, because a damaged store crashes whoever opens it (finding 22).
Those crashes were real, so macOS showed "Python quit unexpectedly" for each: three for every full test run.

**Now** the child first asks the system to end it with an exit code when native code crashes (`vectors.CRASH_QUIETLY`). `check_opens` reads that code as the crash
it was. The refusal and its message are the same, signal number included, for the server and for `scripts.reconcile_vectors`. A child that a
signal really kills is still refused as before. If the setup fails in the child, the crash is an ordinary one, dialog included.

**Only that child is changed.** A crash of the server itself, or of any other program, still raises the dialog and leaves a report.

**Removed:** macOS's crash report for the child. The server's message names the signal and the command; the native stack is no longer kept.

**Tests:** the damage in `tests/test_vector_recovery.py` is still real. New: the real crash arrives as an exit code; each of the six signals gives
the same refusal; a killed child is still refused. The slow kill test's children use the same code.

**Known limit:** a crash that leaves no room to run anything, such as a full stack, still kills the child: refused, with a dialog.
