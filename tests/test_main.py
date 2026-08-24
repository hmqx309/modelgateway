import asyncio
import os
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from pypdf import PdfWriter


SERVICE_DIR = Path(__file__).resolve().parents[1]
TEST_DOWNLOAD_DIR = tempfile.TemporaryDirectory()
sys.path.insert(0, str(SERVICE_DIR))
os.environ.update(
    {
        "MODEL_GATEWAY_API_KEY": "test-api-key",
        "MINERU_UPSTREAM_URL": "http://127.0.0.1:18092",
        "MINERU_UPSTREAM_API_KEY": "upstream-api-key",
        "MINERU_MAX_PDF_PAGES": "40",
        "MODEL_GATEWAY_DOWNLOAD_DIR": TEST_DOWNLOAD_DIR.name,
        "MODEL_GATEWAY_LOG_DIR": "",
    }
)

from app import main as app_module  # noqa: E402


class AsyncChunks(httpx.AsyncByteStream):
    def __init__(self, content: bytes):
        self.content = content

    async def __aiter__(self):
        midpoint = max(1, len(self.content) // 2)
        yield self.content[:midpoint]
        yield self.content[midpoint:]

    async def aclose(self):
        return None


class SlowChunks(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"%PDF-"
        await asyncio.sleep(0.1)
        yield b"too-late"

    async def aclose(self):
        return None


class FakeUpstreamClient:
    def __init__(self):
        self.last_request = None
        self.last_body = b""
        self.response_content_type = "application/json"
        self.response_body = (
            b'{"task_id":"test-task","status":"completed",'
            b'"created_at":"2026-08-21T08:58:43.350885+00:00",'
            b'"started_at":"2026-08-21T08:58:43.351384+00:00",'
            b'"completed_at":"2026-08-21T08:58:44.338213+00:00",'
            b'"status_url":"http://127.0.0.1:18092/tasks/test-task",'
            b'"result_url":"http://127.0.0.1:18092/tasks/test-task/result",'
            b'"results":{"report":{"md_content":"ok"}}}'
        )

    def build_request(self, method, url, **kwargs):
        with httpx.Client() as client:
            return client.build_request(method, url, **kwargs)

    async def send(self, request, stream=False):
        self.last_request = request
        self.last_body = request.read()
        return httpx.Response(
            200,
            headers={
                "content-type": self.response_content_type,
                "X-MinerU-Task-Status-Url": (
                    "http://127.0.0.1:18092/tasks/test-task"
                ),
                "X-MinerU-Task-Result-Url": (
                    "http://127.0.0.1:18092/tasks/test-task/result"
                ),
            },
            stream=AsyncChunks(self.response_body),
            request=request,
        )

    async def get(self, url, **kwargs):
        request = httpx.Request("GET", url, headers=kwargs.get("headers"))
        self.last_request = request
        return httpx.Response(200, json={"status": "healthy"}, request=request)


class FakeDownloadClient:
    def __init__(self):
        self.responses: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.requested_urls: list[str] = []

    def add(
        self,
        url: str,
        content: bytes = b"",
        *,
        status: int = 200,
        content_type: str = "application/pdf",
        headers: dict[str, str] | None = None,
    ) -> None:
        response_headers = {"content-type": content_type}
        if headers:
            response_headers.update(headers)
        self.responses[url] = (status, response_headers, content)

    def build_request(self, method, url, **kwargs):
        return httpx.Request(method, url, headers=kwargs.get("headers"))

    async def send(self, request, stream=False):
        url = str(request.url)
        self.requested_urls.append(url)
        status, headers, content = self.responses.get(
            url,
            (404, {"content-type": "text/plain"}, b"not found"),
        )
        return httpx.Response(
            status,
            headers=headers,
            stream=AsyncChunks(content),
            request=request,
        )


class SlowDownloadClient:
    def build_request(self, method, url, **kwargs):
        return httpx.Request(method, url, headers=kwargs.get("headers"))

    async def send(self, request, stream=False):
        return httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            stream=SlowChunks(),
            request=request,
        )


def pdf_bytes(page_count: int) -> bytes:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=595, height=842)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


async def allow_test_url(url: str) -> tuple[str, str]:
    parsed = httpx.URL(url)
    return parsed.host, "test-source-id"


class MineruGatewayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client_context = TestClient(app_module.app, base_url="http://testserver")
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)
        TEST_DOWNLOAD_DIR.cleanup()

    @staticmethod
    def auth_headers(api_key="test-api-key"):
        return {"Authorization": f"Bearer {api_key}"}

    def setUp(self):
        self.original_http = self.client.app.state.http
        self.original_download_http = self.client.app.state.download_http
        self.original_validate_url = app_module.validate_remote_url
        self.fake_http = FakeUpstreamClient()
        self.fake_download_http = FakeDownloadClient()
        self.client.app.state.http = self.fake_http
        self.client.app.state.download_http = self.fake_download_http
        app_module.validate_remote_url = allow_test_url
        self.assertEqual(list(Path(TEST_DOWNLOAD_DIR.name).glob("gateway-*.part")), [])

    def tearDown(self):
        self.client.app.state.http = self.original_http
        self.client.app.state.download_http = self.original_download_http
        app_module.validate_remote_url = self.original_validate_url
        for path in Path(TEST_DOWNLOAD_DIR.name).glob("gateway-*.part"):
            path.unlink()

    def parse(self, payload: dict, **kwargs):
        return self.client.post(
            "/api/v1/mineru/parse",
            headers=self.auth_headers(),
            json=payload,
            **kwargs,
        )

    def add_pdf(self, url: str, pages: int) -> None:
        self.fake_download_http.add(url, pdf_bytes(pages))

    def assert_temp_files_cleaned(self):
        self.assertEqual(list(Path(TEST_DOWNLOAD_DIR.name).glob("gateway-*.part")), [])

    def test_requires_valid_bearer_key(self):
        self.assertEqual(self.client.get("/api/v1/mineru/health").status_code, 401)
        self.assertEqual(
            self.client.get(
                "/api/v1/mineru/health", headers=self.auth_headers("wrong")
            ).status_code,
            401,
        )
        response = self.client.get(
            "/api/v1/mineru/health", headers=self.auth_headers()
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.request.headers["authorization"], "Bearer test-api-key"
        )
        self.assertEqual(
            self.fake_http.last_request.headers["authorization"],
            "Bearer upstream-api-key",
        )

    def test_public_model_paths_use_plain_segments(self):
        paths = [
            route.path
            for route in app_module.app.routes
            if route.path.startswith(("/api/", "/models/"))
        ]
        self.assertEqual(paths, ["/api/v1/mineru/health", "/api/v1/mineru/parse"])
        self.assertTrue(all("_" not in path and "-" not in path for path in paths))

    def test_old_model_paths_are_not_available(self):
        parse_response = self.client.post(
            "/models/mineru/parse",
            headers=self.auth_headers(),
            json={"file_url": "https://files.example.com/report.pdf"},
        )
        health_response = self.client.get(
            "/models/mineru/health",
            headers=self.auth_headers(),
        )
        self.assertEqual(parse_response.status_code, 404, parse_response.text)
        self.assertEqual(health_response.status_code, 404, health_response.text)
        self.assertEqual(self.fake_download_http.requested_urls, [])

    def test_downloads_pdf_and_forwards_new_defaults_as_multipart(self):
        url = "https://files.example.com/report.pdf?signature=secret"
        self.add_pdf(url, 1)

        response = self.parse({"file_url": url})

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertIn("x-request-id", response.headers)
        public_payload = response.json()
        self.assertNotIn("status_url", public_payload)
        self.assertNotIn("result_url", public_payload)
        self.assertEqual(public_payload["task_id"], "test-task")
        self.assertEqual(public_payload["created_at"], "2026-08-21 16:58:43")
        self.assertEqual(public_payload["started_at"], "2026-08-21 16:58:43")
        self.assertEqual(public_payload["completed_at"], "2026-08-21 16:58:44")
        self.assertEqual(
            public_payload["results"]["report"]["md_content"], "ok"
        )
        self.assertNotIn("x-mineru-task-status-url", response.headers)
        self.assertNotIn("x-mineru-task-result-url", response.headers)
        self.assertEqual(
            str(self.fake_http.last_request.url),
            "http://127.0.0.1:18092/file_parse",
        )
        self.assertIn("multipart/form-data", self.fake_http.last_request.headers["content-type"])
        self.assertEqual(
            self.fake_http.last_request.headers["authorization"],
            "Bearer upstream-api-key",
        )
        self.assertNotIn(b"test-api-key", self.fake_http.last_body)
        self.assertIn(b'hybrid-engine', self.fake_http.last_body)
        self.assertIn(b'name="formula_enable"\r\n\r\nfalse', self.fake_http.last_body)
        self.assertIn(b'name="image_analysis"\r\n\r\nfalse', self.fake_http.last_body)
        self.assertIn(b'name="table_enable"\r\n\r\ntrue', self.fake_http.last_body)
        self.assertIn(b'name="return_content_list"\r\n\r\nfalse', self.fake_http.last_body)
        self.assertIn(b'report.pdf', self.fake_http.last_body)
        self.assert_temp_files_cleaned()

    def test_explicit_options_override_defaults(self):
        url = "http://files.example.com/chart.pdf"
        self.add_pdf(url, 1)
        response = self.parse(
            {
                "file_url": url,
                "effort": "high",
                "formula_enable": True,
                "image_analysis": True,
                "return_images": True,
                "start_page_id": 0,
                "end_page_id": 0,
            }
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn(b'name="effort"\r\n\r\nhigh', self.fake_http.last_body)
        self.assertIn(b'name="formula_enable"\r\n\r\ntrue', self.fake_http.last_body)
        self.assertIn(b'name="image_analysis"\r\n\r\ntrue', self.fake_http.last_body)

    def test_forwards_jpeg_without_pdf_page_validation(self):
        url = "https://files.example.com/download?id=1"
        self.fake_download_http.add(
            url,
            b"\xff\xd8\xff\xe0jpeg-test",
            content_type="application/octet-stream",
            headers={"content-disposition": 'attachment; filename="report.jpeg"'},
        )
        response = self.parse({"file_url": url})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn(b"report.jpg", self.fake_http.last_body)
        self.assertIn(b"image/jpeg", self.fake_http.last_body)
        self.assert_temp_files_cleaned()

    def test_accepts_40_pdf_pages(self):
        url = "https://files.example.com/forty.pdf"
        self.add_pdf(url, 40)
        response = self.parse({"file_url": url})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNotNone(self.fake_http.last_request)

    def test_rejects_pdf_above_40_pages_and_cleans_temp_file(self):
        url = "https://files.example.com/fortyone.pdf"
        self.add_pdf(url, 41)
        response = self.parse({"file_url": url})
        self.assertEqual(response.status_code, 413, response.text)
        self.assertEqual(response.json()["error"]["code"], "pdfPageLimitExceeded")
        self.assertEqual(response.json()["error"]["maxPages"], 40)
        self.assertEqual(response.json()["error"]["actualPages"], 41)
        self.assertIsNone(self.fake_http.last_request)
        self.assert_temp_files_cleaned()

    def test_rejects_multipart_missing_array_unknown_fields_and_bad_options(self):
        response = self.client.post(
            "/api/v1/mineru/parse",
            headers=self.auth_headers(),
            files={"files": ("report.pdf", pdf_bytes(1), "application/pdf")},
        )
        self.assertEqual(response.status_code, 400, response.text)

        for payload in (
            {},
            {"file_url": ["https://files.example.com/report.pdf"]},
            {"file_url": "https://files.example.com/report.pdf", "server_url": "http://x"},
            {"file_url": "https://files.example.com/report.pdf", "backend": "pipeline"},
            {"file_url": "https://files.example.com/report.pdf", "formula_enable": "false"},
            {
                "file_url": "https://files.example.com/report.pdf",
                "start_page_id": 2,
                "end_page_id": 1,
            },
        ):
            with self.subTest(payload=payload):
                response = self.parse(payload)
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual(response.json()["error"]["code"], "invalidRequest")
        self.assertEqual(self.fake_download_http.requested_urls, [])

    def test_rejects_non_http_and_blocked_urls(self):
        app_module.validate_remote_url = self.original_validate_url
        for url in (
            "file:///tmp/report.pdf",
            "ftp://files.example.com/report.pdf",
            "http://localhost/report.pdf",
            "http://127.0.0.1/report.pdf",
            "http://169.254.169.254/latest/meta-data",
        ):
            with self.subTest(url=url):
                response = self.parse({"file_url": url})
                self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.fake_download_http.requested_urls, [])

    def test_follows_redirect_and_downloads_target(self):
        first_url = "https://files.example.com/redirect"
        second_url = "https://cdn.example.com/report.pdf"
        self.fake_download_http.add(
            first_url,
            status=302,
            headers={"location": second_url},
            content_type="text/plain",
        )
        self.add_pdf(second_url, 1)
        response = self.parse({"file_url": first_url})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            self.fake_download_http.requested_urls, [first_url, second_url]
        )

    def test_rejects_remote_404(self):
        url = "https://files.example.com/missing.pdf"
        response = self.parse({"file_url": url})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "remoteFileNotFound")
        self.assert_temp_files_cleaned()

    def test_total_download_timeout_cleans_partial_file(self):
        original_timeout = app_module.DOWNLOAD_TOTAL_TIMEOUT
        self.client.app.state.download_http = SlowDownloadClient()
        try:
            app_module.DOWNLOAD_TOTAL_TIMEOUT = 0.01
            response = self.parse(
                {"file_url": "https://files.example.com/slow.pdf"}
            )
        finally:
            app_module.DOWNLOAD_TOTAL_TIMEOUT = original_timeout
        self.assertEqual(response.status_code, 504, response.text)
        self.assertEqual(response.json()["error"]["code"], "remoteFileTimeout")
        self.assert_temp_files_cleaned()

    def test_rejects_text_error_page_with_document_suffix(self):
        url = "https://files.example.com/report.jpg"
        self.fake_download_http.add(
            url,
            b"<html>error</html>",
            content_type="text/html",
        )
        response = self.parse({"file_url": url})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "unsupportedRemoteFile")
        self.assertIsNone(self.fake_http.last_request)
        self.assert_temp_files_cleaned()

    def test_rejects_declared_and_streamed_oversized_files(self):
        declared_url = "https://files.example.com/declared.pdf"
        self.fake_download_http.add(
            declared_url,
            headers={"content-length": str(app_module.MAX_REMOTE_FILE_BYTES + 1)},
        )
        response = self.parse({"file_url": declared_url})
        self.assertEqual(response.status_code, 413, response.text)
        self.assertEqual(response.json()["error"]["code"], "remoteFileTooLarge")

        original_limit = app_module.MAX_REMOTE_FILE_BYTES
        try:
            app_module.MAX_REMOTE_FILE_BYTES = 10
            streamed_url = "https://files.example.com/streamed.pdf"
            self.fake_download_http.add(streamed_url, b"%PDF-123456789")
            response = self.parse({"file_url": streamed_url})
        finally:
            app_module.MAX_REMOTE_FILE_BYTES = original_limit
        self.assertEqual(response.status_code, 413, response.text)
        self.assertEqual(response.json()["error"]["code"], "remoteFileTooLarge")
        self.assert_temp_files_cleaned()

    def test_rejects_malformed_pdf_and_cleans_temp_file(self):
        url = "https://files.example.com/broken.pdf"
        self.fake_download_http.add(url, b"not-a-pdf", content_type="application/pdf")
        response = self.parse({"file_url": url})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "unprocessableDocument")
        self.assertIsNone(self.fake_http.last_request)
        self.assert_temp_files_cleaned()

    def test_preserves_zip_response(self):
        url = "https://files.example.com/report.pdf"
        self.add_pdf(url, 1)
        self.fake_http.response_content_type = "application/zip"
        self.fake_http.response_body = b"PK\x03\x04test-zip-body"
        response = self.parse(
            {"file_url": url, "response_format_zip": True}
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/zip")
        self.assertEqual(response.content, b"PK\x03\x04test-zip-body")
        self.assertNotIn("x-mineru-task-status-url", response.headers)
        self.assertNotIn("x-mineru-task-result-url", response.headers)
        self.assert_temp_files_cleaned()

    def test_real_async_httpx_accepts_temp_file_multipart(self):
        captured_body = b""

        async def exercise_client():
            nonlocal captured_body

            async def handler(request: httpx.Request) -> httpx.Response:
                nonlocal captured_body
                captured_body = await request.aread()
                return httpx.Response(200, json={"ok": True})

            temp_path = Path(TEST_DOWNLOAD_DIR.name) / "httpx-upload-check.pdf"
            temp_path.write_bytes(b"%PDF-test")
            try:
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(handler)
                ) as client:
                    with temp_path.open("rb") as file_handle:
                        request = client.build_request(
                            "POST",
                            "http://upstream/file_parse",
                            data={"backend": "hybrid-engine"},
                            files=[
                                (
                                    "files",
                                    ("report.pdf", file_handle, "application/pdf"),
                                )
                            ],
                        )
                        response = await client.send(request, stream=True)
                        await response.aclose()
            finally:
                temp_path.unlink(missing_ok=True)

        asyncio.run(exercise_client())
        self.assertIn(b"report.pdf", captured_body)
        self.assertIn(b"%PDF-test", captured_body)


if __name__ == "__main__":
    unittest.main()
