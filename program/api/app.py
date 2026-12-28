"""FastAPI application factory.

This module wires the app together and holds no route bodies of its own.
Routers live under ``program/api/routes/``, split by domain from the first commit.

That split is deliberate. The reference build accumulated a single 1,824-line
routes module that became the place every new feature reached into, and
untangling it was its own project. Most of the routers here will be nearly
empty for several phases; that is the intended cost.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from program import config
from program.api.headers import SecurityHeaders
from program.api.routes import auth, chat, conversations, health, ui, upload
from program.engine import correction_jobs, quiet_notes
from program.memory import capability, db, vectors
from program.ops import store_lock


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown.

    Builds the vector store at boot. ``get_vector_store()`` constructs on first
    use, so nothing strictly needs this — but without it, a broken or unwritable
    ChromaDB directory would first surface partway through a conversation
    instead of at startup. Same error, far better moment.

    Also **fails closed on a missing ``auth.session_secret``** (AUTH_DESIGN A1.3).
    Reading it here rather than in ``create_app()`` is deliberate: this is the
    real startup path — ``run_server.py`` and uvicorn both run it — while
    ``create_app()`` is also called by tests that never serve a request. An
    unconfigured secret must stop the server, not merely stop it being imported.

    **Creates and migrates the databases** (merged-queue item 12, plan B4). Nothing
    called ``db.init_databases()`` at startup — only the seed script did — while
    ``docs/DB_SCHEMA.md`` said it re-ran on every startup and the go-live wipe
    procedure depends on that. On a fresh data directory ChromaDB would create the
    directory, SQLite would create an empty ``working.db`` with no tables on the
    first request, and the first login was an unhandled 500. It is idempotent
    (``CREATE ... IF NOT EXISTS`` plus versioned migrations, which run inside their
    transaction since B3), so an existing store is left as it is. It runs after the
    secret check, so an unconfigured server stops without touching the store, and
    before the vector store, so a failed migration stops startup before anything
    else is built.

    **The store's lock is held for the server's lifetime** (piece 3.5): a second
    server on the same store is refused, and so is a vector-writing script while
    this one runs — see ``program/ops/store_lock.py`` for why that is necessary
    and why ``flock`` rather than a pid file.

    **A capability probe runs first** (piece 4a): it builds the whole schema in an in-memory
    SQLite, so a build without FTS5 or the JSON functions stops startup with a plain message
    before any file is touched (``program/memory/capability.py``).

    **``[search]`` is checked beside the secret** (decision #39): with the Brave fallback on,
    a missing or malformed key stops startup, with a message naming the file and the key and
    never the value (``config.check_search``).

    **``[moltbook]``'s switches and ceilings are type-checked too** (``config.check_moltbook``):
    a quoted ``"false"`` stops startup, naming the setting, instead of reading as on. So do the
    other five switches (``config.check_switches``).

    **A vector store that cannot be opened stops startup** with a message naming the command that
    rebuilds it, instead of crashing this process without one (review finding 22).

    **With Notes on, the quiet-time runner starts last and stops first** (``quiet_notes``,
    decision #72), inside the store lock: it closes conversations and writes proposals.

    **Shutdown finishes pending correction jobs** (``correction_jobs.shutdown(wait=True)``)
    while the store lock is still held.
    """
    config.auth_session_secret()
    config.check_search()
    config.check_moltbook()
    config.check_switches()
    capability.probe()
    # The store's lock, held for as long as this server runs. After the checks
    # above, so an unconfigured server still touches nothing on disk; before the
    # databases are created or migrated, which is the work two servers must not do
    # at once. It also refuses a second server on one store — the same hazard a
    # vector-writing script is refused for (B23), seen from the other side.
    with store_lock.hold_for_server():
        db.init_databases()
        vectors.check_opens()  # first in a child: a damaged store crashes whoever opens it
        vectors.get_vector_store()
        runner = quiet_notes.start()
        try:
            yield
        finally:
            if runner is not None:
                runner.stop()
            # A graceful stop finishes every queued correction job before the store
            # lock is released (CORRECTION_DESIGN C8). A forced stop loses them.
            correction_jobs.shutdown(wait=True)


def create_app() -> FastAPI:
    """Build and return the application."""
    app = FastAPI(
        title="Project Anam",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(chat.router)
    app.include_router(upload.router)
    app.include_router(conversations.router)
    # The chat page (decision #31). Assets under /static only, never a mount at the root,
    # so no /api path can be shadowed by a file.
    app.include_router(ui.router)
    app.mount("/static", StaticFiles(directory=ui.STATIC_DIR), name="static")
    app.add_middleware(SecurityHeaders)
    return app


app = create_app()
