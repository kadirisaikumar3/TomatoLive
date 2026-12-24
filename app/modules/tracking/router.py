import asyncio
import json
from time import time
from typing import Annotated
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials

from app.core.config import Settings, get_settings
from app.core.contracts import ERRORS
from app.modules.auth.security import bearer
from app.modules.tracking.service import TERMINAL

router = APIRouter(responses=ERRORS)


async def events(sub, initial, heartbeat=15, lifetime=300):
    loop = asyncio.get_running_loop()
    end = loop.time() + lifetime
    beat = loop.time() + heartbeat
    stream = uuid4().hex
    sequence = 0
    value = initial
    while not sub.revoked.is_set() and time() < sub.expiry and loop.time() < end:
        if value is None:
            return
        if value["status"] in TERMINAL:
            name = "terminal"
        else:
            name = "snapshot" if sequence == 0 else "update"
        sequence += 1
        payload = json.dumps(value, separators=(",", ":"), allow_nan=False)
        yield f"id: {stream}-{sequence}\nevent: {name}\ndata: {payload}\n\n"
        if name == "terminal":
            return
        while True:
            left = min(end - loop.time(), sub.expiry - time())
            if left <= 0 or sub.revoked.is_set():
                return
            if loop.time() >= beat:
                yield "event: heartbeat\ndata: {}\n\n"
                beat = loop.time() + heartbeat
                continue
            try:
                value = await asyncio.wait_for(sub.queue.get(), min(left, beat - loop.time()))
                break
            except TimeoutError:
                continue


class TrackingResponse(StreamingResponse):
    def __init__(self, hub, sub):
        self.hub, self.sub = hub, sub
        limits = hub.limits
        super().__init__(events(sub, sub.last, limits.heartbeat_seconds, limits.lifetime_seconds),
                         media_type="text/event-stream",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def __call__(self, scope, receive, send):
        # Listen explicitly even on ASGI versions that only detect failed sends.
        async def bounded_send(message):
            with anyio.fail_after(self.hub.limits.send_seconds):
                if not message.get("body"):
                    return await send(message)
                remaining = self.sub.expiry - time()
                if remaining <= 0 or self.sub.revoked.is_set():
                    return
                with anyio.move_on_after(remaining) as sending:
                    self.sub.sending = sending
                    try:
                        await send(message)
                    finally:
                        self.sub.sending = None

        try:
            async with anyio.create_task_group() as group:
                async def disconnect():
                    await self.listen_for_disconnect(receive)
                    group.cancel_scope.cancel()

                group.start_soon(disconnect)
                try:
                    await self.stream_response(bounded_send)
                except (OSError, TimeoutError):
                    pass
                finally:
                    group.cancel_scope.cancel()
        finally:
            self.hub.remove(self.sub)


@router.get("/api/orders/{id}/track", response_class=StreamingResponse,
            responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}})
async def track(
    id: UUID, request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
):
    """Customer-only SSE with full snapshot, update and terminal order states.

    Each state includes order_id, status, version, assignment_id, location, fresh
    and eta. Heartbeats carry {}. Terminal orders send one terminal frame and close.
    IDs are connection-local. Last-Event-ID is ignored on snapshot reconnects.
    """
    hub = request.app.state.tracking
    sub = await hub.subscribe(id, credentials, settings)
    return TrackingResponse(hub, sub)
