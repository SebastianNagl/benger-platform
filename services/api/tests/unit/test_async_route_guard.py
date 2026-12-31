"""The static guard against sync database I/O in ``async def`` routes
(``app/core/async_route_guard.py``): the rules, and the platform itself."""

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from app.core import async_route_guard
from app.core.async_route_guard import check_source, find_blocking_async_routes

API_ROOT = Path(__file__).resolve().parents[2]
GUARD_FILE = API_ROOT / "app" / "core" / "async_route_guard.py"


def _check(body: str):
    return check_source(textwrap.dedent(body), "mod.py")


def _lines(body: str):
    return [v.line for v in _check(body)]


class TestReported:
    def test_sync_session_queried_on_the_loop(self):
        found = _check("""
            @router.get("/x")
            async def handler(db: Session = Depends(get_db)):
                return db.query(User).all()
            """)
        assert [(v.line, v.route) for v in found] == [(4, "handler")]
        assert "uses the sync session 'db'" in found[0].reason

    def test_annotated_dependency(self):
        assert _lines("""
            @app.post("/x")
            async def handler(db: Annotated[Session, Depends(get_db)]):
                db.commit()
            """) == [4]

    def test_attribute_dependency_and_keyword_only_param(self):
        assert _lines("""
            @router.put("/x")
            async def handler(*, db=Depends(database.get_db)):
                db.add(1)
            """) == [4]

    def test_websocket_route(self):
        assert _lines("""
            @ws_router.websocket("/ws")
            async def handler(websocket, db: Session = Depends(get_db)):
                user = get_user_by_id(db, "u")
            """) == [4]

    def test_session_passed_to_a_coroutine(self):
        assert _lines("""
            @router.post("/x")
            async def handler(db: Session = Depends(get_db)):
                await send_mail(db, "to")
            """) == [4]

    def test_session_opened_on_the_loop(self):
        found = _check("""
            @router.get("/x")
            async def handler():
                s = SessionLocal()
                t = next(get_db())
            """)
        assert [v.line for v in found] == [4, 5]
        assert "SessionLocal()" in found[0].reason
        assert "get_db()" in found[1].reason

    def test_nested_async_function_runs_on_the_loop(self):
        assert _lines("""
            @router.get("/stream")
            async def handler():
                async def gen():
                    s = next(get_db())
                    yield s.query(X).count()
                return StreamingResponse(gen())
            """) == [5]

    def test_pragma_elsewhere_does_not_count(self):
        assert _lines("""
            # sync-db-ok: far away
            @router.get("/x")
            async def handler(db: Session = Depends(get_db)):

                return db.query(User).all()
            """) == [6]


class TestAccepted:
    @pytest.mark.parametrize(
        "body",
        [
            "await run_in_threadpool(load, db, 1)",
            "await asyncio.to_thread(db.commit)",
            "await asyncio.to_thread(lambda: db.query(X).first())",
            "await anyio.to_thread.run_sync(load, db)",
            "await loop.run_in_executor(None, load, db)",
            "await release_db_sessions(db)",
            "close_session_safely(db)",
            "await asyncio.to_thread(update, db=db, name='x')",
        ],
    )
    def test_session_handed_off(self, body):
        assert _check(f"""
            @router.get("/x")
            async def handler(db: Session = Depends(get_db)):
                {body}
            """) == []

    def test_session_opened_in_a_worker_thread(self):
        assert _check("""
            @router.get("/x")
            async def handler():
                await run_in_threadpool(lambda: next(get_db()).query(X).all())
            """) == []

    def test_nested_plain_function(self):
        assert _check("""
            @router.get("/x")
            async def handler(db: Session = Depends(get_db)):
                def work():
                    return db.query(X).all()
                return await run_in_threadpool(work)
            """) == []

    @pytest.mark.parametrize(
        "body",
        [
            "await send_mail(db, 'to')  # sync-db-ok: commits in a thread",
            "# sync-db-ok: commits in a thread\n    await send_mail(db, 'to')",
            "# sync-db-ok: commits in a thread\n    await send_mail(\n        db, 'to'\n    )",
        ],
    )
    def test_pragma(self, body):
        assert (
            _check(
                "@router.get('/x')\nasync def handler(db: Session = Depends(get_db)):\n"
                f"    {body}\n"
            )
            == []
        )

    @pytest.mark.parametrize(
        "source",
        [
            # A plain def route runs in FastAPI's threadpool.
            "@router.get('/x')\ndef handler(db: Session = Depends(get_db)):\n    db.query(X)\n",
            # An async helper that is not a route.
            "async def helper(db: Session = Depends(get_db)):\n    db.query(X)\n",
            # The async session.
            "@router.get('/x')\nasync def handler(db: AsyncSession = Depends(get_async_db)):\n"
            "    await db.execute(q)\n",
            # A parameter merely named db.
            "@router.get('/x')\nasync def handler(db: str = 'x'):\n    print(db)\n",
        ],
    )
    def test_not_reported(self, source):
        assert check_source(source) == []


class TestFiles:
    def test_skips_test_and_migration_directories(self, tmp_path):
        bad = "@router.get('/x')\nasync def h(db=Depends(get_db)):\n    db.query(X)\n"
        (tmp_path / "pkg" / "tests").mkdir(parents=True)
        (tmp_path / "pkg" / "alembic").mkdir()
        (tmp_path / "pkg" / "tests" / "test_x.py").write_text(bad)
        (tmp_path / "pkg" / "alembic" / "v1.py").write_text(bad)
        (tmp_path / "pkg" / "routes.py").write_text(bad)
        found = find_blocking_async_routes([tmp_path / "pkg"])
        assert [Path(v.path).name for v in found] == ["routes.py"]

    def test_reads_a_declared_source_encoding(self, tmp_path):
        source = "# -*- coding: latin-1 -*-\n# \xa4\n" + (
            "@router.get('/x')\nasync def h(db=Depends(get_db)):\n    db.query(X)\n"
        )
        path = tmp_path / "legacy.py"
        path.write_bytes(source.encode("latin-1"))
        assert [v.line for v in find_blocking_async_routes([path])] == [5]

    def test_cli_exit_status(self, tmp_path):
        (tmp_path / "ok.py").write_text("def f():\n    pass\n")
        bad = tmp_path / "bad"
        bad.mkdir()
        (bad / "r.py").write_text(
            "@router.get('/x')\nasync def h(db=Depends(get_db)):\n    db.query(X)\n"
        )
        ok = subprocess.run(
            [sys.executable, str(GUARD_FILE), str(tmp_path / "ok.py")],
            capture_output=True,
            text=True,
        )
        assert ok.returncode == 0, ok.stdout + ok.stderr
        failed = subprocess.run(
            [sys.executable, str(GUARD_FILE), str(bad)], capture_output=True, text=True
        )
        assert failed.returncode == 1
        assert "r.py:3: async route h()" in failed.stdout

    def test_main_returns_status(self, tmp_path, capsys):
        (tmp_path / "ok.py").write_text("x = 1\n")
        assert async_route_guard.main([str(tmp_path)]) == 0


def test_platform_async_routes_do_not_block_the_event_loop():
    """No ``async def`` route of the platform API runs sync session I/O on
    the event loop. Fix a report by making the route a plain ``def``, moving
    it to ``get_async_db`` or handing the sync work to a worker thread (see
    the guard's docstring)."""
    found = find_blocking_async_routes([API_ROOT])
    assert found == [], "\n".join(str(v) for v in found)
