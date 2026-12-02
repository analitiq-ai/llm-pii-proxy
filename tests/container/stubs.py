"""Stub upstreams for the container tests (research R13), run with the main image's Python:
`python stubs.py anthropic|privatemode <port>`. A stub records each POST it receives, and
`GET /recorded` returns them. The stubs publish no port: the tests read `/recorded` from inside the
stub's container."""

import json
import sys

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

MESSAGE = {
    "id": "msg_stub",
    "type": "message",
    "role": "assistant",
    "model": "stub",
    "content": [{"type": "text", "text": "ok"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 1, "output_tokens": 1},
}
MODELS = ["gpt-oss-120b", "deepseek-ocr-2", "glm-5.3-flash"]
# The runbook's made-up identifying description; the stub confidential pass marks it wherever it is.
DESCRIPTION = "the tallest goalkeeper on the 1998 village football team"


def anthropic() -> Starlette:
    recorded: list[object] = []

    async def messages(request: Request) -> Response:
        recorded.append(await request.json())
        return JSONResponse(MESSAGE)

    async def hello(_: Request) -> Response:
        return Response()

    async def bodies(_: Request) -> Response:
        return JSONResponse(recorded)

    return Starlette(
        routes=[
            Route("/v1/messages", messages, methods=["POST"]),
            Route("/api/hello", hello, methods=["HEAD"]),
            Route("/recorded", bodies, methods=["GET"]),
        ]
    )


def privatemode() -> Starlette:
    """Records each POST's path, headers and body; `GET /v1/models` is not recorded, since
    readiness calls it all the time."""
    recorded: list[dict] = []

    async def record(request: Request) -> dict:
        body = await request.body()
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = body.decode(errors="replace")
        seen = {"path": request.url.path, "headers": dict(request.headers), "body": parsed}
        recorded.append(seen)
        return seen

    async def models(_: Request) -> Response:
        return JSONResponse({"object": "list", "data": [{"id": m} for m in MODELS]})

    async def completions(request: Request) -> Response:
        seen = await record(request)
        text = seen["body"]["messages"][1]["content"]
        findings = [{"text": DESCRIPTION}] if DESCRIPTION in text else []
        content = json.dumps({"findings": findings})
        return JSONResponse(
            {
                "choices": [
                    {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
                ]
            }
        )

    async def messages(request: Request) -> Response:
        await record(request)
        return JSONResponse(MESSAGE)

    async def bodies(_: Request) -> Response:
        return JSONResponse(recorded)

    return Starlette(
        routes=[
            Route("/v1/models", models, methods=["GET"]),
            Route("/v1/chat/completions", completions, methods=["POST"]),
            Route("/v1/messages", messages, methods=["POST"]),
            Route("/recorded", bodies, methods=["GET"]),
        ]
    )


STUBS = {"anthropic": anthropic, "privatemode": privatemode}

if __name__ == "__main__":
    name, port = sys.argv[1], int(sys.argv[2])
    uvicorn.run(STUBS[name](), host="0.0.0.0", port=port)
