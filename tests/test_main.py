import os
import sys
import unittest
from io import BytesIO
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from pypdf import PdfWriter


SERVICE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICE_DIR))
os.environ.update({
    "MODEL_GATEWAY_API_KEY": "test-api-key",
    "MINERU_UPSTREAM_URL": "http://127.0.0.1:18092",
    "MINERU_MAX_PDF_PAGES": "40",
})

from app import main as app_module  # noqa: E402


class AsyncChunks(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b'{"results":{"report":{"md_content":"ok"}}}'

    async def aclose(self):
        return None


class FakeHttpClient:
    def __init__(self):
        self.last_request = None
        self.last_body = b""

    def build_request(self, method, url, **kwargs):
        with httpx.Client() as client:
            return client.build_request(method, url, **kwargs)

    async def send(self, request, stream=False):
        self.last_request = request
        self.last_body = request.read()
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=AsyncChunks(),
            request=request,
        )

    async def get(self, url, **kwargs):
        request = httpx.Request("GET", url)
        self.last_request = request
        return httpx.Response(200, json={"status": "healthy"}, request=request)


def pdf_bytes(page_count: int) -> bytes:
    writer = PdfWriter()
    for _ in range(page_count):
        writer.add_blank_page(width=595, height=842)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class MineruGatewayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client_context = TestClient(app_module.app, base_url="http://testserver")
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)

    @staticmethod
    def auth_headers(api_key="test-api-key"):
        return {"Authorization": f"Bearer {api_key}"}

    def setUp(self):
        self.original_http = self.client.app.state.http
        self.fake_http = FakeHttpClient()
        self.client.app.state.http = self.fake_http

    def tearDown(self):
        self.client.app.state.http = self.original_http

    def test_requires_valid_bearer_key(self):
        self.assertEqual(self.client.get("/models/mineru/health").status_code, 401)
        self.assertEqual(self.client.get("/models/mineru/health", headers=self.auth_headers("wrong")).status_code, 401)
        self.assertEqual(self.client.get("/models/mineru/health", headers=self.auth_headers()).status_code, 200)

    def test_public_model_paths_use_plain_segments(self):
        paths = [route.path for route in app_module.app.routes if route.path.startswith("/models/")]
        self.assertEqual(paths, ["/models/mineru/health", "/models/mineru/parse"])
        self.assertTrue(all("_" not in path and "-" not in path for path in paths))

    def test_forwards_multipart_without_forwarding_api_key(self):
        response = self.client.post(
            "/models/mineru/parse",
            headers=self.auth_headers(),
            files={"files": ("report.pdf", pdf_bytes(1), "application/pdf")},
            data={"backend": "hybrid-engine", "return_md": "true"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertEqual(str(self.fake_http.last_request.url), "http://127.0.0.1:18092/file_parse")
        self.assertIn("multipart/form-data", self.fake_http.last_request.headers["content-type"])
        self.assertNotIn("authorization", self.fake_http.last_request.headers)
        self.assertIn(b"hybrid-engine", self.fake_http.last_body)
        self.assertIn(b"report.pdf", self.fake_http.last_body)

    def test_injects_hybrid_engine_when_backend_is_omitted(self):
        response = self.client.post(
            "/models/mineru/parse",
            headers=self.auth_headers(),
            files={"files": ("report.pdf", pdf_bytes(1), "application/pdf")},
            data={"return_md": "true"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn(b"hybrid-engine", self.fake_http.last_body)

    def test_forwards_jpeg_without_pdf_page_validation(self):
        response = self.client.post(
            "/models/mineru/parse",
            headers=self.auth_headers(),
            files={"files": ("report.jpg", b"\xff\xd8\xff\xe0jpeg-test", "image/jpeg")},
            data={"return_md": "true", "return_content_list": "true"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNotNone(self.fake_http.last_request)
        self.assertIn(b"report.jpg", self.fake_http.last_body)
        self.assertIn(b"image/jpeg", self.fake_http.last_body)

    def test_accepts_40_pdf_pages(self):
        response = self.client.post(
            "/models/mineru/parse",
            headers=self.auth_headers(),
            files={"files": ("forty.pdf", pdf_bytes(40), "application/pdf")},
            data={"backend": "hybrid-engine"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNotNone(self.fake_http.last_request)

    def test_applies_limit_to_each_pdf_not_the_request_total(self):
        response = self.client.post(
            "/models/mineru/parse",
            headers=self.auth_headers(),
            files=[
                ("files", ("first.pdf", pdf_bytes(40), "application/pdf")),
                ("files", ("second.pdf", pdf_bytes(40), "application/pdf")),
            ],
            data={"backend": "hybrid-engine"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNotNone(self.fake_http.last_request)

    def test_rejects_pdf_above_40_pages(self):
        response = self.client.post(
            "/models/mineru/parse",
            headers=self.auth_headers(),
            files={"files": ("fortyone.pdf", pdf_bytes(41), "application/pdf")},
            data={"backend": "hybrid-engine"},
        )
        self.assertEqual(response.status_code, 413, response.text)
        self.assertEqual(response.json()["error"]["code"], "pdfPageLimitExceeded")
        self.assertEqual(response.json()["error"]["maxPages"], 40)
        self.assertEqual(response.json()["error"]["actualPages"], 41)
        self.assertEqual(
            response.json()["error"]["message"],
            "PDF 文件 fortyone.pdf 共 41 页，超过 40 页限制",
        )
        self.assertIsNone(self.fake_http.last_request)

    def test_rejects_server_url_and_other_backends(self):
        common = {
            "headers": self.auth_headers(),
            "files": {"files": ("report.pdf", pdf_bytes(1), "application/pdf")},
        }
        response = self.client.post(
            "/models/mineru/parse",
            data={"backend": "hybrid-http-client", "server_url": "http://example.com"},
            **common,
        )
        self.assertEqual(response.status_code, 400, response.text)
        response = self.client.post(
            "/models/mineru/parse",
            data={"server_url": ""},
            **common,
        )
        self.assertEqual(response.status_code, 400, response.text)
        response = self.client.post(
            "/models/mineru/parse",
            data={"backend": "pipeline"},
            **common,
        )
        self.assertEqual(response.status_code, 400, response.text)

    def test_rejects_missing_file_and_malformed_pdf(self):
        response = self.client.post(
            "/models/mineru/parse",
            headers=self.auth_headers(),
            data={"backend": "hybrid-engine"},
        )
        self.assertEqual(response.status_code, 422, response.text)

        response = self.client.post(
            "/models/mineru/parse",
            headers=self.auth_headers(),
            files={"files": ("broken.pdf", b"not-a-pdf", "application/pdf")},
            data={"backend": "hybrid-engine"},
        )
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIsNone(self.fake_http.last_request)


if __name__ == "__main__":
    unittest.main()
