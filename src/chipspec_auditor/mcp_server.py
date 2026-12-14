from __future__ import annotations

import json
import sys
from typing import Any, BinaryIO

from .tool_registry import dispatch_tool, list_mcp_tools

SERVER_NAME = "chipspec-auditor"
SERVER_VERSION = "0.2.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
MAX_CONTENT_LENGTH_BYTES = 32 * 1024 * 1024  # 32 MiB anti-OOM frame cap


def handle_jsonrpc_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """
    Process a single JSON-RPC 2.0 MCP message using the single-source-of-truth tool_registry.
    Returns a response dict, or None for notifications that require no reply.
    """
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    # Notifications have no "id" and must not produce a JSON-RPC reply
    if method == "notifications/initialized" or (req_id is None and isinstance(method, str) and method.startswith("notifications/")):
        return None

    if method == "initialize":
        client_proto = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_proto,
                "capabilities": {
                    "tools": {"listChanged": False},
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "version": SERVER_VERSION,
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": list_mcp_tools(),
            },
        }

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        if not isinstance(tool_name, str) or not tool_name:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Missing tool 'name' in tools/call params."},
            }
        result = dispatch_tool(tool_name, arguments)
        summary = result.get("summary") if isinstance(result, dict) else None
        is_error = isinstance(result, dict) and (
            result.get("ok") is False
            or result.get("validation_passed") is False
            or (isinstance(summary, dict) and (summary.get("ok") is False or summary.get("validation_passed") is False))
        )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(result, ensure_ascii=False, indent=2),
                    }
                ],
                "isError": is_error,
            },
        }

    if req_id is None:
        return None

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _read_exact(stream: BinaryIO, n: int) -> bytes:
    """Read exactly `n` UTF-8 bytes across fragmented OS pipe chunks, returning fewer only on true EOF."""
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _read_message(stream: BinaryIO) -> tuple[dict[str, Any] | None, str]:
    """
    Read one JSON-RPC message from stdio, automatically supporting BOTH:
    - Newline-delimited JSON (standard MCP stdio transport)
    - Content-Length framed JSON (LSP-style stdio framing, strictly measured in UTF-8 bytes)
    Returns (parsed_message_or_None_on_EOF, framing_mode).
    """
    while True:
        first_line = stream.readline()
        if not first_line:
            return None, "ndjson"
        stripped = first_line.strip()
        if not stripped:
            continue

        # Detect Content-Length header framing
        if stripped.lower().startswith(b"content-length:"):
            headers: dict[str, str] = {}
            k, v = stripped.decode("ascii", errors="ignore").split(":", 1)
            headers[k.strip().lower()] = v.strip()
            while True:
                hdr_line = stream.readline()
                if not hdr_line or hdr_line in (b"\r\n", b"\n"):
                    break
                if b":" in hdr_line:
                    hk, hv = hdr_line.decode("ascii", errors="ignore").split(":", 1)
                    headers[hk.strip().lower()] = hv.strip()
            raw_len = headers.get("content-length", "0")
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise ValueError(f"Invalid Content-Length header: {raw_len!r}") from exc
            if length <= 0:
                raise ValueError(f"Content-Length must be positive (got {length}).")
            if length > MAX_CONTENT_LENGTH_BYTES:
                raise ValueError(
                    f"Content-Length {length} exceeds safety cap ({MAX_CONTENT_LENGTH_BYTES} bytes); rejected to prevent OOM."
                )
            body = _read_exact(stream, length)
            if len(body) < length:
                return None, "content-length"
            return json.loads(body.decode("utf-8")), "content-length"

        # Default: newline-delimited JSON-RPC
        return json.loads(stripped.decode("utf-8")), "ndjson"


def _write_message(stream: BinaryIO, payload: dict[str, Any], framing: str) -> None:
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framing == "content-length":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def serve_stdio(in_stream: BinaryIO | None = None, out_stream: BinaryIO | None = None) -> int:
    """Run the zero-dependency JSON-RPC 2.0 MCP server loop over stdio."""
    reader = in_stream if in_stream is not None else sys.stdin.buffer
    writer = out_stream if out_stream is not None else sys.stdout.buffer

    while True:
        try:
            msg, framing = _read_message(reader)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            _write_message(writer, err_resp, "ndjson")
            if "exceeds safety cap" in str(exc) or "must be positive" in str(exc):
                break
            continue
        except EOFError:
            break

        if msg is None:
            break

        if not isinstance(msg, dict):
            _write_message(
                writer,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}},
                framing,
            )
            continue

        resp = handle_jsonrpc_message(msg)
        if resp is not None:
            _write_message(writer, resp, framing)

    return 0


if __name__ == "__main__":
    raise SystemExit(serve_stdio())
