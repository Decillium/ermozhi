"""Pure ASGI middleware for correlation ID propagation and 1 MB webhook body-size cap."""

from __future__ import annotations

import json
import re
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.platform.telemetry import TelemetryManager

MAX_REQUEST_BODY_BYTES = 1 * 1024 * 1024  # 1 MB
_SAFE_CORR_ID_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _extract_or_create_correlation_id(headers: list[tuple[bytes, bytes]]) -> str:
    for name, value in headers:
        if name.lower() == b"x-correlation-id":
            candidate = value.decode("latin-1", errors="ignore").strip()
            if _SAFE_CORR_ID_RE.fullmatch(candidate):
                return candidate
            break
    return f"corr_{uuid.uuid4().hex[:12]}"


def _declared_content_length(headers: list[tuple[bytes, bytes]]) -> int | None:
    for name, value in headers:
        if name.lower() == b"content-length":
            try:
                return int(value.decode("ascii").strip())
            except (UnicodeDecodeError, ValueError):
                return -1
    return None


async def _send_json_error(
    send: Send,
    status_code: int,
    detail: str,
    correlation_id: str,
) -> None:
    body = json.dumps({"detail": detail}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"x-correlation-id", correlation_id.encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class CorrelationAndBodyLimitMiddleware:
    """Propagates `X-Correlation-ID` into `ContextVar` and enforces a 1 MB request body cap."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
    ) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers: list[tuple[bytes, bytes]] = list(scope.get("headers", []))
        correlation_id = _extract_or_create_correlation_id(headers)
        token = TelemetryManager.set_trace_context(correlation_id=correlation_id)

        try:
            declared = _declared_content_length(headers)
            if declared is not None and declared > self.max_body_bytes:
                await _send_json_error(
                    send,
                    413,
                    f"Request body exceeds maximum allowed size of {self.max_body_bytes} bytes.",
                    correlation_id,
                )
                return

            # Also enforce byte limit for chunked requests without Content-Length
            received_chunks: list[Message] = []
            buffered_all = False
            if scope.get("method") in {"POST", "PUT", "PATCH"}:
                total = 0
                while True:
                    message = await receive()
                    if message["type"] != "http.request":
                        received_chunks.append(message)
                        break
                    chunk = message.get("body", b"")
                    total += len(chunk)
                    if total > self.max_body_bytes:
                        await _send_json_error(
                            send,
                            413,
                            f"Request body exceeds maximum allowed size of "
                            f"{self.max_body_bytes} bytes.",
                            correlation_id,
                        )
                        return
                    received_chunks.append(message)
                    if not message.get("more_body", False):
                        buffered_all = True
                        break

            async def _replay_receive() -> Message:
                if received_chunks:
                    return received_chunks.pop(0)
                return await receive()

            async def _send_with_corr(message: Message) -> None:
                if message["type"] == "http.response.start":
                    out_headers: list[tuple[bytes, bytes]] = [
                        (k, v)
                        for k, v in message.get("headers", [])
                        if k.lower() != b"x-correlation-id"
                    ]
                    out_headers.append((b"x-correlation-id", correlation_id.encode("ascii")))
                    message["headers"] = out_headers
                await send(message)

            await self.app(
                scope,
                _replay_receive if (buffered_all or received_chunks) else receive,
                _send_with_corr,
            )
        finally:
            TelemetryManager.reset_trace_context(token)
