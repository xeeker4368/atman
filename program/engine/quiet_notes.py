"""The quiet-time runner: note passes while the server runs (decision #72).

Design of record: ``docs/NOTES_V2_DESIGN.md`` section 9. Both commands that run a note pass refuse
while a server holds the store, and idle conversations closed only when somebody chatted, so with
the server up nothing said ever became a proposal. This is one thread inside the server, started
with it and only with Notes on. It is the smallest piece of Phase 6's scheduler, and only this job.

**What one look does** (every ``notes.quiet_check_seconds``), and only when no turn has run for
``notes.quiet_minutes``: close idle conversations, finish one that was closed but not chunked, then
run the note pass on **one** conversation, the oldest due.

**A person's turn comes first.** The pass's calls are background calls, so a waiting turn goes
before them (``ollama._ChatSlot``). Between calls the pass checks again: once anybody has chatted,
it makes no further call until the server has been quiet for the whole period. A turn therefore
waits for at most the one call already in flight.

**A conversation that fails is left alone.** ``notes.quiet_retry_minutes`` passes before it is tried
again, others go meanwhile, and it is given up after ``notes.pass_max_attempts``, as for the
command. When Ollama does not answer at all, no pass starts, so an outage uses up no attempts.

**Stopping.** :func:`stop` is called by the app's lifespan while the store's lock is still held. The
thread makes no further call and writes nothing more; the call in flight cannot be taken back, so
it is waited for up to :data:`STOP_WAIT_SECONDS` and then abandoned. A pass writes only at its end,
in one transaction, so a stopped one leaves nothing and is simply due again.

**It proposes and never decides**: every note still waits for Lyle (decision #36(c)), so by the
propose-or-execute rule (decision #4) it needs no ``allow_*`` flag.
"""

from __future__ import annotations

import logging
import threading
import time

from program import config
from program.engine import correction_jobs, ollama, turn_locks
from program.memory import idle, note_pass

logger = logging.getLogger(__name__)

#: How long a stop waits for the call in flight. A typical pass call is 23 s (2026-10-27).
STOP_WAIT_SECONDS = 30.0


class Runner(note_pass.Pace):
    """The loop, and the pace it gives a pass."""

    def __init__(self) -> None:
        # Read here, so a wrong value stops startup and not a thread nobody is watching.
        self.quiet_seconds = config.notes_quiet_minutes() * 60.0
        self.check_seconds = float(config.notes_quiet_check_seconds())
        self.retry_seconds = config.notes_quiet_retry_minutes() * 60.0
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        #: What failed, and when it may be tried again (``time.monotonic``): a conversation's id,
        #: or the name of a step.
        self._rest_until: dict[str, float] = {}
        #: Passes that raised instead of recording an attempt: counted here, not in the store.
        self._raised: dict[str, int] = {}

    # --- the pace ----------------------------------------------------------------------------

    def quiet(self) -> bool:
        return turn_locks.quiet_seconds() >= self.quiet_seconds

    def before_call(self) -> None:
        """Wait for quiet again if somebody has chatted since."""
        paused = not self.quiet()
        if paused:
            logger.info("the note pass is paused: somebody is chatting")
        while not self.quiet():
            if self._stopping.wait(self.check_seconds):
                break
        self.before_write()
        if paused:
            logger.info("the note pass goes on")

    def before_write(self) -> None:
        if self._stopping.is_set():
            raise note_pass.PassStopped("the server is stopping")

    # --- the work ----------------------------------------------------------------------------

    def _resting(self, what: str) -> bool:
        return time.monotonic() < self._rest_until.get(what, 0.0)

    def _rest(self, what: str) -> None:
        self._rest_until[what] = time.monotonic() + self.retry_seconds

    def _step(self, name: str, work) -> None:
        """One housekeeping step. A failure is logged and the step rests; nothing is lost."""
        if self._stopping.is_set() or not self.quiet() or self._resting(name):
            return
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - the thread must live
            logger.warning("quiet time: %s failed; next try in %.0f minutes: %s: %s",
                           name, self.retry_seconds / 60, type(exc).__name__, exc)
            self._rest(name)

    def _close(self) -> None:
        result = idle.close_idle_conversations(
            is_busy=lambda cid: self._stopping.is_set() or turn_locks.held(cid),
            wait_pending=lambda cid: correction_jobs.wait_for(cid, before="closing it"))
        if result.closed:
            logger.info("quiet time: closed %d conversation(s), chunked %d",
                        result.closed, result.chunked)

    def _recover(self) -> None:
        drained = idle.drain_recovery_queue(limit=1)
        if drained.failures:
            raise RuntimeError("a closed conversation could not be chunked")

    def _next(self) -> str | None:
        """The oldest conversation whose pass is due and that is not resting or given up."""
        most = config.notes_pass_max_attempts()
        aside = {c for c in self._rest_until if self._resting(c)}
        aside |= {c for c, n in self._raised.items() if n >= most}
        due = note_pass.due(len(aside) + 1)
        return next((cid for cid in due if cid not in aside), None)

    def _pass(self) -> None:
        cid = self._next()
        if cid is None or not ollama.is_available():
            return
        try:
            result = note_pass.run_pass(cid, wait=False, pace=self)
        except note_pass.PassStopped:
            return
        except Exception as exc:  # noqa: BLE001 - it left no row, so it is counted here
            self._raised[cid] = self._raised.get(cid, 0) + 1
            logger.warning("quiet time: the note pass for %s did not run (%d of %d): %s: %s",
                           cid[:8], self._raised[cid], config.notes_pass_max_attempts(),
                           type(exc).__name__, exc)
            self._rest(cid)
            return
        if result.outcome == "unavailable":  # note_pass has logged why
            self._rest(cid)

    def look(self) -> None:
        """One look: everything that is due, one pass at most."""
        self._step("closing idle conversations", self._close)
        self._step("finishing a closed conversation", self._recover)
        self._step("the note pass", self._pass)

    # --- the thread --------------------------------------------------------------------------

    def _loop(self) -> None:
        while not self._stopping.wait(self.check_seconds):
            self.look()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="quiet-notes", daemon=True)
        self._thread.start()
        logger.info("note passes run after %.0f quiet minutes, one at a time",
                    self.quiet_seconds / 60)

    def stop(self) -> None:
        self._stopping.set()
        if self._thread is None:
            return
        self._thread.join(STOP_WAIT_SECONDS)
        if self._thread.is_alive():
            logger.warning("the note pass's call was still running after %.0f s and is abandoned; "
                           "nothing of it is kept and the pass is due again", STOP_WAIT_SECONDS)


def start() -> Runner | None:
    """Start the runner, or do nothing with Notes off. Called by the app's lifespan only."""
    if not config.notes_enabled():
        return None
    runner = Runner()
    runner.start()
    return runner
