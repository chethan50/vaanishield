"""Production deployment settings: config checks, CORS, headers, limits, demo mode."""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import production
from services import database
from services import rate_limiter

ROOT = Path(__file__).resolve().parent.parent
GOOD_PROD_ENV = {
    "VAANISHIELD_ENV": "production",
    "VAANISHIELD_DEMO_SESSION_SECRET": "x" * 48,
    "VAANISHIELD_DEMO_COOKIE_SECURE": "true",
    "VAANISHIELD_ENABLE_DEMO_SESSION": "false",
    "VAANISHIELD_CORS_ORIGINS": "",
}


class ProductionConfigTests(unittest.TestCase):
    def test_development_is_unchanged(self):
        with patch.dict(os.environ, {"VAANISHIELD_ENV": "development", "VAANISHIELD_CORS_ORIGINS": ""}):
            self.assertFalse(production.is_production())
            self.assertIn("http://localhost:8501", production.cors_origins())
            self.assertTrue(production.docs_enabled())
            production.check_startup_config()          # never raises outside production

    def test_good_production_config_starts(self):
        with patch.dict(os.environ, GOOD_PROD_ENV):
            self.assertEqual(production.config_problems(), [])
            production.check_startup_config()
            self.assertEqual(production.cors_origins(), [])
            self.assertFalse(production.docs_enabled())

    def test_unsafe_production_config_refuses_to_start(self):
        for key, value in (
            ("VAANISHIELD_DEMO_SESSION_SECRET", "short"),
            ("VAANISHIELD_DEMO_SESSION_SECRET", "replace_with_a_long_random_secret_value_here_ok"),
            ("VAANISHIELD_DEMO_COOKIE_SECURE", "false"),
            ("VAANISHIELD_ENABLE_DEMO_SESSION", "true"),
            ("VAANISHIELD_CORS_ORIGINS", "*"),
        ):
            with self.subTest(key=key, value=value), patch.dict(os.environ, {**GOOD_PROD_ENV, key: value}):
                with self.assertRaises(RuntimeError):
                    production.check_startup_config()

    def test_cors_never_allows_a_wildcard(self):
        with patch.dict(os.environ, {"VAANISHIELD_CORS_ORIGINS": "https://a.example, *, https://b.example/"}):
            self.assertEqual(production.cors_origins(), ["https://a.example", "https://b.example"])

    def test_request_size_limit_setting(self):
        with patch.dict(os.environ, {"VAANISHIELD_MAX_REQUEST_BYTES": "abc"}):
            self.assertEqual(production.max_request_bytes(), production.DEFAULT_MAX_REQUEST_BYTES)
        with patch.dict(os.environ, {"VAANISHIELD_MAX_REQUEST_BYTES": "1000"}):
            self.assertEqual(production.max_request_bytes(), 1000)


class PublicDemoModeTests(unittest.TestCase):
    def test_demo_passwords_and_otp_preview_follow_public_demo_flag(self):
        with patch.dict(os.environ, {"VAANISHIELD_ENV": "development", "VAANISHIELD_PUBLIC_DEMO": ""}):
            self.assertTrue(database.demo_conveniences_allowed())
        with patch.dict(os.environ, {"VAANISHIELD_ENV": "production", "VAANISHIELD_PUBLIC_DEMO": ""}):
            self.assertFalse(database.demo_conveniences_allowed())
        with patch.dict(os.environ, {"VAANISHIELD_ENV": "production", "VAANISHIELD_PUBLIC_DEMO": "true",
                                     "VAANISHIELD_DEMO_ARJUN_PASSWORD": "demo-pass-123"}):
            self.assertTrue(database.demo_conveniences_allowed())
            password_hash = database.get_configured_demo_password_hash("demo-arjun")
            self.assertTrue(database.verify_password("demo-pass-123", password_hash))

    def test_passwordless_session_stays_off_in_production_even_for_public_demo(self):
        from backend.auth import is_demo_session_enabled
        with patch.dict(os.environ, {"VAANISHIELD_ENV": "production", "VAANISHIELD_PUBLIC_DEMO": "true",
                                     "VAANISHIELD_ENABLE_DEMO_SESSION": "true"}):
            self.assertFalse(is_demo_session_enabled())


class ForwardedForTests(unittest.TestCase):
    class _Req:
        def __init__(self, xff, host="10.0.0.9"):
            self.headers = {"x-forwarded-for": xff} if xff is not None else {}
            self.client = type("C", (), {"host": host})()

    def test_client_written_addresses_are_not_trusted(self):
        with patch.dict(os.environ, {"VAANISHIELD_TRUSTED_PROXY_HOPS": "1"}):
            # The client sent "1.2.3.4"; the proxy appended the real address.
            self.assertEqual(rate_limiter.extract_client_key(self._Req("1.2.3.4, 203.0.113.7")), "203.0.113.7")
            self.assertEqual(rate_limiter.extract_client_key(self._Req("203.0.113.7")), "203.0.113.7")
        with patch.dict(os.environ, {"VAANISHIELD_TRUSTED_PROXY_HOPS": "0"}):
            self.assertEqual(rate_limiter.extract_client_key(self._Req("1.2.3.4")), "10.0.0.9")
        with patch.dict(os.environ, {"VAANISHIELD_TRUSTED_PROXY_HOPS": "2"}):
            self.assertEqual(rate_limiter.extract_client_key(self._Req("203.0.113.7")), "10.0.0.9")

    def test_rotating_fake_addresses_cannot_dodge_the_login_limit(self):
        from fastapi import HTTPException
        rate_limiter.reset_rate_limits()
        env = {"VAANISHIELD_TRUSTED_PROXY_HOPS": "1", "VAANISHIELD_AUTH_RATE_LIMIT": "3",
               "VAANISHIELD_RATE_LIMIT_ENABLED": "true"}
        with patch.dict(os.environ, env):
            with self.assertRaises(HTTPException) as caught:
                for n in range(5):
                    rate_limiter.enforce_rate_limit("auth", self._Req(f"9.9.9.{n}, 203.0.113.7"), subject="x@example.com")
            self.assertEqual(caught.exception.status_code, 429)
        rate_limiter.reset_rate_limits()


class ApiHardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from backend.main import app
        cls.client = TestClient(app)

    def test_security_headers_on_every_response(self):
        response = self.client.get("/")
        for name in ("X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy", "Content-Security-Policy"):
            self.assertIn(name, response.headers)
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        unauth = self.client.get("/api/v1/auth/demo/session")
        self.assertEqual(unauth.status_code, 401)
        self.assertEqual(unauth.headers["X-Content-Type-Options"], "nosniff")

    def test_health_checks_the_database(self):
        self.assertEqual(self.client.get("/health").json(), {"status": "healthy"})
        with patch("services.database.get_connection", side_effect=OSError("disk gone")):
            response = self.client.get("/health")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("disk gone", response.text)

    def test_oversized_bodies_are_rejected_before_reading(self):
        with patch.dict(os.environ, {"VAANISHIELD_MAX_REQUEST_BYTES": "1000"}):
            response = self.client.post("/api/v1/auth/demo/login", content=b"x" * 2000,
                                        headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 413)
        bad = self.client.post("/api/v1/auth/demo/login", content=b"{}",
                               headers={"Content-Type": "application/json", "Content-Length": "abc"})
        self.assertIn(bad.status_code, (400, 422))

    def test_disallowed_origin_gets_no_cors_grant(self):
        response = self.client.options("/api/v1/auth/demo/login", headers={
            "Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
        self.assertNotEqual(response.headers.get("access-control-allow-origin"), "https://evil.example")


class DeploymentFileTests(unittest.TestCase):
    def test_secrets_and_local_data_stay_out_of_the_image(self):
        ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
        for pattern in (".env", "*.db", "data/", "logs/", ".venv", ".git"):
            self.assertIn(pattern, ignored)

    def test_image_runs_unprivileged_and_pins_the_model(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("USER vaani", dockerfile)
        self.assertIn("sha256sum -c", dockerfile)
        self.assertIn("VAANISHIELD_ENV=production", dockerfile)

    def test_requirements_are_pinned(self):
        lines = [line.strip() for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.startswith("#")]
        self.assertTrue(lines)
        for line in lines:
            self.assertIn("==", line, line)

    def test_every_third_party_import_is_in_requirements(self):
        """A package installed locally but missing here breaks the deployed image."""
        import ast
        import sys

        import_names = {"PIL": "pillow", "docx": "python-docx", "dotenv": "python-dotenv",
                        "google": "google-genai", "multipart": "python-multipart"}
        own = {"backend", "services", "frontend", "scripts", "conftest", "sitecustomize"}
        required = {line.split("==")[0].strip().lower()
                    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
                    if "==" in line and not line.startswith("#")}
        missing = set()
        for folder in ("backend", "services", "frontend", "scripts"):
            for path in (ROOT / folder).rglob("*.py"):
                if path.name.startswith("test_") or "__pycache__" in path.parts:
                    continue
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
                    names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                             else [node.module] if isinstance(node, ast.ImportFrom) and node.module and node.level == 0
                             else [])
                    for name in names:
                        top = name.split(".")[0]
                        if top in sys.stdlib_module_names or top in own:
                            continue
                        if import_names.get(top, top).lower() not in required:
                            missing.add(f"{top} ({path.relative_to(ROOT)})")
        self.assertEqual(sorted(missing), [])

    def test_render_blueprint_keeps_secrets_out_of_git(self):
        blueprint = (ROOT / "render.yaml").read_text(encoding="utf-8")
        for key in ("GNANI_API_KEY", "GROQ_API_KEY", "VAANISHIELD_DEMO_ARJUN_PASSWORD"):
            block = blueprint.split(f"key: {key}", 1)[1].split("- key:", 1)[0]
            self.assertIn("sync: false", block, key)
        self.assertIn("generateValue: true", blueprint.split("VAANISHIELD_DEMO_SESSION_SECRET", 1)[1][:60])
        self.assertIn("numInstances: 1", blueprint)

    def test_api_runs_one_worker_and_ignores_client_forwarded_headers(self):
        script = (ROOT / "deploy" / "start-api.sh").read_text(encoding="utf-8")
        self.assertIn("--workers 1", script)
        self.assertIn("--no-proxy-headers", script)
        self.assertIn("seed_data --rich", script)

    def test_start_scripts_use_lf_line_endings(self):
        for name in ("start-api.sh", "start-web.sh"):
            self.assertNotIn(b"\r\n", (ROOT / "deploy" / name).read_bytes(), name)


if __name__ == "__main__":
    unittest.main()
