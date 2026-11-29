"""Controlled disposable demo launcher for VaaniShield Payments Phase 2.

Creates an isolated temporary SQLite database outside the workspace, seeds
standard demo customer data plus the 10 synthetic multichannel payment
scenarios for Arjun Sharma (arjun@example.com), and launches FastAPI + Streamlit
without touching data/vaanishield.db.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

WORKSPACE = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _prepare_disposable_db(demo_db: Path, demo_password: str) -> dict[str, list[str]]:
    os.environ["VAANISHIELD_DEMO_DB_PATH"] = str(demo_db)
    os.environ["VAANISHIELD_SYNTHETIC_DEMO_MODE"] = "1"
    os.environ["VAANISHIELD_DEMO_ARJUN_PASSWORD"] = demo_password
    if str(WORKSPACE) not in sys.path:
        sys.path.insert(0, str(WORKSPACE))

    from services import database, seed_data
    from services.payment_fraud_scenarios import seed_synthetic_payment_scenarios

    database.initialize_database()
    seed_data.seed_database()
    conn = database.get_connection()
    try:
        row = conn.execute(
            """
            SELECT a.account_id
            FROM accounts a
            JOIN customers c ON c.customer_id = a.customer_id
            WHERE c.customer_key = ?
            LIMIT 1
            """,
            ("demo-arjun",),
        ).fetchone()
        if not row:
            raise RuntimeError("Demo customer demo-arjun account not found in disposable DB.")
        return seed_synthetic_payment_scenarios(conn, int(row["account_id"]))
    finally:
        conn.close()


def _http_json(
    opener: urllib.request.OpenerDirector,
    url: str,
    method: str = "GET",
    payload: dict | None = None,
) -> tuple[int, dict]:
    headers = {"Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with opener.open(req, timeout=20) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _verify_live_backend(backend_port: int, demo_password: str, scenarios: dict[str, list[str]]) -> None:
    base_url = f"http://127.0.0.1:{backend_port}"
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    deadline = time.time() + 25
    while time.time() < deadline:
        try:
            status, _ = _http_json(opener, f"{base_url}/health")
            if status == 200:
                break
        except Exception:
            time.sleep(0.4)
    else:
        raise RuntimeError("Live FastAPI backend did not become healthy in time.")

    status, login = _http_json(
        opener,
        f"{base_url}/api/v1/auth/demo/login",
        method="POST",
        payload={"email": "arjun@example.com", "password": demo_password},
    )
    assert status == 200 and login.get("customer_key") == "demo-arjun", f"Login failed: {login}"

    status, tx_list = _http_json(opener, f"{base_url}/api/v1/me/payments/transactions")
    assert status == 200
    assert tx_list["summary"]["synthetic_count"] >= 20, tx_list["summary"]
    assert tx_list["summary"]["unknown_method_count"] >= 1, tx_list["summary"]

    upi_ref = scenarios["RAPID_UPI_VELOCITY"][0]
    status, inv = _http_json(opener, f"{base_url}/api/v1/me/payments/transactions/{upi_ref}/investigation")
    assert status == 200
    assert inv["transaction"]["is_synthetic"] is True
    assert inv["assessment"]["is_confirmed_fraud"] is False
    assert inv["timeline"], "Expected chronological timeline"

    status, turn = _http_json(
        opener,
        f"{base_url}/api/v1/assistant/turns",
        method="POST",
        payload={
            "client_turn_id": str(uuid.uuid4()),
            "text": "Show me all suspicious payment activity.",
            "input_mode": "text",
            "output_mode": "text",
            "response_language": "en-IN",
        },
    )
    assert status == 200
    assert "Observed facts:" in turn["assistant_text"]
    assert "Inferred patterns:" in turn["assistant_text"]
    assert "No bank, payment network, or beneficiary has been contacted." in turn["assistant_text"]
    print(
        f"LIVE_BACKEND_VERIFIED port={backend_port} "
        f"synthetic_count={tx_list['summary']['synthetic_count']} "
        f"unknown_count={tx_list['summary']['unknown_method_count']} "
        f"upi_severity={inv['assessment']['severity']} score={inv['assessment']['risk_score']}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run VaaniShield with a disposable synthetic payment fraud demo DB.")
    parser.add_argument("--backend-port", type=int, default=8000)
    parser.add_argument("--frontend-port", type=int, default=8501)
    parser.add_argument("--verify-live-api", action="store_true", help="Start live FastAPI, verify API + Vaani AI path, and exit.")
    args = parser.parse_args()

    tmpdir = Path(tempfile.mkdtemp(prefix="vaanishield_payment_demo_"))
    demo_db = tmpdir / "vaanishield_payment_demo.db"
    demo_password = os.getenv("VAANISHIELD_DEMO_ARJUN_PASSWORD", "").strip() or f"Demo-{secrets.token_urlsafe(12)}"

    procs: list[subprocess.Popen] = []
    try:
        scenarios = _prepare_disposable_db(demo_db, demo_password)
        env = os.environ.copy()
        env["VAANISHIELD_DEMO_DB_PATH"] = str(demo_db)
        env["VAANISHIELD_SYNTHETIC_DEMO_MODE"] = "1"
        env["VAANISHIELD_DEMO_ARJUN_PASSWORD"] = demo_password

        backend_port = _free_port() if args.verify_live_api else args.backend_port
        env["VAANISHIELD_API_URL"] = f"http://127.0.0.1:{backend_port}"

        backend_cmd = [
            sys.executable, "-m", "uvicorn", "backend.main:app",
            "--host", "127.0.0.1", "--port", str(backend_port),
        ]
        procs.append(subprocess.Popen(backend_cmd, cwd=str(WORKSPACE), env=env))

        if args.verify_live_api:
            _verify_live_backend(backend_port, demo_password, scenarios)
            return 0

        frontend_cmd = [
            sys.executable, "-m", "streamlit", "run", "frontend/app.py",
            "--server.port", str(args.frontend_port), "--server.headless", "true",
        ]
        procs.append(subprocess.Popen(frontend_cmd, cwd=str(WORKSPACE), env=env))

        print(f"Disposable demo DB: {demo_db}")
        print(f"Demo login: arjun@example.com | password: {demo_password}")
        print(f"Backend:  http://127.0.0.1:{backend_port}")
        print(f"Frontend: http://127.0.0.1:{args.frontend_port}")
        print("Press Ctrl+C to shut down and remove the disposable demo database.")
        while all(p.poll() is None for p in procs):
            time.sleep(1.0)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
