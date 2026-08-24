import asyncio
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import socket
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import Message
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pypdf import PdfReader
from starlette.background import BackgroundTask


UPSTREAM_URL = os.getenv("MINERU_UPSTREAM_URL", "http://127.0.0.1:18092").rstrip("/")
EXTERNAL_API_KEY = os.getenv("MODEL_GATEWAY_API_KEY", "").strip()
UPSTREAM_API_KEY = os.getenv("MINERU_UPSTREAM_API_KEY", "").strip()
MAX_PDF_PAGES = max(1, int(os.getenv("MINERU_MAX_PDF_PAGES", "40")))
MAX_REMOTE_FILE_BYTES = max(
    1, int(os.getenv("MODEL_GATEWAY_MAX_REMOTE_FILE_BYTES", str(100 * 1024 * 1024)))
)
DOWNLOAD_CONNECT_TIMEOUT = max(
    1.0, float(os.getenv("MODEL_GATEWAY_FILE_CONNECT_TIMEOUT", "10"))
)
DOWNLOAD_READ_TIMEOUT = max(
    1.0, float(os.getenv("MODEL_GATEWAY_FILE_READ_TIMEOUT", "120"))
)
DOWNLOAD_TOTAL_TIMEOUT = max(
    1.0, float(os.getenv("MODEL_GATEWAY_FILE_TOTAL_TIMEOUT", "300"))
)
MAX_REDIRECTS = max(0, int(os.getenv("MODEL_GATEWAY_FILE_URL_MAX_REDIRECTS", "3")))
DOWNLOAD_DIR = Path(
    os.getenv("MODEL_GATEWAY_DOWNLOAD_DIR", tempfile.gettempdir())
).resolve()
TEMP_FILE_MAX_AGE_SECONDS = max(
    60, int(os.getenv("MODEL_GATEWAY_TEMP_FILE_MAX_AGE_SECONDS", "7200"))
)
DOWNLOAD_CHUNK_BYTES = 1024 * 1024
REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}

SUPPORTED_LANGUAGES = {
    "ch",
    "ch_server",
    "korean",
    "ta",
    "te",
    "ka",
    "th",
    "el",
    "arabic",
    "east_slavic",
    "cyrillic",
    "devanagari",
}
SUPPORTED_SUFFIXES = {
    ".pdf",
    ".png",
    ".jpeg",
    ".jpg",
    ".jp2",
    ".webp",
    ".gif",
    ".bmp",
    ".tiff",
    ".docx",
    ".pptx",
    ".xlsx",
}
CONTENT_TYPE_SUFFIXES = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jp2": ".jp2",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}
SUFFIX_CONTENT_TYPES = {
    suffix: content_type for content_type, suffix in CONTENT_TYPE_SUFFIXES.items()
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
    "x-mineru-task-status-url",
    "x-mineru-task-result-url",
}
TRANSFORMED_BODY_HEADERS = {
    "content-encoding",
    "content-range",
    "content-md5",
    "digest",
    "etag",
}
PUBLIC_TIME_FIELDS = {"created_at", "started_at", "completed_at"}
PUBLIC_TIMEZONE = timezone(timedelta(hours=8))


def configure_logging() -> logging.Logger:
    logger = logging.getLogger("modelgateway")
    if logger.handlers:
        return logger

    level = os.getenv("MODEL_GATEWAY_LOG_LEVEL", "INFO").upper()
    logger.setLevel(getattr(logging, level, logging.INFO))
    logger.propagate = False
    formatter = logging.Formatter(
        "%(asctime)s level=%(levelname)s logger=%(name)s %(message)s"
    )

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    log_dir_value = os.getenv("MODEL_GATEWAY_LOG_DIR", "").strip()
    if log_dir_value:
        try:
            log_dir = Path(log_dir_value).resolve()
            log_dir.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                log_dir / "modelgateway.log",
                maxBytes=max(
                    1024 * 1024,
                    int(os.getenv("MODEL_GATEWAY_LOG_MAX_BYTES", str(50 * 1024 * 1024))),
                ),
                backupCount=max(
                    1, int(os.getenv("MODEL_GATEWAY_LOG_BACKUP_COUNT", "10"))
                ),
                encoding="utf-8",
            )
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except OSError as exc:
            logger.error("event=logFileUnavailable error=%r", exc)
    return logger


logger = configure_logging()


class MineruParseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    file_url: str = Field(min_length=1, max_length=4096)
    backend: Literal["hybrid-engine"] = "hybrid-engine"
    effort: Literal["medium", "high"] = "medium"
    parse_method: Literal["auto", "txt", "ocr"] = "auto"
    formula_enable: bool = False
    table_enable: bool = True
    image_analysis: bool = False
    return_md: bool = True
    return_middle_json: bool = False
    return_model_output: bool = False
    return_content_list: bool = False
    return_images: bool = False
    response_format_zip: bool = False
    return_original_file: bool = False
    client_side_output_generation: bool = False
    start_page_id: int = Field(default=0, ge=0)
    end_page_id: int = Field(default=99999, ge=0)
    lang_list: list[str] = Field(default_factory=lambda: ["ch"], min_length=1)

    @model_validator(mode="after")
    def validate_options(self):
        if self.end_page_id < self.start_page_id:
            raise ValueError("end_page_id must be greater than or equal to start_page_id")
        unsupported_languages = sorted(set(self.lang_list) - SUPPORTED_LANGUAGES)
        if unsupported_languages:
            raise ValueError(
                "Unsupported lang_list value: " + ", ".join(unsupported_languages)
            )
        return self

    def mineru_form_fields(self) -> dict[str, str | list[str]]:
        return {
            "backend": self.backend,
            "effort": self.effort,
            "parse_method": self.parse_method,
            "formula_enable": bool_text(self.formula_enable),
            "table_enable": bool_text(self.table_enable),
            "image_analysis": bool_text(self.image_analysis),
            "return_md": bool_text(self.return_md),
            "return_middle_json": bool_text(self.return_middle_json),
            "return_model_output": bool_text(self.return_model_output),
            "return_content_list": bool_text(self.return_content_list),
            "return_images": bool_text(self.return_images),
            "response_format_zip": bool_text(self.response_format_zip),
            "return_original_file": bool_text(self.return_original_file),
            "client_side_output_generation": bool_text(
                self.client_side_output_generation
            ),
            "start_page_id": str(self.start_page_id),
            "end_page_id": str(self.end_page_id),
            "lang_list": self.lang_list,
        }


@dataclass(frozen=True)
class DownloadedFile:
    path: Path
    filename: str
    content_type: str
    size: int
    source_host: str
    source_id: str


def bool_text(value: bool) -> str:
    return "true" if value else "false"


def gateway_error(
    status_code: int,
    code: str,
    message: str,
    **extra: Any,
) -> HTTPException:
    exc = HTTPException(status_code=status_code, detail=message)
    exc.error_code = code
    exc.error_extra = extra
    return exc


def cleanup_stale_temp_files() -> None:
    cutoff = time.time() - TEMP_FILE_MAX_AGE_SECONDS
    removed = 0
    for path in DOWNLOAD_DIR.glob("gateway-*.part"):
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError as exc:
            logger.warning("event=staleTempCleanupFailed path=%s error=%r", path.name, exc)
    if removed:
        logger.info("event=staleTempCleanup removed=%d", removed)


@asynccontextmanager
async def lifespan(app: FastAPI):
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(cleanup_stale_temp_files)
    app.state.http = httpx.AsyncClient(
        timeout=httpx.Timeout(3600, connect=30),
        follow_redirects=False,
    )
    app.state.download_http = httpx.AsyncClient(
        timeout=httpx.Timeout(
            connect=DOWNLOAD_CONNECT_TIMEOUT,
            read=DOWNLOAD_READ_TIMEOUT,
            write=30,
            pool=30,
        ),
        follow_redirects=False,
    )
    yield
    await app.state.download_http.aclose()
    await app.state.http.aclose()


app = FastAPI(
    title="HealthCloud Model Gateway",
    version="2.0.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


@app.middleware("http")
async def request_logging(request: Request, call_next):
    request_id = uuid.uuid4().hex
    request.state.request_id = request_id
    started = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception(
            "event=requestFailed requestId=%s method=%s path=%s",
            request_id,
            request.method,
            request.url.path,
        )
        raise
    response.headers["X-Request-Id"] = request_id
    logger.info(
        "event=requestComplete requestId=%s method=%s path=%s status=%d durationMs=%d",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        int((time.monotonic() - started) * 1000),
    )
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(_: Request, exc: HTTPException) -> JSONResponse:
    code_by_status = {
        400: "invalidRequest",
        401: "invalidApiKey",
        413: "payloadTooLarge",
        422: "unprocessableDocument",
        502: "upstreamUnavailable",
        503: "gatewayNotConfigured",
        504: "gatewayTimeout",
    }
    code = getattr(exc, "error_code", None) or code_by_status.get(
        exc.status_code, "requestFailed"
    )
    extra = getattr(exc, "error_extra", {})
    return JSONResponse(
        status_code=exc.status_code,
        headers=exc.headers,
        content={"error": {"code": code, "message": str(exc.detail), **extra}},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _: Request, exc: RequestValidationError
) -> JSONResponse:
    errors = [
        {
            "field": ".".join(str(part) for part in error["loc"] if part != "body"),
            "message": error["msg"],
        }
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=400,
        content={
            "error": {
                "code": "invalidRequest",
                "message": "Request body must be valid JSON with one file_url",
                "details": errors,
            }
        },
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


def response_headers(
    upstream: httpx.Response,
    *,
    body_transformed: bool = False,
) -> dict[str, str]:
    excluded_headers = RESPONSE_HOP_HEADERS
    if body_transformed:
        excluded_headers = excluded_headers | TRANSFORMED_BODY_HEADERS
    return {
        key: value
        for key, value in upstream.headers.items()
        if key.lower() not in excluded_headers
    }


@app.get("/healthz")
async def gateway_health() -> dict[str, Any]:
    return {
        "status": "ok",
        "maxPdfPages": MAX_PDF_PAGES,
        "maxRemoteFileBytes": MAX_REMOTE_FILE_BYTES,
        "upstream": UPSTREAM_URL,
    }


@app.get("/api/v1/mineru/health")
async def model_health(
    request: Request,
    _: Annotated[None, Depends(require_api_key)],
):
    headers = {"Authorization": f"Bearer {UPSTREAM_API_KEY}"} if UPSTREAM_API_KEY else {}
    try:
        upstream = await request.app.state.http.get(f"{UPSTREAM_URL}/health", headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"MinerU service connection failed: {exc}",
        ) from exc
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers(upstream),
        media_type=None,
    )


def is_blocked_address(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return (
        ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    )


async def validate_remote_url(url: str) -> tuple[str, str]:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise gateway_error(400, "invalidFileUrl", "file_url is not a valid URL") from exc

    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise gateway_error(
            400,
            "invalidFileUrl",
            "file_url must use HTTP or HTTPS",
        )
    if parsed.username is not None or parsed.password is not None:
        raise gateway_error(
            400,
            "invalidFileUrl",
            "file_url must not contain a username or password",
        )

    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost":
        raise gateway_error(400, "remoteUrlNotAllowed", "file_url host is not allowed")

    try:
        literal_ip = ipaddress.ip_address(host)
        addresses = {str(literal_ip)}
    except ValueError:
        try:
            address_info = await asyncio.to_thread(
                socket.getaddrinfo,
                host,
                port or (443 if parsed.scheme.lower() == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as exc:
            raise gateway_error(
                502,
                "remoteHostUnresolved",
                "Remote file host could not be resolved",
            ) from exc
        addresses = {item[4][0].split("%", 1)[0] for item in address_info}

    if not addresses or any(is_blocked_address(address) for address in addresses):
        raise gateway_error(400, "remoteUrlNotAllowed", "file_url host is not allowed")

    source_id = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
    return host, source_id


def filename_from_response(url: str, response: httpx.Response) -> str:
    content_disposition = response.headers.get("content-disposition")
    filename = None
    if content_disposition:
        message = Message()
        message["content-disposition"] = content_disposition
        filename = message.get_filename()
    if not filename:
        filename = Path(unquote(urlsplit(url).path)).name
    filename = Path(filename or "remote-file").name
    safe_filename = "".join(
        character if character.isalnum() or character in "._-" else "_"
        for character in filename
    ).strip("._")
    return safe_filename[:180] or "remote-file"


def detect_file_type(path: Path, filename: str, content_type: str) -> tuple[str, str]:
    with path.open("rb") as file_handle:
        signature = file_handle.read(16)

    detected_suffix = ""
    if signature.startswith(b"%PDF-"):
        detected_suffix = ".pdf"
    elif signature.startswith(b"\x89PNG\r\n\x1a\n"):
        detected_suffix = ".png"
    elif signature.startswith(b"\xff\xd8\xff"):
        detected_suffix = ".jpg"
    elif signature.startswith((b"GIF87a", b"GIF89a")):
        detected_suffix = ".gif"
    elif signature.startswith(b"BM"):
        detected_suffix = ".bmp"
    elif signature.startswith((b"II*\x00", b"MM\x00*")):
        detected_suffix = ".tiff"
    elif signature.startswith(b"\x00\x00\x00\x0cjP  \r\n\x87\n"):
        detected_suffix = ".jp2"
    elif signature.startswith(b"RIFF") and signature[8:12] == b"WEBP":
        detected_suffix = ".webp"

    normalized_content_type = content_type.split(";", 1)[0].strip().lower()
    if not detected_suffix and (
        normalized_content_type.startswith("text/")
        or normalized_content_type == "application/json"
    ):
        raise gateway_error(
            422,
            "unsupportedRemoteFile",
            "Remote server returned text instead of a supported document",
        )
    suffix = detected_suffix or CONTENT_TYPE_SUFFIXES.get(normalized_content_type, "")
    original_suffix = Path(filename).suffix.lower()
    if not suffix and original_suffix in SUPPORTED_SUFFIXES:
        suffix = original_suffix
    if not suffix:
        raise gateway_error(
            422,
            "unsupportedRemoteFile",
            "Remote content is not a supported MinerU document type",
        )

    stem = Path(filename).stem if original_suffix else filename
    normalized_filename = f"{stem}{suffix}"
    effective_content_type = SUFFIX_CONTENT_TYPES.get(
        suffix, normalized_content_type or "application/octet-stream"
    )
    return normalized_filename, effective_content_type


async def download_remote_file(
    client: httpx.AsyncClient,
    file_url: str,
    request_id: str,
) -> DownloadedFile:
    temp_path: Path | None = None
    current_url = file_url
    started = time.monotonic()

    try:
        async with asyncio.timeout(DOWNLOAD_TOTAL_TIMEOUT):
            for redirect_count in range(MAX_REDIRECTS + 1):
                source_host, source_id = await validate_remote_url(current_url)
                request = client.build_request(
                    "GET",
                    current_url,
                    headers={
                        "Accept": "*/*",
                        "Accept-Encoding": "identity",
                        "User-Agent": "HealthCloud-ModelGateway/2.0",
                    },
                )
                try:
                    response = await client.send(request, stream=True)
                except httpx.TimeoutException as exc:
                    raise gateway_error(
                        504, "remoteFileTimeout", "Remote file download timed out"
                    ) from exc
                except httpx.HTTPError as exc:
                    raise gateway_error(
                        502, "remoteFileUnavailable", "Remote file download failed"
                    ) from exc

                if response.status_code in REDIRECT_STATUS_CODES:
                    location = response.headers.get("location")
                    await response.aclose()
                    if not location:
                        raise gateway_error(
                            502,
                            "remoteFileRedirectInvalid",
                            "Remote file server returned a redirect without a location",
                        )
                    if redirect_count >= MAX_REDIRECTS:
                        raise gateway_error(
                            502,
                            "remoteFileRedirectLimitExceeded",
                            "Remote file exceeded the redirect limit",
                        )
                    current_url = urljoin(current_url, location)
                    continue

                if response.status_code == 404:
                    await response.aclose()
                    raise gateway_error(
                        422, "remoteFileNotFound", "Remote file server returned 404"
                    )
                if response.status_code in {401, 403}:
                    await response.aclose()
                    raise gateway_error(
                        422,
                        "remoteFileAccessDenied",
                        "Remote file server denied access",
                    )
                if response.status_code < 200 or response.status_code >= 300:
                    status_code = response.status_code
                    await response.aclose()
                    raise gateway_error(
                        502,
                        "remoteFileServerError",
                        f"Remote file server returned HTTP {status_code}",
                    )

                content_length = response.headers.get("content-length")
                if content_length:
                    try:
                        declared_size = int(content_length)
                    except ValueError:
                        declared_size = 0
                    if declared_size > MAX_REMOTE_FILE_BYTES:
                        await response.aclose()
                        raise gateway_error(
                            413,
                            "remoteFileTooLarge",
                            "Remote file exceeds the size limit",
                            maxBytes=MAX_REMOTE_FILE_BYTES,
                            actualBytes=declared_size,
                        )

                filename = filename_from_response(current_url, response)
                content_type = response.headers.get(
                    "content-type", "application/octet-stream"
                )
                temp_file = tempfile.NamedTemporaryFile(
                    mode="wb",
                    prefix=f"gateway-{request_id}-",
                    suffix=".part",
                    dir=DOWNLOAD_DIR,
                    delete=False,
                )
                temp_path = Path(temp_file.name)
                downloaded_size = 0
                try:
                    async for chunk in response.aiter_bytes(DOWNLOAD_CHUNK_BYTES):
                        if not chunk:
                            continue
                        downloaded_size += len(chunk)
                        if downloaded_size > MAX_REMOTE_FILE_BYTES:
                            raise gateway_error(
                                413,
                                "remoteFileTooLarge",
                                "Remote file exceeds the size limit",
                                maxBytes=MAX_REMOTE_FILE_BYTES,
                                actualBytes=downloaded_size,
                            )
                        temp_file.write(chunk)
                finally:
                    temp_file.close()
                    await response.aclose()

                if downloaded_size == 0:
                    raise gateway_error(
                        422, "emptyRemoteFile", "Remote file is empty"
                    )

                normalized_filename, effective_content_type = await asyncio.to_thread(
                    detect_file_type, temp_path, filename, content_type
                )
                logger.info(
                    "event=remoteDownloadComplete requestId=%s sourceHost=%s "
                    "sourceId=%s bytes=%d durationMs=%d",
                    request_id,
                    source_host,
                    source_id,
                    downloaded_size,
                    int((time.monotonic() - started) * 1000),
                )
                return DownloadedFile(
                    path=temp_path,
                    filename=normalized_filename,
                    content_type=effective_content_type,
                    size=downloaded_size,
                    source_host=source_host,
                    source_id=source_id,
                )
    except TimeoutError as exc:
        if temp_path is not None:
            await remove_temp_file(temp_path, request_id)
        raise gateway_error(
            504, "remoteFileTimeout", "Remote file download timed out"
        ) from exc
    except Exception:
        if temp_path is not None:
            await remove_temp_file(temp_path, request_id)
        raise

    raise gateway_error(502, "remoteFileUnavailable", "Remote file download failed")


def validate_pdf_page_count(downloaded: DownloadedFile) -> int | None:
    if downloaded.content_type != "application/pdf":
        return None
    try:
        page_count = len(PdfReader(str(downloaded.path), strict=False).pages)
    except Exception as exc:
        raise gateway_error(
            422,
            "unprocessableDocument",
            f"Cannot read PDF pages: {downloaded.filename}",
        ) from exc
    if page_count > MAX_PDF_PAGES:
        raise gateway_error(
            413,
            "pdfPageLimitExceeded",
            f"PDF 文件 {downloaded.filename} 共 {page_count} 页，超过 {MAX_PDF_PAGES} 页限制",
            fileName=downloaded.filename,
            maxPages=MAX_PDF_PAGES,
            actualPages=page_count,
        )
    return page_count


async def remove_temp_file(path: Path, request_id: str) -> None:
    try:
        await asyncio.to_thread(path.unlink, missing_ok=True)
        logger.info("event=tempFileRemoved requestId=%s", request_id)
    except OSError as exc:
        logger.warning("event=tempFileRemoveFailed requestId=%s error=%r", request_id, exc)


async def finish_streamed_response(
    upstream: httpx.Response,
    temp_path: Path,
    request_id: str,
) -> None:
    try:
        await upstream.aclose()
    finally:
        await remove_temp_file(temp_path, request_id)


def is_json_response(upstream: httpx.Response) -> bool:
    content_type = upstream.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json" or media_type.endswith("+json")


def format_public_timestamp(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(PUBLIC_TIMEZONE)
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


async def build_public_json_response(
    upstream: httpx.Response,
    temp_path: Path,
    request_id: str,
) -> Response:
    try:
        body = await upstream.aread()
        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            logger.warning(
                "event=upstreamJsonInvalid requestId=%s status=%d",
                request_id,
                upstream.status_code,
            )
            public_body = body
        else:
            if isinstance(payload, dict):
                payload.pop("status_url", None)
                payload.pop("result_url", None)
                for field in PUBLIC_TIME_FIELDS:
                    if field in payload:
                        payload[field] = format_public_timestamp(payload[field])
            public_body = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")

        return Response(
            content=public_body,
            status_code=upstream.status_code,
            headers=response_headers(upstream, body_transformed=True),
            media_type=None,
        )
    finally:
        try:
            await upstream.aclose()
        finally:
            await remove_temp_file(temp_path, request_id)


@app.post("/api/v1/mineru/parse")
async def file_parse(
    payload: MineruParseRequest,
    request: Request,
    _: Annotated[None, Depends(require_api_key)],
):
    request_id = request.state.request_id
    downloaded: DownloadedFile | None = None
    upstream: httpx.Response | None = None
    cleanup_deferred = False
    source_started = time.monotonic()
    try:
        downloaded = await download_remote_file(
            request.app.state.download_http,
            payload.file_url,
            request_id,
        )
        page_count = await asyncio.to_thread(validate_pdf_page_count, downloaded)
        logger.info(
            "event=documentValidated requestId=%s sourceHost=%s sourceId=%s bytes=%d pdfPages=%s",
            request_id,
            downloaded.source_host,
            downloaded.source_id,
            downloaded.size,
            page_count if page_count is not None else "na",
        )

        headers = {"X-Request-Id": request_id}
        if UPSTREAM_API_KEY:
            headers["Authorization"] = f"Bearer {UPSTREAM_API_KEY}"

        with downloaded.path.open("rb") as file_handle:
            upstream_request = request.app.state.http.build_request(
                "POST",
                f"{UPSTREAM_URL}/file_parse",
                headers=headers,
                data=payload.mineru_form_fields(),
                files=[
                    (
                        "files",
                        (downloaded.filename, file_handle, downloaded.content_type),
                    )
                ],
            )
            try:
                upstream_started = time.monotonic()
                upstream = await request.app.state.http.send(
                    upstream_request, stream=True
                )
            except httpx.HTTPError as exc:
                raise gateway_error(
                    502,
                    "upstreamUnavailable",
                    "MinerU service connection failed",
                ) from exc

        logger.info(
            "event=mineruResponse requestId=%s status=%d upstreamDurationMs=%d totalDurationMs=%d",
            request_id,
            upstream.status_code,
            int((time.monotonic() - upstream_started) * 1000),
            int((time.monotonic() - source_started) * 1000),
        )
        if is_json_response(upstream):
            cleanup_deferred = True
            return await build_public_json_response(
                upstream,
                downloaded.path,
                request_id,
            )

        cleanup_deferred = True
        return StreamingResponse(
            upstream.aiter_raw(),
            status_code=upstream.status_code,
            headers=response_headers(upstream),
            media_type=None,
            background=BackgroundTask(
                finish_streamed_response,
                upstream,
                downloaded.path,
                request_id,
            ),
        )
    finally:
        if not cleanup_deferred:
            if upstream is not None:
                await upstream.aclose()
            if downloaded is not None:
                await remove_temp_file(downloaded.path, request_id)
