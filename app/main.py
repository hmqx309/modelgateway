import hmac
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pypdf import PdfReader
from starlette.background import BackgroundTask
from starlette.datastructures import UploadFile


UPSTREAM_URL = os.getenv("MINERU_UPSTREAM_URL", "http://127.0.0.1:18092").rstrip("/")
EXTERNAL_API_KEY = os.getenv("MODEL_GATEWAY_API_KEY", "").strip()
UPSTREAM_API_KEY = os.getenv("MINERU_UPSTREAM_API_KEY", "").strip()
MAX_PDF_PAGES = max(1, int(os.getenv("MINERU_MAX_PDF_PAGES", "40")))
MAX_UPLOAD_FILES = max(1, int(os.getenv("MINERU_MAX_UPLOAD_FILES", "12")))

HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "content-type",
    "authorization",
    "cookie",
}
RESPONSE_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "set-cookie",
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(
        timeout=httpx.Timeout(3600, connect=30),
        follow_redirects=False,
    )
    yield
    await app.state.http.aclose()


app = FastAPI(
    title="HealthCloud Model Gateway",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


@app.exception_handler(HTTPException)
async def http_exception_handler(_: Request, exc: HTTPException) -> JSONResponse:
    code_by_status = {
        400: "invalidRequest",
        401: "invalidApiKey",
        413: "payloadTooLarge",
        422: "unprocessableDocument",
        502: "upstreamUnavailable",
        503: "gatewayNotConfigured",
    }
    code = getattr(exc, "error_code", None) or code_by_status.get(exc.status_code, "requestFailed")
    extra = getattr(exc, "error_extra", {})
    return JSONResponse(
        status_code=exc.status_code,
        headers=exc.headers,
        content={"error": {"code": code, "message": str(exc.detail), **extra}},
    )


def require_api_key(authorization: Annotated[str | None, Header()] = None) -> None:
    if not EXTERNAL_API_KEY:
        raise HTTPException(status_code=503, detail="MinerU API gateway key is not configured")
    expected = f"Bearer {EXTERNAL_API_KEY}"
    if not authorization or not hmac.compare_digest(authorization, expected):
        raise HTTPException(
            status_code=401,
            detail="Invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )


def response_headers(upstream: httpx.Response) -> dict[str, str]:
    return {
        key: value
        for key, value in upstream.headers.items()
        if key.lower() not in RESPONSE_HOP_HEADERS
    }


@app.get("/healthz")
async def gateway_health() -> dict[str, Any]:
    return {
        "status": "ok",
        "maxPdfPages": MAX_PDF_PAGES,
        "upstream": UPSTREAM_URL,
    }


@app.get("/models/mineru/health")
async def model_health(
    request: Request,
    _: Annotated[None, Depends(require_api_key)],
):
    headers = {"Authorization": f"Bearer {UPSTREAM_API_KEY}"} if UPSTREAM_API_KEY else {}
    try:
        upstream = await request.app.state.http.get(f"{UPSTREAM_URL}/health", headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"MinerU service connection failed: {exc}") from exc
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers(upstream),
        media_type=None,
    )


def append_form_value(data: dict[str, str | list[str]], key: str, value: str) -> None:
    existing = data.get(key)
    if existing is None:
        data[key] = value
    elif isinstance(existing, list):
        existing.append(value)
    else:
        data[key] = [existing, value]


@app.post("/models/mineru/parse")
async def file_parse(
    request: Request,
    _: Annotated[None, Depends(require_api_key)],
):
    try:
        form = await request.form(max_files=MAX_UPLOAD_FILES, max_fields=50)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid multipart upload: {exc}") from exc

    try:
        form_items = list(form.multi_items())
        uploaded_files = [value for _, value in form_items if isinstance(value, UploadFile)]
        if not uploaded_files:
            raise HTTPException(status_code=422, detail="At least one file is required")

        for upload in uploaded_files:
            filename = upload.filename or "upload"
            await upload.seek(0)
            signature = await upload.read(5)
            await upload.seek(0)
            is_pdf = (
                signature == b"%PDF-"
                or Path(filename).suffix.lower() == ".pdf"
                or upload.content_type == "application/pdf"
            )
            if not is_pdf:
                continue
            try:
                await upload.seek(0)
                page_count = len(PdfReader(upload.file, strict=False).pages)
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"Cannot read PDF pages: {filename}") from exc
            finally:
                await upload.seek(0)
            if page_count > MAX_PDF_PAGES:
                return JSONResponse(
                    status_code=413,
                    content={
                        "error": {
                            "code": "pdfPageLimitExceeded",
                            "message": f"PDF 文件 {filename} 共 {page_count} 页，超过 {MAX_PDF_PAGES} 页限制",
                            "fileName": filename,
                            "maxPages": MAX_PDF_PAGES,
                            "actualPages": page_count,
                        }
                    },
                )

        data: dict[str, str | list[str]] = {}
        files: list[tuple[str, tuple[str, Any, str]]] = []
        for key, value in form_items:
            if isinstance(value, UploadFile):
                await value.seek(0)
                files.append(
                    (key, (value.filename or "upload", value.file, value.content_type or "application/octet-stream"))
                )
            else:
                append_form_value(data, key, str(value))

        if "server_url" in data:
            raise HTTPException(status_code=400, detail="server_url is not allowed")
        backend = data.get("backend", "hybrid-engine")
        if backend != "hybrid-engine":
            raise HTTPException(status_code=400, detail="backend must be hybrid-engine")
        data["backend"] = "hybrid-engine"

        headers = {
            key: value
            for key, value in request.headers.items()
            if key.lower() not in HOP_HEADERS
        }
        if UPSTREAM_API_KEY:
            headers["Authorization"] = f"Bearer {UPSTREAM_API_KEY}"
        upstream_request = request.app.state.http.build_request(
            "POST",
            f"{UPSTREAM_URL}/file_parse",
            headers=headers,
            data=data,
            files=files,
        )
        try:
            upstream = await request.app.state.http.send(upstream_request, stream=True)
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"MinerU service connection failed: {exc}") from exc

        return StreamingResponse(
            upstream.aiter_raw(),
            status_code=upstream.status_code,
            headers=response_headers(upstream),
            media_type=None,
            background=BackgroundTask(upstream.aclose),
        )
    finally:
        await form.close()
