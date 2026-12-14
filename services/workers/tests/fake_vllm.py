"""A fake OpenAI-compatible server that streams like vLLM, for tests.

It runs on 127.0.0.1 in its own thread, so the real client (real aiohttp,
real sockets) talks to it. ``FakeVllm.mode`` picks how it answers; times
are scaled down (an answer takes about 3 s).
"""

from __future__ import annotations

import asyncio
import json
import threading

from aiohttp import web

#: Delay between two streamed chunks; the whole answer takes far longer
#: than the tests' 1 s client timeout, but no gap between chunks does.
CHUNK_GAP_S = 0.25
REASONING = ["Let me ", "think ", "about ", "the ", "sheet. "]
ANSWER = ['{"sheet": ', '"step 1", ', '"step 2", ', '"step 3", ', '"step 4", ', '"done"}']
USAGE = {"prompt_tokens": 2700, "completion_tokens": 11, "total_tokens": 2711}


class FakeVllm:
    """An OpenAI-compatible server on 127.0.0.1, run in its own thread.

    ``mode`` picks the behavior:

    * ``slow``: like vLLM, streams when asked to, else answers once the
      whole completion is decoded (len(chunks) * CHUNK_GAP_S seconds);
    * ``slow_no_usage``: streams, but never sends a usage chunk;
    * ``silent``: accepts the request and never answers;
    * ``stall``: streams one chunk, then goes silent;
    * ``endless``: streams chunks forever, never finishing;
    * ``no_stream_options``: like ``slow``, but refuses a request carrying
      ``stream_options`` with HTTP 400 (an older server);
    * ``error_event``: streams one chunk, then an ``error`` event (HTTP 503
      inside the stream);
    * ``json_only``: ignores ``stream`` and answers with one JSON body;
    * ``cut``: streams two chunks, then closes the connection without
      ending the chunked body (an endpoint or proxy that drops the stream
      mid-transfer; aiohttp raises ``ClientPayloadError``);
    * ``cut_once``: like ``cut`` on the first request, like ``slow`` after.

    ``reasoning`` and ``answer`` are the streamed ``reasoning_content`` and
    ``content`` chunks (``REASONING`` and ``ANSWER`` unless a test sets
    them).
    """

    def __init__(self):
        self.mode = "slow"
        self.reasoning = list(REASONING)
        self.answer = list(ANSWER)
        self.requests: list = []
        self._loop = asyncio.new_event_loop()
        self._runner = None
        self.port = None
        self._started = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._closing = None

    def _serve(self):
        asyncio.set_event_loop(self._loop)
        self._closing = asyncio.Event()
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self._chat)
        self._runner = web.AppRunner(app)
        self._loop.run_until_complete(self._runner.setup())
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        self._loop.run_until_complete(site.start())
        self.port = site._server.sockets[0].getsockname()[1]
        self._started.set()
        self._loop.run_forever()

    def start(self):
        self._thread.start()
        self._started.wait(5)
        return self

    def stop(self):
        async def _cleanup():
            # Wake the handlers that hold a request open, so the runner
            # closes without cancelling them mid-write.
            self._closing.set()
            await asyncio.sleep(0.05)
            await self._runner.cleanup()

        fut = asyncio.run_coroutine_threadsafe(_cleanup(), self._loop)
        try:
            fut.result(5)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def _chunks(self, with_usage=True):
        chunks = [
            {"choices": [{"index": 0, "delta": {"reasoning_content": text}}]}
            for text in self.reasoning
        ]
        chunks += [
            {"choices": [{"index": 0, "delta": {"content": text}}]} for text in self.answer
        ]
        chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
        if with_usage:
            chunks.append({"choices": [], "usage": USAGE})
        return chunks

    async def _hold(self):
        """Keep the request open until the server stops."""
        try:
            await asyncio.wait_for(self._closing.wait(), 60)
        except asyncio.TimeoutError:
            pass

    async def _chat(self, request):
        body = await request.json()
        self.requests.append(body)
        mode = self.mode
        if mode == "silent":
            await self._hold()
            return web.Response(status=504)
        if mode == "no_stream_options" and "stream_options" in body:
            return web.json_response(
                {"error": {"message": "Unrecognized request argument: stream_options"}},
                status=400,
            )
        if not body.get("stream") or mode == "json_only":
            chunks = self._chunks()
            await asyncio.sleep(len(chunks) * CHUNK_GAP_S)
            return web.json_response(
                {
                    "choices": [
                        {
                            "message": {
                                "content": "".join(self.answer),
                                "reasoning_content": "".join(self.reasoning),
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": USAGE,
                }
            )
        response = web.StreamResponse(
            status=200, headers={"Content-Type": "text/event-stream"}
        )
        await response.prepare(request)
        if mode == "endless":
            while not self._closing.is_set():
                await asyncio.sleep(CHUNK_GAP_S)
                await response.write(
                    b'data: {"choices": [{"index": 0, "delta": {"content": "x"}}]}\n\n'
                )
        chunks = self._chunks(with_usage=mode != "slow_no_usage")
        cut = mode == "cut" or (mode == "cut_once" and len(self.requests) == 1)
        for i, chunk in enumerate(chunks):
            await asyncio.sleep(CHUNK_GAP_S)
            await response.write(f"data: {json.dumps(chunk)}\n\n".encode())
            if cut and i == 1:
                request.transport.close()
                return response
            if mode == "error_event" and i == 0:
                await response.write(
                    b'data: {"error": {"message": "engine overloaded", "code": 503}}\n\n'
                )
                await response.write_eof()
                return response
            if mode == "stall" and i == 0:
                await self._hold()
                return response
        await response.write(b"data: [DONE]\n\n")
        await response.write_eof()
        return response
