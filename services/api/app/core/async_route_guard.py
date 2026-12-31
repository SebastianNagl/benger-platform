"""Static check: no ``async def`` route runs sync database I/O on the event loop.

FastAPI runs a plain ``def`` route in a worker thread, but an ``async def``
route on the event loop of its uvicorn worker. A sync SQLAlchemy session
(``Depends(get_db)``, psycopg2) used there blocks that loop for every query
and commit, and with it every other request, stream and probe the worker
serves. This module finds such routes by reading the source (``ast``, no
imports, no database), so CI fails on a new one before it ships.

An ``async def`` route (a function decorated with ``@<router>.get``,
``.post``, ``.put``, ``.patch``, ``.delete``, ``.head``, ``.options``,
``.api_route`` or ``.websocket``) is reported when, on the event loop,

* it uses a parameter bound to ``Depends(get_db)`` (also inside
  ``Annotated[...]``) other than by handing it to a worker thread
  (``run_in_threadpool``, ``asyncio.to_thread``, ``anyio.to_thread.run_sync``,
  ``loop.run_in_executor``) or to ``release_db_sessions`` /
  ``close_session_safely``, or
* it opens a sync session itself (``SessionLocal()`` or ``get_db()``)
  outside such a call.

Code in a nested plain ``def`` or ``lambda`` counts as off the loop (it is
what gets handed to the worker thread). A use that is safe for a reason the
check cannot see, such as a coroutine that does its own session I/O in a
worker thread, is accepted with a comment on the line of the use or of the
call it is passed to, or on the line just above::

    # sync-db-ok: commits via asyncio.to_thread
    await mail_service.send(db, user)

The fix for a report is usually a plain ``def`` route (nothing awaited),
``AsyncSession = Depends(get_async_db)``, or the sync work moved into a
worker thread.

The platform runs it on ``services/api`` (``tests/unit/test_async_route_guard.py``
and the Python Lint job); overlays run the same check on their own packages::

    from app.core.async_route_guard import find_blocking_async_routes

    assert find_blocking_async_routes(["benger_extended"]) == []

or ``python services/api/app/core/async_route_guard.py <path> ...`` (exit
status 1 when it finds any). Stdlib only, so it runs without the API's
dependencies.
"""

from __future__ import annotations

import ast
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional, Sequence

#: Decorator attributes that make a function a route.
ROUTE_DECORATORS = frozenset(
    {
        "get",
        "post",
        "put",
        "patch",
        "delete",
        "head",
        "options",
        "api_route",
        "websocket",
    }
)
#: Dependencies that yield a sync session.
SYNC_SESSION_DEPENDENCIES = frozenset({"get_db"})
#: Calls that open a sync session.
SYNC_SESSION_FACTORIES = frozenset({"SessionLocal", "get_db"})
#: Calls that run their arguments in a worker thread.
THREAD_RUNNERS = frozenset(
    {"run_in_threadpool", "to_thread", "run_sync", "run_in_executor"}
)
#: Calls that end a session's transaction without blocking the loop for long.
SESSION_RELEASERS = frozenset({"release_db_sessions", "close_session_safely"})
#: Comment that accepts one use (see the module docstring).
PRAGMA = "sync-db-ok:"
#: Directories never scanned.
SKIPPED_DIRS = frozenset(
    {"tests", "alembic", "migrations", ".venv", "venv", "node_modules", "__pycache__"}
)


@dataclass(frozen=True)
class Violation:
    """One blocking use in an ``async def`` route."""

    path: str
    line: int
    route: str
    reason: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: async route {self.route}(): {self.reason}"


def _callee_name(func: ast.expr) -> Optional[str]:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_route(func: ast.AsyncFunctionDef) -> bool:
    for decorator in func.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Attribute) and target.attr in ROUTE_DECORATORS:
            return True
    return False


def _depends_on_sync_session(node: Optional[ast.expr]) -> bool:
    """Whether ``node`` (a default or an annotation) contains
    ``Depends(get_db)``."""
    if node is None:
        return False
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Call)
            and _callee_name(sub.func) == "Depends"
            and sub.args
            and _callee_name(sub.args[0]) in SYNC_SESSION_DEPENDENCIES
        ):
            return True
    return False


def _sync_session_params(func: ast.AsyncFunctionDef) -> set[str]:
    args = func.args
    positional = args.posonlyargs + args.args
    defaults: list[Optional[ast.expr]] = [None] * (len(positional) - len(args.defaults))
    defaults += list(args.defaults)
    pairs = list(zip(positional, defaults)) + list(
        zip(args.kwonlyargs, args.kw_defaults)
    )
    return {
        arg.arg
        for arg, default in pairs
        if _depends_on_sync_session(default) or _depends_on_sync_session(arg.annotation)
    }


def _loop_nodes(
    func: ast.AsyncFunctionDef,
) -> Iterator[tuple[ast.AST, tuple[ast.Call, ...]]]:
    """Every node of ``func`` that runs on the event loop, with the calls
    enclosing it (innermost last). Nested plain ``def``s and lambdas are
    skipped; nested ``async def``s run on the loop and are included."""
    stack: list[tuple[ast.AST, tuple[ast.Call, ...]]] = [
        (stmt, ()) for stmt in func.body
    ]
    while stack:
        node, calls = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.Lambda)):
            continue
        yield node, calls
        inner = calls + (node,) if isinstance(node, ast.Call) else calls
        stack.extend((child, inner) for child in ast.iter_child_nodes(node))


def _in_args_of(node: ast.AST, call: ast.Call) -> bool:
    """Whether ``node`` is (inside) an argument of ``call``, not its callee."""
    for arg in list(call.args) + [kw.value for kw in call.keywords]:
        if any(sub is node for sub in ast.walk(arg)):
            return True
    return False


def _handed_off(node: ast.AST, calls: Sequence[ast.Call], names: frozenset) -> bool:
    return any(
        _callee_name(call.func) in names and _in_args_of(node, call) for call in calls
    )


def _accepted(lines: Sequence[str], node: ast.AST, calls: Sequence[ast.Call]) -> bool:
    """Whether the pragma is on the line of the use or of an enclosing call,
    or on the line just above one of them."""
    linenos = {getattr(node, "lineno", 0)} | {call.lineno for call in calls}
    candidates = linenos | {n - 1 for n in linenos}
    return any(0 < n <= len(lines) and PRAGMA in lines[n - 1] for n in candidates)


def check_source(source: "str | bytes", path: str = "<string>") -> list[Violation]:
    """The violations in one module's source (text, or bytes in the
    module's declared encoding)."""
    tree = ast.parse(source, filename=path)
    if isinstance(source, bytes):
        source = source.decode("utf-8", errors="replace")
    lines = source.splitlines()
    found: list[Violation] = []
    for func in ast.walk(tree):
        if not isinstance(func, ast.AsyncFunctionDef) or not _is_route(func):
            continue
        params = _sync_session_params(func)
        for node, calls in _loop_nodes(func):
            if (
                isinstance(node, ast.Name)
                and node.id in params
                and isinstance(node.ctx, ast.Load)
            ):
                if _handed_off(node, calls, THREAD_RUNNERS | SESSION_RELEASERS):
                    continue
                reason = f"uses the sync session '{node.id}' (Depends(get_db)) on the event loop"
            elif (
                isinstance(node, ast.Call)
                and _callee_name(node.func) in SYNC_SESSION_FACTORIES
            ):
                if _handed_off(node, calls, THREAD_RUNNERS):
                    continue
                reason = f"opens a sync session ({_callee_name(node.func)}()) on the event loop"
            else:
                continue
            if not _accepted(lines, node, calls):
                found.append(Violation(path, node.lineno, func.name, reason))
    return sorted(found, key=lambda v: (v.path, v.line))


def _python_files(root: Path) -> Iterator[Path]:
    if root.is_file():
        if root.suffix == ".py":
            yield root
        return
    for directory, subdirs, files in os.walk(root):
        subdirs[:] = sorted(d for d in subdirs if d not in SKIPPED_DIRS)
        for name in sorted(files):
            if name.endswith(".py"):
                yield Path(directory) / name


def find_blocking_async_routes(paths: Iterable["str | Path"]) -> list[Violation]:
    """The violations in every ``.py`` file under ``paths`` (files or
    directories; ``tests``, ``alembic``, virtualenv and cache directories are
    skipped)."""
    found: list[Violation] = []
    for root in paths:
        for path in _python_files(Path(root)):
            found.extend(check_source(path.read_bytes(), str(path)))
    return found


def main(argv: Optional[Sequence[str]] = None) -> int:
    paths = list(argv if argv is not None else sys.argv[1:]) or ["."]
    found = find_blocking_async_routes(paths)
    for violation in found:
        print(violation)
    if found:
        print(
            f"{len(found)} blocking use(s) of a sync session in async routes; "
            "see app/core/async_route_guard.py for the fixes",
            file=sys.stderr,
        )
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
