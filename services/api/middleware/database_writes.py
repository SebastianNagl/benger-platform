"""Records on ``scope["state"]`` whether an HTTP request sent a database write
(pure ASGI), see ``database.track_request_writes``."""

import database


class DatabaseWritesMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        token = database.track_request_writes(scope.setdefault("state", {}))
        try:
            await self.app(scope, receive, send)
        finally:
            database.untrack_request_writes(token)
