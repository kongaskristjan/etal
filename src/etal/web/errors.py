"""What a refused or failed request answers, by who asked: a page for a browser navigation, a
message that `app.js` shows for an htmx request, JSON `{"detail": text}` for everyone else (the
agent API's `etal` command, scripts).

An unexpected exception still propagates after its answer is sent, so the server log gets the
traceback and the test client raises it.
"""

import logging

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from starlette.exceptions import HTTPException

from etal.web.ui import render

logger = logging.getLogger(__name__)

ERROR_HEADER = "X-Etal-Error"
"""Marks an htmx reply as a message for the page instead of content to swap in."""
TITLES = {400: "Bad request", 403: "Not allowed", 404: "Not found", 405: "Not allowed"}
SERVER_LOG = "The traceback is in the server log, the output of `make run`."


def install(app: FastAPI) -> None:
    app.add_exception_handler(HTTPException, _refused)
    app.add_exception_handler(RequestValidationError, _invalid)
    app.add_exception_handler(Exception, _failed)


async def _refused(request: Request, error: HTTPException) -> Response:
    if not _human(request):
        return await http_exception_handler(request, error)
    return _answer(request, error.status_code, _sentence(str(error.detail)), error.headers)


async def _invalid(request: Request, error: RequestValidationError) -> Response:
    """A path, query or body value of the wrong form, without echoing the value (it may not
    even be valid JSON, such as NaN)."""
    places = "; ".join(
        f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        for problem in error.errors()
    )
    return _answer(request, 422, f"The request has a value of the wrong form ({places}).")


async def _failed(request: Request, error: Exception) -> Response:
    message = f"Something went wrong on the server ({type(error).__name__}). {SERVER_LOG}"
    return _answer(request, 500, message)


def _human(request: Request) -> bool:
    return "hx-request" in request.headers or "text/html" in request.headers.get("accept", "")


def _answer(
    request: Request, status: int, message: str, headers: dict[str, str] | None = None
) -> Response:
    if "hx-request" in request.headers:
        return PlainTextResponse(message, status, (headers or {}) | {ERROR_HEADER: "1"})
    if not _human(request):
        return JSONResponse({"detail": message}, status, headers)
    title = TITLES.get(status, "Something went wrong" if status >= 500 else "Cannot do that")
    try:
        response = render(request, "error.html", {"title": title, "message": message})
    except Exception:
        # The page frame itself fails; the human still gets the message.
        logger.exception("The error page could not be rendered")
        return PlainTextResponse(f"{title}. {message}", status, headers)
    response.status_code = status
    response.headers.update(headers or {})
    return response


def _sentence(text: str) -> str:
    text = text.strip() or "Refused"
    text = text[0].upper() + text[1:]
    return text if text.endswith((".", "!", "?", ")")) else text + "."
