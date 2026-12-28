"""FastAPI reverse proxy in front of ollama serve."""
from __future__ import annotations

import json
import time
import uuid

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse

HOP_BY_HOP = {
    "host", "content-length", "connection", "keep-alive",
    "proxy-authenticate", "proxy-authorization", "te", "trailers",
    "transfer-encoding", "upgrade", "accept-encoding",
}

# Native Ollama endpoints whose responses are NDJSON streams by default.
STREAM_BY_DEFAULT = {
    "api/chat", "api/generate", "api/pull", "api/push", "api/create",
}


def create_app(mon, tap, upstream: str, hw=None, cache=None) -> FastAPI:
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(None),
        limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
    )
    app = FastAPI()

    # ------------------------------------------------------------ web dashboard
    from .web import DASHBOARD_HTML

    @app.get("/otop", include_in_schema=False)
    async def dashboard_page():
        return Response(content=DASHBOARD_HTML, media_type="text/html")

    @app.get("/", include_in_schema=False)
    async def dashboard_root():
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/otop")

    @app.get("/otop/stats", include_in_schema=False)
    async def stats():
        active, totals, recent = mon.snapshot()
        payload = {
            "active": [
                {"id": rid[:8], "path": rec.get("path", ""),
                 "model": rec.get("model", ""),
                 "elapsed": round(time.time() - rec["started"], 1),
                 "chars": rec.get("chars", 0), "est": rec.get("est", 0)}
                for rid, rec in active.items()
            ],
            "totals": totals,
            "recent": recent[-30:][::-1],
            "speed": round(mon.rate(active), 1),
            "busy": bool(active),
            "logs": tap.tail(24),
        }
        if hw is not None:
            payload["hw"] = hw.read()
        if cache is not None:
            version, models = cache.read()
            payload["version"] = version
            payload["models"] = models
        return Response(content=json.dumps(payload),
                        media_type="application/json")

    def extract_usage(obj: dict):
        prompt = completion = None
        if obj.get("prompt_eval_count") is not None:
            prompt = obj["prompt_eval_count"]
        if obj.get("eval_count") is not None:
            completion = obj["eval_count"]
        usage = obj.get("usage")
        if isinstance(usage, dict):
            if usage.get("prompt_tokens") is not None:
                prompt = usage["prompt_tokens"]
            if usage.get("completion_tokens") is not None:
                completion = usage["completion_tokens"]
        return prompt, completion

    def count_content(obj: dict) -> int:
        n = 0
        msg = obj.get("message")
        if isinstance(msg, dict):
            n += len(msg.get("content") or "")
        if isinstance(obj.get("response"), str):
            n += len(obj["response"])
        for choice in obj.get("choices") or []:
            delta = choice.get("delta") or {}
            n += len(delta.get("content") or "")
        return n

    async def stream_handler(rid, url, headers, body, started):
        buf = bytearray()
        chars = 0
        prompt = completion = None
        status = None
        try:
            async with client.stream(
                    "POST", url, content=body, headers=headers) as up:
                status = up.status_code
                async for chunk in up.aiter_bytes():
                    yield chunk
                    buf.extend(chunk)
                    while (idx := buf.find(b"\n")) >= 0:
                        line = bytes(buf[:idx]).strip()
                        del buf[:idx + 1]
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        chars += count_content(obj)
                        p, c = extract_usage(obj)
                        if p is not None:
                            prompt = p
                        if c is not None:
                            completion = c
                        mon.progress(rid, chars)
        finally:
            mon.finish(rid, status if status is not None else "error",
                       prompt, completion, time.time() - started,
                       tap.last_hit())

    @app.api_route("/{path:path}", methods=[
        "GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS"])
    async def proxy(request: Request, path: str):
        body = await request.body()
        model = ""
        stream_wanted = False

        if body:
            try:
                payload = json.loads(body)
                model = payload.get("model") or ""
                # Ollama's native endpoints stream unless the client sends
                # "stream": false; the ollama CLI omits the field. The
                # OpenAI-compatible /v1 endpoints stream only on request.
                if path in STREAM_BY_DEFAULT:
                    stream_wanted = payload.get("stream") is not False
                else:
                    stream_wanted = bool(payload.get("stream"))
            except Exception:
                pass

        if path == "v1/chat/completions" and stream_wanted:
            try:
                payload = json.loads(body)
                opts = payload.setdefault("stream_options", {})
                if isinstance(opts, dict):
                    opts["include_usage"] = True
                body = json.dumps(payload).encode()
            except Exception:
                pass

        rid = uuid.uuid4().hex[:12]
        started = time.time()
        mon.start(rid, "/" + path, model)

        url = f"{upstream}/{path.lstrip('/')}"
        headers = {
            k: v for k, v in request.headers.items()
            if k.lower() not in HOP_BY_HOP
        }

        if stream_wanted:
            media = ("application/x-ndjson" if path.startswith("api/")
                     else "text/event-stream")
            return StreamingResponse(
                stream_handler(rid, url, headers, body, started),
                media_type=media,
                headers={"Cache-Control": "no-cache",
                         "X-Accel-Buffering": "no"},
            )

        try:
            up = await client.request(
                request.method, url, content=body, headers=headers)
        except Exception:
            mon.finish(rid, "error", None, None,
                       time.time() - started, tap.last_hit())
            raise

        prompt = completion = None
        try:
            prompt, completion = extract_usage(json.loads(up.text))
        except Exception:
            pass

        mon.finish(rid, up.status_code, prompt, completion,
                   time.time() - started, tap.last_hit())

        resp_headers = {
            k: v for k, v in up.headers.items() if k.lower() not in HOP_BY_HOP
        }
        return Response(
            content=up.content, status_code=up.status_code,
            headers=resp_headers,
            media_type=up.headers.get("content-type"),
        )

    return app