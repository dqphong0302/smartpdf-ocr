import hashlib
import io
import os
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ["SMART_PDF_ADMIN_USER"] = "test-admin"
os.environ["SMART_PDF_ADMIN_PASSWORD"] = "test-password-long"  # pragma: allowlist secret
os.environ["OCR_API_KEY"] = "test-api-key-long"  # pragma: allowlist secret
os.environ["OPENAI_BASE_URL"] = "https://openai.example.test/v1"
os.environ["OPENAI_API_KEY"] = "test-openai-key-long"  # pragma: allowlist secret
os.environ["CORS_ORIGINS"] = "https://smartpdf.example.test"
os.environ["COOKIE_SECURE"] = "true"
os.environ["ENABLE_API_DOCS"] = "false"
os.environ["LATEX_COMPILE_ENABLED"] = "false"

import auth
import database
import main
from latex_compiler import LatexCompileError, _safe_extract_target, prepare_latex_workspace
from ocr_engine import sanitize_ocr_html


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "data" / "test.db"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(database, "DB_PATH", db_path)
    monkeypatch.setattr(main, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(main, "OCR_API_KEY", "test-api-key-long")
    main.job_manager._jobs.clear()
    main.job_manager._websockets.clear()
    main._api_jobs.clear()
    main._batch_jobs.clear()
    database.init_db()
    auth.init_auth_tables()
    auth.seed_default_user("test-admin", "test-password-long")
    with TestClient(main.app, base_url="https://smartpdf.example.test") as test_client:
        yield test_client


def test_public_health_is_minimal_and_hardened(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert set(response.json()) == {"status", "service", "version"}
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in response.headers["content-security-policy"]
    assert client.get("/docs").status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/api/jobs",
        "/api/jobs/not-a-job",
        "/api/thumbnail/not-a-job/1",
        "/api/extracted-images/not-a-job/file.png",
        "/api/download/not-a-job",
    ],
)
def test_job_content_requires_login(client, path):
    assert client.get(path).status_code == 401


def test_login_uses_secure_cookie_and_unlocks_jobs(client):
    response = client.post(
        "/api/auth/login",
        json={"username": "test-admin", "password": "test-password-long"},  # pragma: allowlist secret
    )
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "secure" in cookie
    assert "samesite=lax" in cookie
    assert client.get("/api/jobs").status_code == 200


def test_programmatic_routes_require_api_key(client):
    assert client.post(
        "/api/v1/ocr",
        files={"file": ("test.pdf", b"not-a-pdf", "application/pdf")},
    ).status_code == 401
    assert client.get("/api/health/details").status_code == 401
    response = client.get(
        "/api/health/details", headers={"X-API-Key": "test-api-key-long"}
    )
    assert response.status_code == 200
    assert response.json()["checks"]["vision"]["ok"] is True


def test_api_result_survives_memory_cache_loss(client):
    now = main.time.time()
    database.save_api_job(
        "durable-job",
        {
            "filename": "durable.pdf",
            "filepath": "",
            "status": "completed",
            "total_pages": 1,
            "completed_pages": 1,
            "selected_pages": [1],
            "method": "digital",
            "pages": {
                "1": {
                    "text": "durable text",
                    "html_text": "<p>durable text</p>",
                    "method": "digital",
                    "confidence": 100,
                }
            },
            "html_result": "<html><body>durable text</body></html>",
            "created_at": now,
            "started_at": now,
            "completed_at": now,
            "expires_at": now + 3600,
            "error": None,
        },
    )
    main._api_jobs.clear()

    response = client.get(
        "/api/v1/ocr/durable-job",
        headers={"X-API-Key": "test-api-key-long"},
    )
    assert response.status_code == 200
    assert "durable text" in response.text


def test_restart_reconciliation_and_active_elapsed(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "recovery.db")
    database.init_db()
    conn = database._get_conn()
    now = main.time.time()
    conn.execute(
        """
        INSERT INTO jobs (
            job_id, filename, filepath, status, total_pages, selected_pages,
            created_at, started_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("ui-active", "active.pdf", "", "processing", 1, "[1]", now - 10, now - 5),
    )
    conn.execute(
        """
        INSERT INTO api_jobs (
            job_id, filename, status, total_pages, created_at
        ) VALUES (?, ?, ?, ?, ?)
        """,
        ("api-active", "active.pdf", "processing", 1, now),
    )
    conn.commit()
    conn.close()

    active = database.list_jobs_from_db()[0]
    assert active["elapsed_time"] >= 0
    recovered = database.reconcile_interrupted_jobs("restart test")
    assert recovered == {"ui": 1, "api": 1, "batch": 0}
    assert database.load_job_dict("ui-active")["status"] == "interrupted"
    assert database.load_api_job("api-active")["status"] == "interrupted"


def test_latex_is_disabled_by_default(client):
    response = client.post(
        "/api/v1/latex/compile",
        headers={"X-API-Key": "test-api-key-long"},
        files={"file": ("main.tex", b"hello", "text/plain")},
    )
    assert response.status_code == 503


def test_filename_and_html_sanitization():
    assert main.safe_upload_name("../../report.pdf", {".pdf"}) == "report.pdf"
    with pytest.raises(main.HTTPException):
        main.safe_upload_name("report.exe", {".pdf"})
    cleaned = sanitize_ocr_html('<p onclick="x()">safe</p><script>alert(1)</script>')
    assert "onclick" not in cleaned
    assert "<script" not in cleaned
    assert "safe" in cleaned


def test_argon2_and_legacy_password_verification():
    encoded = auth._hash_password("strong-password")
    assert encoded.startswith("$argon2id$")
    assert auth._verify_password("strong-password", encoded)
    salt = "legacy-salt"
    legacy = f"{salt}:{hashlib.sha256(f'{salt}:strong-password'.encode()).hexdigest()}"
    assert auth._verify_password("strong-password", legacy)
    assert not auth._verify_password("wrong", legacy)


def test_zip_traversal_is_rejected(tmp_path):
    with pytest.raises(LatexCompileError):
        _safe_extract_target(tmp_path, "../outside.tex")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../outside.tex", "bad")
    with pytest.raises(LatexCompileError):
        prepare_latex_workspace(tmp_path / "job", "project.zip", buffer.getvalue(), "main.tex")


def _make_sample_pdf(path: Path, text: str = "Hello Smart PDF") -> None:
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


def test_job_recovers_from_sqlite_after_memory_loss_and_translated_pdf_isolated(client, tmp_path):
    client.post(
        "/api/auth/login",
        json={"username": "test-admin", "password": "test-password-long"},  # pragma: allowlist secret
    )
    pdf_a = tmp_path / "book.pdf"
    _make_sample_pdf(pdf_a, "Book A")
    with open(pdf_a, "rb") as fp:
        r1 = client.post("/api/upload", files={"file": ("book.pdf", fp, "application/pdf")})
    assert r1.status_code == 200
    job_a = r1.json()["job_id"]

    with open(pdf_a, "rb") as fp:
        r2 = client.post("/api/upload", files={"file": ("book.pdf", fp, "application/pdf")})
    assert r2.status_code == 200
    job_b = r2.json()["job_id"]

    path_a = main._get_translated_pdf_path(job_a, main.UPLOAD_DIR, "book.pdf")
    path_b = main._get_translated_pdf_path(job_b, main.UPLOAD_DIR, "book.pdf")
    assert path_a != path_b
    _make_sample_pdf(path_a, "Translated A")
    _make_sample_pdf(path_b, "Translated B")

    # Simulate container restart (in-memory cache cleared)
    main.job_manager._jobs.clear()

    dl_a = client.get(f"/api/translate/{job_a}/download")
    assert dl_a.status_code == 200
    dl_via_export = client.get(f"/api/download/{job_a}?format=pdf")
    assert dl_via_export.status_code == 200

    # Deleting job_a removes its translated PDF without touching job_b
    assert client.delete(f"/api/jobs/{job_a}").status_code == 200
    assert not path_a.exists()
    assert path_b.exists()


def test_html_export_escapes_filename_and_thumbnail_bounds(client, tmp_path):
    client.post(
        "/api/auth/login",
        json={"username": "test-admin", "password": "test-password-long"},  # pragma: allowlist secret
    )
    pdf_path = tmp_path / "xss.pdf"
    _make_sample_pdf(pdf_path, "Safe content")
    with open(pdf_path, "rb") as fp:
        res = client.post(
            "/api/upload",
            files={"file": ('<img src=x onerror=alert(1)>.pdf', fp, "application/pdf")},
        )
    assert res.status_code == 200
    job_id = res.json()["job_id"]

    # Out-of-range thumbnail returns 404 rather than 500
    assert client.get(f"/api/thumbnail/{job_id}/99").status_code == 404

    # HTML export escapes filename
    job = main.job_manager.get_job(job_id)
    job.pages[1].status = main.PageStatus.COMPLETED
    job.pages[1].method = "digital"
    job.pages[1].text = "Safe content"
    job.pages[1].html_text = "<p>Safe content</p>"
    html_resp = client.get(f"/api/download/{job_id}?format=html")
    assert html_resp.status_code == 200
    assert "<img src=x onerror=alert(1)>" not in html_resp.text
    assert "&lt;img src=x onerror=alert(1)&gt;" in html_resp.text


def test_failed_upload_analysis_cleans_up_file(client):
    client.post(
        "/api/auth/login",
        json={"username": "test-admin", "password": "test-password-long"},  # pragma: allowlist secret
    )
    before = set(main.UPLOAD_DIR.iterdir())
    res = client.post(
        "/api/upload",
        files={"file": ("corrupt.pdf", b"not-a-valid-pdf", "application/pdf")},
    )
    assert res.status_code == 500
    after = set(main.UPLOAD_DIR.iterdir())
    assert after == before


def test_vision_batch_preserves_blank_page_without_fallback(monkeypatch):
    import asyncio

    import ocr_engine
    from PIL import Image

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "choices": [{"message": {"content": "<p>Page 1</p>===PAGE_BREAK==="}}],
                "usage": {"total_tokens": 100},
            }

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return FakeResp()

    monkeypatch.setattr(ocr_engine.httpx, "AsyncClient", FakeClient)

    async def fail_single(*args, **kwargs):
        raise AssertionError("Should not fall back to single-page vision calls")

    monkeypatch.setattr(ocr_engine, "_vision_ocr_unlimited", fail_single)

    img1 = Image.new("RGB", (50, 50), "white")
    img2 = Image.new("RGB", (50, 50), "white")
    results = asyncio.run(ocr_engine._vision_ocr_batch_unlimited([(1, img1), (2, img2)]))
    assert len(results) == 2
    assert results[0]["text"] == "Page 1"
    assert results[1]["text"] == ""
