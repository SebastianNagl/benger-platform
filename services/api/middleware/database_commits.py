"""Records on ``scope["state"]`` whether an HTTP request committed a database
transaction (pure ASGI), see ``database.track_request_commits``."""

import database


class DatabaseCommitsMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        token = database.track_request_commits(scope.setdefault("state", {}))
        try:
            await self.app(scope, receive, send)
        finally:
            database.untrack_request_commits(token)
