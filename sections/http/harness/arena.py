#!/usr/bin/env python3
"""lang-arena-real-world :: HTTP/2+ TLS Real-World Mixed Production Harness.

Zero-dependency Python 3 orchestrator paired with grafana/k6 (Dockerized)
driving unified mixed production traffic over HTTPS + HTTP/2 (or HTTP/3).
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import hmac
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DOCKER_NETWORK = "lang-arena-http-net"
PG_CONTAINER = "lang-arena-http-pg"
PG_DSN_IN_NET = f"postgres://arena:arena@{PG_CONTAINER}:5432/arena?sslmode=disable"
JWT_SECRET = "arena-real-world-jwt-secret-key-2026"
K6_IMAGE = "grafana/k6:latest"

WEIGHT_RPS = 0.50
WEIGHT_P95 = 0.10
WEIGHT_MEM = 0.10
WEIGHT_LOC = 0.05
WEIGHT_GZIP = 0.25

SKIP_DIRS = {"vendor", "target", "node_modules", ".git", "dist", "bin", "build", ".cache"}
CODE_EXTS = {
    ".rs", ".go", ".valk", ".c", ".h", ".cpp", ".hpp", ".zig", ".py", ".ts", ".js",
    ".cs", ".java", ".kt", ".swift", ".nim", ".cr", ".v", ".odin", ".ex", ".exs", ".rb", ".php",
}
TEMPLATE_EXTS = {".html", ".jinja", ".jinja2", ".j2", ".hbs", ".ejs", ".tmpl", ".jet", ".twig"}
BRACKET_ONLY_CHARS = set("{}()[];, \t")

INSECURE_SSL_CTX = ssl._create_unverified_context()


def run_cmd(cmd: list[str], *, check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, text=True, capture_output=True, env=env)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"stdout:\n{proc.stdout.strip()}\nstderr:\n{proc.stderr.strip()}"
        )
    return proc


# ---------------------------------------------------------------------------
# TLS Cert & HS256 JWT helpers (stdlib + openssl)
# ---------------------------------------------------------------------------


def generate_tls_certs() -> Path:
    cert_dir = Path(tempfile.mkdtemp(prefix="arena-tls-"))
    cert_path = cert_dir / "cert.pem"
    key_path = cert_dir / "key.pem"
    run_cmd([
        "openssl", "req", "-x509", "-newkey", "ec",
        "-pkeyopt", "ec_paramgen_curve:prime256v1",
        "-keyout", str(key_path),
        "-out", str(cert_path),
        "-days", "1",
        "-nodes",
        "-subj", "/CN=localhost",
        "-addext", "subjectAltName=DNS:localhost,DNS:*.local,IP:127.0.0.1",
    ])
    os.chmod(cert_dir, 0o755)
    os.chmod(cert_path, 0o644)
    os.chmod(key_path, 0o644)
    return cert_dir


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def sign_jwt(customer_id: int, tier: str, exp: int, secret: str = JWT_SECRET, alg: str = "HS256") -> str:
    header = b64url(json.dumps({"alg": alg, "typ": "JWT"}, separators=(",", ":")).encode())
    payload = b64url(
        json.dumps({"sub": str(customer_id), "tier": tier, "exp": exp}, separators=(",", ":")).encode()
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    if alg == "none":
        return f"{header}.{payload}."
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header}.{payload}.{b64url(sig)}"


def write_k6_scripts_dir(k6_script_src: Path, count: int = 200) -> Path:
    tmp_dir = Path(tempfile.mkdtemp(prefix="arena-k6-"))
    os.chmod(tmp_dir, 0o755)
    shutil.copy2(k6_script_src, tmp_dir / "mixed_production.js")
    os.chmod(tmp_dir / "mixed_production.js", 0o644)

    exp = int(time.time()) + 3600
    tiers = ["standard", "plus", "vip"]
    lines = [sign_jwt(i, tiers[i % 3], exp) for i in range(1, count + 1)]
    tok_path = tmp_dir / "tokens.txt"
    tok_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(tok_path, 0o644)
    return tmp_dir


# ---------------------------------------------------------------------------
# SLOC counter (excluding libraries, blanks, comments, bracket-only lines)
# ---------------------------------------------------------------------------


def count_file_sloc(path: Path, is_template: bool) -> int:
    count = 0
    in_block = False
    in_html = False
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line:
                continue
            if in_block:
                idx = line.find("*/")
                if idx >= 0:
                    in_block = False
                    line = line[idx + 2 :].strip()
                    if not line:
                        continue
                else:
                    continue
            if in_html:
                idx = line.find("-->")
                if idx >= 0:
                    in_html = False
                    line = line[idx + 3 :].strip()
                    if not line:
                        continue
                else:
                    continue
            if is_template:
                if line.startswith("<!--"):
                    idx = line.find("-->")
                    if idx >= 0:
                        line = line[idx + 3 :].strip()
                        if not line:
                            continue
                    else:
                        in_html = True
                        continue
                if line.startswith("{#") and line.endswith("#}"):
                    continue
            if line.startswith("//"):
                continue
            if line.startswith("/*"):
                idx = line.find("*/", 2)
                if idx >= 0:
                    if not line[idx + 2 :].strip():
                        continue
                else:
                    in_block = True
                    continue
            if all(ch in BRACKET_ONLY_CHARS for ch in line):
                continue
            count += 1
    return count


def measure_entry_sloc(entry_dir: Path) -> dict[str, Any]:
    code_sloc = 0
    template_sloc = 0
    file_count = 0
    for root, dirs, files in os.walk(entry_dir):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fname in files:
            ext = Path(fname).suffix.lower()
            is_code = ext in CODE_EXTS
            is_tpl = ext in TEMPLATE_EXTS
            if not is_code and not is_tpl:
                continue
            sloc = count_file_sloc(Path(root) / fname, is_tpl)
            file_count += 1
            if is_code:
                code_sloc += sloc
            else:
                template_sloc += sloc
    return {
        "code_sloc": code_sloc,
        "template_sloc": template_sloc,
        "total_sloc": code_sloc + template_sloc,
        "file_count": file_count,
        "loc_score": 0.0,
    }


# ---------------------------------------------------------------------------
# Docker & PostgreSQL management
# ---------------------------------------------------------------------------


class DockerController:
    def __init__(self, db_init_sql: Path, cert_dir: Path, cpus: str, memory: str, host_port: int):
        self.db_init_sql = db_init_sql
        self.cert_dir = cert_dir
        self.cpus = cpus
        self.memory = memory
        self.host_port = host_port
        self.env = os.environ.copy()

    def ensure_network(self) -> None:
        if run_cmd(["docker", "network", "inspect", DOCKER_NETWORK], check=False, env=self.env).returncode == 0:
            return
        run_cmd(["docker", "network", "create", DOCKER_NETWORK], env=self.env)

    def remove_network(self) -> None:
        run_cmd(["docker", "network", "rm", DOCKER_NETWORK], check=False, env=self.env)

    def exec_sql(self, query: str) -> str:
        proc = run_cmd(
            [
                "docker", "exec", PG_CONTAINER,
                "psql", "-h", "127.0.0.1", "-U", "arena", "-d", "arena", "-t", "-A", "-c", query,
            ],
            env=self.env,
        )
        return proc.stdout.strip()

    def start_postgres(self) -> None:
        run_cmd(["docker", "rm", "-f", PG_CONTAINER], check=False, env=self.env)
        print("Starting PostgreSQL 17 (tmpfs) and seeding ~128k rows with production indexes...")
        run_cmd(
            [
                "docker", "run", "-d",
                "--name", PG_CONTAINER,
                "--network", DOCKER_NETWORK,
                "--shm-size=256m",
                "--tmpfs", "/var/lib/postgresql/data:rw,size=1g",
                "-e", "POSTGRES_USER=arena",
                "-e", "POSTGRES_PASSWORD=arena",
                "-e", "POSTGRES_DB=arena",
                "-v", f"{self.db_init_sql}:/docker-entrypoint-initdb.d/01-init.sql:ro",
                "postgres:17-alpine",
                "-c", "max_connections=300",
                "-c", "shared_buffers=256MB",
                "-c", "work_mem=16MB",
                "-c", "effective_cache_size=768MB",
                "-c", "synchronous_commit=on",
                "-c", "checkpoint_timeout=15min",
                "-c", "max_wal_size=2GB",
            ],
            env=self.env,
        )

        deadline = time.monotonic() + 90.0
        while time.monotonic() < deadline:
            try:
                if self.exec_sql("SELECT COUNT(*) FROM products;") == "8000":
                    print("PostgreSQL ready (8,000 products, 24,000 orders, 72,000 order_items, 20,000 reviews).")
                    return
            except Exception:
                pass
            time.sleep(0.4)
        raise RuntimeError(f"PostgreSQL did not become ready within 90s:\n{self.container_logs(PG_CONTAINER)}")

    def stop_postgres(self) -> None:
        run_cmd(["docker", "rm", "-f", PG_CONTAINER], check=False, env=self.env)

    def reset_database(self) -> None:
        sql = """
DELETE FROM reviews     WHERE id > (SELECT max_id FROM seed_watermarks WHERE table_name = 'reviews');
DELETE FROM order_items WHERE id > (SELECT max_id FROM seed_watermarks WHERE table_name = 'order_items');
DELETE FROM orders      WHERE id > (SELECT max_id FROM seed_watermarks WHERE table_name = 'orders');
SELECT setval(pg_get_serial_sequence('orders', 'id'),      (SELECT max_id FROM seed_watermarks WHERE table_name = 'orders'));
SELECT setval(pg_get_serial_sequence('order_items', 'id'), (SELECT max_id FROM seed_watermarks WHERE table_name = 'order_items'));
SELECT setval(pg_get_serial_sequence('reviews', 'id'),     (SELECT max_id FROM seed_watermarks WHERE table_name = 'reviews'));
"""
        self.exec_sql(sql)
        self.exec_sql("VACUUM ANALYZE orders, order_items, reviews;")
        self.exec_sql("CHECKPOINT;")

    def build_image(self, entry_dir: Path, tag: str) -> None:
        run_cmd(["docker", "build", "-t", tag, str(entry_dir)], env=self.env)

    def image_size_mb(self, tag: str) -> float:
        proc = run_cmd(["docker", "image", "inspect", "-f", "{{.Size}}", tag], check=False, env=self.env)
        if proc.returncode != 0:
            return 0.0
        try:
            return float(proc.stdout.strip()) / (1024 * 1024)
        except ValueError:
            return 0.0

    def start_entry(self, name: str, image_tag: str) -> None:
        run_cmd(["docker", "rm", "-f", name], check=False, env=self.env)
        run_cmd(
            [
                "docker", "run", "-d",
                "--name", name,
                "--network", DOCKER_NETWORK,
                "--cpus", self.cpus,
                "--memory", self.memory,
                "-p", f"127.0.0.1:{self.host_port}:8443",
                "-v", f"{self.cert_dir}:/certs:ro",
                "-e", "PORT=8443",
                "-e", "TLS_CERT=/certs/cert.pem",
                "-e", "TLS_KEY=/certs/key.pem",
                "-e", f"DATABASE_URL={PG_DSN_IN_NET}",
                "-e", f"JWT_SECRET={JWT_SECRET}",
                "-e", f"WORKERS={self.cpus}",
                image_tag,
            ],
            env=self.env,
        )

    def stop_container(self, name: str) -> None:
        run_cmd(["docker", "rm", "-f", name], check=False, env=self.env)

    def container_logs(self, name: str) -> str:
        proc = run_cmd(["docker", "logs", "--tail", "80", name], check=False, env=self.env)
        return (proc.stdout + "\n" + proc.stderr).strip()

    def sample_stats(self, name: str) -> tuple[float, float] | None:
        proc = run_cmd(
            ["docker", "stats", "--no-stream", "--format", "{{.CPUPerc}}|{{.MemUsage}}", name],
            check=False,
            env=self.env,
        )
        if proc.returncode != 0:
            return None
        parts = proc.stdout.strip().split("|")
        if len(parts) != 2:
            return None
        try:
            cpu = float(parts[0].strip().rstrip("%"))
            mem_used = parts[1].split("/")[0].strip()
            return cpu, parse_docker_mem_mb(mem_used)
        except ValueError:
            return None


def parse_docker_mem_mb(text: str) -> float:
    for suffix, mult in [
        ("GiB", 1024.0), ("MiB", 1.0), ("KiB", 1.0 / 1024.0),
        ("GB", 1000.0), ("MB", 1.0), ("kB", 1.0 / 1000.0), ("B", 1.0 / (1024.0 * 1024.0)),
    ]:
        if text.endswith(suffix):
            return float(text[: -len(suffix)].strip()) * mult
    return float(text)


# ---------------------------------------------------------------------------
# HTTPS helpers & Exhaustive Correctness + HTTP/2 + Security Suite
# ---------------------------------------------------------------------------


def http_req(
    method: str,
    url: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=INSECURE_SSL_CTX) as resp:
            hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, hdrs, resp.read()
    except urllib.error.HTTPError as err:
        hdrs = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
        return err.code, hdrs, err.read()


def wait_for_health(base_url: str, timeout: float = 45.0) -> float:
    start = time.monotonic()
    deadline = start + timeout
    while time.monotonic() < deadline:
        try:
            status, _, body = http_req("GET", f"{base_url}/health", timeout=2.0)
            if status == 200 and b'"ok"' in body:
                return (time.monotonic() - start) * 1000.0
        except Exception:
            pass
        time.sleep(0.05)
    raise RuntimeError(f"Timed out after {timeout}s waiting for GET {base_url}/health")


def assert_security_headers(hdrs: dict[str, str], expected_req_id: str | None = None) -> None:
    assert hdrs.get("x-content-type-options", "").lower() == "nosniff", f"missing nosniff header: {hdrs}"
    assert hdrs.get("x-frame-options", "").upper() == "DENY", f"missing X-Frame-Options DENY: {hdrs}"
    assert "strict-origin" in hdrs.get("referrer-policy", "").lower(), f"missing Referrer-Policy: {hdrs}"
    if expected_req_id:
        assert hdrs.get("x-request-id") == expected_req_id, f"X-Request-Id not echoed: {hdrs.get('x-request-id')!r}"
    else:
        assert hdrs.get("x-request-id"), f"missing generated X-Request-Id: {hdrs}"


def maybe_gunzip(hdrs: dict[str, str], body: bytes, require_gzip: bool = False) -> bytes:
    enc = hdrs.get("content-encoding", "").lower()
    if require_gzip:
        assert "gzip" in enc, f"expected Content-Encoding: gzip, got {enc!r} (headers={hdrs})"
    if "gzip" in enc:
        return gzip.decompress(body)
    return body


def verify_http2_tls(base_url: str) -> None:
    proc = run_cmd(["curl", "--http2", "-k", "-sS", "-o", "/dev/null", "-w", "%{http_version}", f"{base_url}/health"])
    ver = proc.stdout.strip()
    assert ver in ("2", "3"), f"HTTP/2 or HTTP/3 over TLS is REQUIRED by rules, but negotiated HTTP/{ver}"


def verify_entry(base_url: str, dc: DockerController) -> dict[str, int]:
    # 0. Verify HTTP/2 or HTTP/3 over TLS (ALPN h2/h3)
    verify_http2_tls(base_url)

    # 1. Health + Security Headers + X-Request-Id propagation & generation
    st, hdrs, body = http_req("GET", f"{base_url}/health", headers={"X-Request-Id": "verify-trace-001"})
    assert st == 200 and json.loads(body).get("status") == "ok", f"health failed: {st} {body!r}"
    assert_security_headers(hdrs, expected_req_id="verify-trace-001")

    st, hdrs, _ = http_req("GET", f"{base_url}/health")
    assert st == 200
    assert_security_headers(hdrs, expected_req_id=None)

    # 2. Cart Quote (routing + JSON parse/validate)
    p1 = json.dumps({
        "customer_tier": "vip",
        "items": [
            {"sku": "SKU-001", "qty": 2, "unit_price_cents": 2500, "taxable": True},
            {"sku": "SKU-002", "qty": 1, "unit_price_cents": 1500, "taxable": False},
        ],
    }).encode()
    st, hdrs, body = http_req("POST", f"{base_url}/api/cart/quote/us?coupon=SAVE10&currency=USD", p1, {"Content-Type": "application/json"})
    assert st == 200, f"cart quote us failed: {st} {body!r}"
    assert_security_headers(hdrs)
    q = json.loads(body)
    assert (
        q["region"] == "us" and q["currency"] == "USD" and q["item_count"] == 3
        and q["subtotal_cents"] == 6500 and q["discount_cents"] == 975
        and q["tax_cents"] == 350 and q["total_cents"] == 5875 and len(q["lines"]) == 2
    ), f"unexpected quote calc: {q}"

    st, _, _ = http_req("POST", f"{base_url}/api/cart/quote/mars", p1, {"Content-Type": "application/json"})
    assert st == 400, f"invalid region expected 400, got {st}"
    st, _, _ = http_req("POST", f"{base_url}/api/cart/quote/us", b'{"customer_tier":"standard","items":[]}', {"Content-Type": "application/json"})
    assert st == 400, f"empty items expected 400, got {st}"

    # 3. JWT Security Enforcement
    valid_jwt = sign_jwt(42, "vip", int(time.time()) + 3600)
    expired_jwt = sign_jwt(42, "vip", int(time.time()) - 300)
    bad_sig_jwt = sign_jwt(42, "vip", int(time.time()) + 3600, secret="wrong-secret")
    none_alg_jwt = sign_jwt(42, "vip", int(time.time()) + 3600, alg="none")

    for label, hdr in [
        ("missing", {}),
        ("expired", {"Authorization": f"Bearer {expired_jwt}"}),
        ("bad_sig", {"Authorization": f"Bearer {bad_sig_jwt}"}),
        ("alg_none", {"Authorization": f"Bearer {none_alg_jwt}"}),
    ]:
        st, _, _ = http_req("GET", f"{base_url}/api/account/orders", headers=hdr)
        assert st == 401, f"JWT check ({label}) on /api/account/orders expected 401, got {st}"
        st, _, _ = http_req("POST", f"{base_url}/api/orders", b'{"items":[{"product_id":1,"quantity":1}]}', headers={"Content-Type": "application/json", **hdr})
        assert st == 401, f"JWT check ({label}) on /api/orders expected 401, got {st}"

    # 4. Authenticated Account Orders (GET /api/account/orders + gzip)
    st, hdrs, raw = http_req(
        "GET",
        f"{base_url}/api/account/orders?limit=10",
        headers={"Authorization": f"Bearer {valid_jwt}", "Accept-Encoding": "gzip", "X-Request-Id": "acct-1"},
    )
    assert st == 200, f"account orders expected 200, got {st}: {raw!r}"
    assert_security_headers(hdrs, expected_req_id="acct-1")
    acct = json.loads(maybe_gunzip(hdrs, raw, require_gzip=False))
    assert acct["customer"]["id"] == 42 and acct["customer"]["email"] == "customer42@example.test", f"unexpected customer: {acct}"
    assert isinstance(acct["orders"], list) and len(acct["orders"]) >= 1, f"expected orders for customer 42: {acct}"

    # 5. Authenticated Transactional Multi-Table Insert (POST /api/orders)
    price1 = int(dc.exec_sql("SELECT price_cents FROM products WHERE id = 1;"))
    price21 = int(dc.exec_sql("SELECT price_cents FROM products WHERE id = 21;"))
    expected_total = price1 * 2 + price21
    before_reviews = int(dc.exec_sql("SELECT COUNT(*) FROM reviews WHERE product_id = 1;"))

    order_body = json.dumps({
        "items": [{"product_id": 1, "quantity": 2}, {"product_id": 21, "quantity": 1}],
        "review": {"product_id": 1, "rating": 5, "title": "Verification review", "body": "Persisted across tables."},
    }).encode()
    st, hdrs, body = http_req(
        "POST",
        f"{base_url}/api/orders",
        order_body,
        {"Content-Type": "application/json", "Authorization": f"Bearer {valid_jwt}"},
    )
    assert st == 201, f"create order expected 201, got {st}: {body!r}"
    assert_security_headers(hdrs)
    oresp = json.loads(body)
    assert (
        oresp["order_id"] > 24000 and oresp["customer_id"] == 42 and oresp["status"] == "confirmed"
        and oresp["item_count"] == 2 and oresp["total_cents"] == expected_total and oresp["review_created"] is True
    ), f"unexpected order response: {oresp} (expected total={expected_total})"

    items_cnt = int(dc.exec_sql(f"SELECT COUNT(*) FROM order_items WHERE order_id = {oresp['order_id']};"))
    assert items_cnt == 2, f"expected 2 order_items persisted, got {items_cnt}"
    after_reviews = int(dc.exec_sql("SELECT COUNT(*) FROM reviews WHERE product_id = 1;"))
    assert after_reviews == before_reviews + 1, f"review not persisted ({before_reviews} -> {after_reviews})"

    before_orders = int(dc.exec_sql("SELECT COUNT(*) FROM orders;"))
    bad_order = b'{"items":[{"product_id":1,"quantity":1},{"product_id":999999,"quantity":1}]}'
    st, _, _ = http_req(
        "POST",
        f"{base_url}/api/orders",
        bad_order,
        {"Content-Type": "application/json", "Authorization": f"Bearer {valid_jwt}"},
    )
    assert st == 404, f"missing product expected 404, got {st}"
    after_orders = int(dc.exec_sql("SELECT COUNT(*) FROM orders;"))
    assert before_orders == after_orders, f"tx rollback failed: {before_orders} -> {after_orders}"

    bad_rev = b'{"items":[{"product_id":1,"quantity":1}],"review":{"product_id":1,"rating":9,"title":"Bad","body":"x"}}'
    st, _, _ = http_req(
        "POST",
        f"{base_url}/api/orders",
        bad_rev,
        {"Content-Type": "application/json", "Authorization": f"Bearer {valid_jwt}"},
    )
    assert st == 400, f"bad review rating expected 400, got {st}"

    # 6. Catalog Report JSON API + gzip compression
    st, hdrs, raw = http_req(
        "GET",
        f"{base_url}/api/categories/electronics/report?min_price=1000&sort=price&page=1&limit=25",
        headers={"Accept-Encoding": "gzip", "X-Request-Id": "cat-json-1"},
    )
    assert st == 200, f"catalog report expected 200, got {st}"
    assert_security_headers(hdrs, expected_req_id="cat-json-1")
    json_gzip_bytes = len(raw)
    rep = json.loads(maybe_gunzip(hdrs, raw, require_gzip=True))
    assert rep["category"]["slug"] == "electronics" and rep["category"]["name"] == "Electronics"
    prods = rep["products"]
    assert len(prods) == 25 and prods[0]["sku"] == "SKU-000001"
    for i, p in enumerate(prods):
        assert p["price_cents"] >= 1000 and p["sku"] and p["merchant_name"]
        if i > 0:
            assert p["price_cents"] <= prods[i - 1]["price_cents"]

    st, _, _ = http_req("GET", f"{base_url}/api/categories/does-not-exist/report")
    assert st == 404, f"unknown category report expected 404, got {st}"

    # 7. Storefront HTML Page (6-table LATERAL query + layout templates + XSS escape + gzip)
    st, hdrs, raw = http_req(
        "GET",
        f"{base_url}/categories/electronics?sort=price&page=1&limit=25",
        headers={"Accept-Encoding": "gzip", "X-Request-Id": "cat-html-1"},
    )
    assert st == 200 and "text/html" in hdrs.get("content-type", "").lower()
    assert_security_headers(hdrs, expected_req_id="cat-html-1")
    html_gzip_bytes = len(raw)
    html = maybe_gunzip(hdrs, raw, require_gzip=True).decode("utf-8", errors="replace")
    assert "<!doctype html>" in html.lower() and "<header" in html and "<main" in html and "<footer" in html
    assert "Electronics" in html and "SKU-000001" in html
    assert 'Pro <USB-C> & "HDMI"' not in html, "HTML auto-escaping failed: raw <USB-C> found!"
    assert "Pro &lt;USB-C&gt; &amp;" in html
    assert html.count("<tr") >= 25

    st, _, _ = http_req("GET", f"{base_url}/categories/does-not-exist")
    assert st == 404, f"unknown category page expected 404, got {st}"

    return {
        "html_gzip_bytes": html_gzip_bytes,
        "json_gzip_bytes": json_gzip_bytes,
        "total_gzip_bytes": html_gzip_bytes + json_gzip_bytes,
    }


# ---------------------------------------------------------------------------
# Unified Mixed Production HTTP/2+TLS Benchmark via grafana/k6
# ---------------------------------------------------------------------------


def run_k6_phase(
    target_url: str,
    scripts_dir: Path,
    vus: int,
    duration_sec: int,
    phase: str,
    env: dict[str, str],
) -> dict[str, Any]:
    cmd = [
        "docker", "run", "--rm",
        "--network", DOCKER_NETWORK,
        "-v", f"{scripts_dir}:/scripts:ro",
        "-e", f"TARGET_URL={target_url}",
        "-e", f"VUS={vus}",
        "-e", f"WARMUP={duration_sec}s",
        "-e", f"DURATION={duration_sec}s",
        "-e", f"PHASE={phase}",
        K6_IMAGE,
        "run", "--quiet", "--no-color", "--no-usage-report",
        "/scripts/mixed_production.js",
    ]
    proc = run_cmd(cmd, env=env)
    for line in proc.stdout.splitlines():
        if line.startswith("ARENA_K6_JSON:"):
            return json.loads(line[len("ARENA_K6_JSON:") :])
    raise RuntimeError(f"k6 did not emit ARENA_K6_JSON:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")


def run_mixed_benchmark(
    target_url: str,
    scripts_dir: Path,
    container_name: str,
    dc: DockerController,
    vus: int,
    warmup_sec: int,
    duration_sec: int,
) -> dict[str, Any]:
    if warmup_sec > 0:
        run_k6_phase(target_url, scripts_dir, vus, warmup_sec, "warmup", dc.env)
        dc.reset_database()

    stop_ev = threading.Event()
    samples: list[tuple[float, float]] = []

    def sampler() -> None:
        while not stop_ev.is_set():
            s = dc.sample_stats(container_name)
            if s is not None:
                samples.append(s)
            stop_ev.wait(0.4)

    t = threading.Thread(target=sampler, daemon=True)
    t.start()
    try:
        raw = run_k6_phase(target_url, scripts_dir, vus, duration_sec, "measure", dc.env)
        end_s = dc.sample_stats(container_name)
        if end_s is not None:
            samples.append(end_s)
    finally:
        stop_ev.set()
        t.join(timeout=3.0)

    reqs = int(raw["requests"])
    check_fails = int(raw.get("check_failures", 0))
    err_rate = float(raw.get("error_rate", 0.0))
    if check_fails > 0 and reqs > 0:
        err_rate = max(err_rate, check_fails / (reqs * 2.0))

    avg_rss = sum(r for _, r in samples) / len(samples) if samples else 0.0
    peak_rss = max((r for _, r in samples), default=0.0)
    avg_cpu = sum(c for c, _ in samples) / len(samples) if samples else 0.0

    return {
        "requests": reqs,
        "check_failures": check_fails,
        "error_rate": err_rate,
        "duration_sec": float(duration_sec),
        "rps": float(raw["rps"]),
        "p50_ms": float(raw["p50_ms"]),
        "p95_ms": float(raw["p95_ms"]),
        "p99_ms": float(raw["p99_ms"]),
        "transfer_mb": float(raw.get("bytes", 0)) / (1024.0 * 1024.0),
        "bytes_per_req": (float(raw.get("bytes", 0)) / reqs) if reqs > 0 else 0.0,
        "avg_rss_mb": avg_rss,
        "peak_rss_mb": peak_rss,
        "avg_cpu_pct": avg_cpu,
    }


# ---------------------------------------------------------------------------
# Scoring, Persistence & Reporting
# ---------------------------------------------------------------------------


def compute_scores(report: dict[str, Any]) -> None:
    entries = report["entries"]
    valid = [e for e in entries if e["mixed"]["error_rate"] <= 0.001 and e["mixed"]["rps"] > 0]

    max_rps = max((e["mixed"]["rps"] for e in valid), default=0.0)
    min_p95 = min((e["mixed"]["p95_ms"] for e in valid if e["mixed"]["p95_ms"] > 0), default=0.0)
    min_rss = min((e["mixed"]["peak_rss_mb"] for e in valid if e["mixed"]["peak_rss_mb"] > 0), default=0.0)
    min_sloc = min((int(e["code"]["total_sloc"]) for e in entries if int(e["code"]["total_sloc"]) > 0), default=0)
    min_gzip = min(
        (int(e.get("gzip", {}).get("total_gzip_bytes", 0)) for e in valid if int(e.get("gzip", {}).get("total_gzip_bytes", 0)) > 0),
        default=0,
    )

    for e in entries:
        m = e["mixed"]
        sloc = int(e["code"]["total_sloc"])
        gz_total = int(e.get("gzip", {}).get("total_gzip_bytes", 0))
        ok = m["error_rate"] <= 0.001 and m["rps"] > 0

        rps_score = (m["rps"] / max_rps) * 100.0 if (ok and max_rps > 0) else 0.0
        p95_score = (min_p95 / m["p95_ms"]) * 100.0 if (ok and min_p95 > 0 and m["p95_ms"] > 0) else 0.0
        mem_score = (min_rss / m["peak_rss_mb"]) * 100.0 if (ok and min_rss > 0 and m["peak_rss_mb"] > 0) else 0.0
        loc_score = (min_sloc / sloc) * 100.0 if (min_sloc > 0 and sloc > 0) else 0.0
        gzip_score = (min_gzip / gz_total) * 100.0 if (ok and min_gzip > 0 and gz_total > 0) else 0.0

        e["code"]["loc_score"] = loc_score
        e["peak_rss_mb"] = m["peak_rss_mb"]
        e["scores"] = {
            "rps": rps_score,
            "p95": p95_score,
            "memory": mem_score,
            "loc": loc_score,
            "gzip": gzip_score,
        }
        e["final_score"] = (
            rps_score * WEIGHT_RPS
            + p95_score * WEIGHT_P95
            + mem_score * WEIGHT_MEM
            + loc_score * WEIGHT_LOC
            + gzip_score * WEIGHT_GZIP
        )

    entries.sort(key=lambda x: x["final_score"], reverse=True)


def format_leaderboard_table(report: dict[str, Any]) -> str:
    lines = [
        "| Rank | Entry | Stack | **Final** | **Mixed RPS (50%)** | p50 | **p95 (10%)** | p99 | **Peak RSS (10%)** | **SLOC (5%)** | **Gzip (25%)** | CPU | Startup |",
        "| ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for idx, e in enumerate(report["entries"], 1):
        m = e["mixed"]
        gz = int(e.get("gzip", {}).get("total_gzip_bytes", 0))
        lines.append(
            f"| {idx} | **{e['meta']['name']}** | {e['meta']['framework']} | **{e['final_score']:.1f}** "
            f"| **{m['rps']:.0f}/s** | {m['p50_ms']:.2f} ms | **{m['p95_ms']:.2f} ms** | {m['p99_ms']:.2f} ms "
            f"| **{m['peak_rss_mb']:.1f} MB** | {e['code']['total_sloc']} | {gz:,} B | {m['avg_cpu_pct']:.0f}% | {e['startup_ms']:.0f} ms |"
        )
    lines.append("")
    lines.append("_Note: **Gzip** — lower byte size is better (compressed HTML + JSON using each server's default compression level)._")
    return "\n".join(lines) + "\n"


def format_markdown_report(report: dict[str, Any]) -> str:
    cfg = report["config"]
    out = [
        "# lang-arena-real-world — HTTP/2+TLS Real-World Website Leaderboard\n",
        f"- **Updated:** {report['timestamp']}",
        f"- **Transport:** HTTPS with HTTP/2+ (`h2` ALPN verified on every request)",
        f"- **Workload:** Unified mixed production traffic (45% Storefront HTML+DB+gzip, 20% Catalog JSON+DB+gzip, 15% Cart Quote JSON, 10% JWT Account Orders+gzip, 10% JWT ACID Checkout)",
        f"- **Load Generator:** `grafana/k6` ({cfg['connections']} concurrent VUs, {cfg['warmup_sec']:.0f}s warmup + {cfg['duration_sec']:.0f}s measured)",
        f"- **Container Limits:** `{cfg['cpus']}` CPUs, `{cfg['memory']}` RAM (PostgreSQL 17 on tmpfs with `synchronous_commit=on`)",
        "- **Final Score:** `50% Mixed RPS` + `10% p95 Tail Latency` + `25% Gzip Size (HTML+JSON)` + `10% Peak RSS Memory` + `5% Lines of Code (SLOC)`\n",
        "## Overall Leaderboard\n",
        format_leaderboard_table(report),
        "## Score Breakdown & Packaging\n",
        "| Entry | RPS Score | p95 Score | Mem Score | LOC Score | Gzip Score | HTML gz | JSON gz | Code SLOC | Tpl SLOC | Total SLOC | Err % | Transfer | Image Size |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for e in report["entries"]:
        sc = e["scores"]
        c = e["code"]
        m = e["mixed"]
        gz = e.get("gzip", {})
        out.append(
            f"| {e['meta']['name']} | {sc['rps']:.1f} | {sc['p95']:.1f} | {sc['memory']:.1f} | {sc['loc']:.1f} | {sc.get('gzip', 0.0):.1f} "
            f"| {gz.get('html_gzip_bytes', 0):,} B | {gz.get('json_gzip_bytes', 0):,} B "
            f"| {c['code_sloc']} | {c['template_sloc']} | **{c['total_sloc']}** "
            f"| {m['error_rate'] * 100:.2f}% | {m['transfer_mb']:.1f} MB | {e['image_size_mb']:.1f} MB |"
        )
    return "\n".join(out) + "\n"


def save_entry_score(results_dir: Path, entry_res: dict[str, Any]) -> Path:
    scores_dir = results_dir / "scores"
    scores_dir.mkdir(parents=True, exist_ok=True)
    path = scores_dir / f"{entry_res['meta']['name']}.json"
    path.write_text(json.dumps(entry_res, indent=2) + "\n", encoding="utf-8")
    return path


def load_all_stored(results_dir: Path) -> list[dict[str, Any]]:
    scores_dir = results_dir / "scores"
    if not scores_dir.is_dir():
        return []
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(scores_dir.glob("*.json"))]


def update_root_readme(repo_root: Path, report: dict[str, Any]) -> None:
    readme = repo_root / "README.md"
    if not readme.is_file():
        return
    text = readme.read_text(encoding="utf-8")
    start_m = "<!-- SCORES:HTTP:START -->"
    end_m = "<!-- SCORES:HTTP:END -->"
    si = text.find(start_m)
    ei = text.find(end_m)
    if si < 0 or ei < 0 or ei <= si:
        return
    cfg = report["config"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    block = (
        f"{start_m}\n"
        f"_Updated {today} — Unified mixed production traffic over **HTTPS / HTTP/2** (`{cfg['cpus']}` CPUs, `{cfg['memory']}` RAM, {cfg['connections']} concurrent VUs, {cfg['duration_sec']:.0f}s via `k6`): 45% Storefront HTML+DB+gzip, 20% Catalog JSON+DB+gzip, 15% Cart Quote, 10% JWT Account Orders, 10% JWT ACID Checkout._\n\n"
        f"{format_leaderboard_table(report)}"
        f"{end_m}"
    )
    readme.write_text(text[:si] + block + text[ei + len(end_m) :], encoding="utf-8")


def publish_merged(repo_root: Path, results_dir: Path, rep_cfg: dict[str, Any], entries: list[dict[str, Any]], do_readme: bool) -> None:
    report = {
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "section": "http",
        "mode": "mixed_production_h2_tls",
        "load_generator": "k6",
        "traffic_mix": {
            "storefront_html_db_gzip": 0.45,
            "catalog_json_db_gzip": 0.20,
            "cart_quote_json": 0.15,
            "jwt_account_orders_gzip": 0.10,
            "jwt_acid_checkout": 0.10,
        },
        "weights": {
            "rps": WEIGHT_RPS,
            "p95": WEIGHT_P95,
            "memory": WEIGHT_MEM,
            "loc": WEIGHT_LOC,
            "gzip": WEIGHT_GZIP,
        },
        "config": rep_cfg,
        "entries": entries,
    }
    compute_scores(report)
    md = format_markdown_report(report)
    print("\n" + md)

    results_dir.mkdir(parents=True, exist_ok=True)
    latest_json = results_dir / "latest.json"
    latest_md = results_dir / "latest.md"
    latest_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    latest_md.write_text(md, encoding="utf-8")
    print(f"Saved persisted leaderboard:\n  JSON: {latest_json}\n  Markdown: {latest_md}")

    if do_readme:
        update_root_readme(repo_root, report)
        print("Updated scores table in README.md")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def discover_entries(entries_dir: Path, filter_names: list[str]) -> list[tuple[dict[str, Any], Path]]:
    wanted = set(filter_names)
    found: list[tuple[dict[str, Any], Path]] = []
    for d in sorted(entries_dir.iterdir()):
        if not d.is_dir():
            continue
        if wanted and d.name not in wanted:
            continue
        if not (d / "Dockerfile").is_file():
            continue
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        meta.setdefault("name", d.name)
        found.append((meta, d))
    if not found:
        raise RuntimeError(f"No matching entries found in {entries_dir}")
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description="lang-arena-real-world HTTP/2+TLS Mixed Production Harness")
    parser.add_argument("command", choices=["run-all", "verify", "recompute"])
    parser.add_argument("--entries", default="", help="Comma-separated list of entry names (default: all)")
    parser.add_argument("--cpus", default="4", help="Docker --cpus limit (default: 4)")
    parser.add_argument("--memory", default="1g", help="Docker --memory limit (default: 1g)")
    parser.add_argument("--connections", type=int, default=64, help="k6 concurrent VUs (default: 64)")
    parser.add_argument("--warmup", type=int, default=4, help="Warmup seconds (default: 4)")
    parser.add_argument("--duration", type=int, default=15, help="Measured seconds (default: 15)")
    parser.add_argument("--port", type=int, default=18443, help="Host port mapped to container 8443 (default: 18443)")
    parser.add_argument("--keep-db", action="store_true", help="Keep PostgreSQL container running after finishing")
    parser.add_argument("--skip-build", action="store_true", help="Skip docker build (reuse existing image)")
    parser.add_argument("--no-readme", action="store_true", help="Do not update README.md scores table")
    args = parser.parse_args()

    harness_dir = Path(__file__).resolve().parent
    http_root = harness_dir.parent
    repo_root = http_root.parent.parent
    entries_dir = http_root / "entries"
    results_dir = http_root / "results"
    db_init_sql = http_root / "db" / "init.sql"
    k6_script = harness_dir / "k6" / "mixed_production.js"

    if args.command == "recompute":
        stored = load_all_stored(results_dir)
        if not stored:
            sys.exit(f"No stored scores found in {results_dir / 'scores'}")
        for item in stored:
            edir = entries_dir / item["meta"]["name"]
            if edir.is_dir():
                item["code"] = measure_entry_sloc(edir)
                save_entry_score(results_dir, item)
        publish_merged(repo_root, results_dir, stored[0]["config"], stored, not args.no_readme)
        return

    filter_names = [s.strip() for s in args.entries.split(",") if s.strip()]
    entries = discover_entries(entries_dir, filter_names)

    print("=== lang-arena-real-world :: HTTP/2+TLS Real-World Mixed Production Website ===")
    print(
        f"Entries: {len(entries)} | Limits: {args.cpus} CPUs, {args.memory} RAM "
        f"| k6: {args.connections} VUs ({args.warmup}s warmup + {args.duration}s measured)\n"
    )

    cert_dir = generate_tls_certs()
    scripts_dir = write_k6_scripts_dir(k6_script, 200)
    dc = DockerController(db_init_sql, cert_dir, args.cpus, args.memory, args.port)
    dc.ensure_network()
    dc.start_postgres()

    rep_cfg = {
        "cpus": args.cpus,
        "memory": args.memory,
        "threads": 4,
        "connections": args.connections,
        "warmup_sec": float(args.warmup),
        "duration_sec": float(args.duration),
    }
    host_url = f"https://127.0.0.1:{args.port}"

    try:
        for meta, entry_dir in entries:
            name = meta["name"]
            print("\n" + "-" * 64)
            print(f"Entry: {name} ({meta['language']} {meta['version']} — {meta['framework']})")
            print("-" * 64)

            code_stats = measure_entry_sloc(entry_dir)
            print(
                f"      SLOC: {code_stats['total_sloc']} total "
                f"({code_stats['code_sloc']} code + {code_stats['template_sloc']} templates "
                f"across {code_stats['file_count']} files, excluding libraries/blanks/brackets)"
            )

            entry_res: dict[str, Any] = {
                "meta": meta,
                "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "config": rep_cfg,
                "build_time_sec": 0.0,
                "image_size_mb": 0.0,
                "startup_ms": 0.0,
                "verified": False,
                "code": code_stats,
                "mixed": {},
                "peak_rss_mb": 0.0,
                "scores": {},
                "final_score": 0.0,
            }

            image_tag = f"lang-arena-http-{name}:latest"
            if not args.skip_build:
                print(f"[1/4] Building Docker image {image_tag}...")
                t0 = time.monotonic()
                dc.build_image(entry_dir, image_tag)
                entry_res["build_time_sec"] = time.monotonic() - t0
            entry_res["image_size_mb"] = dc.image_size_mb(image_tag)

            dc.reset_database()
            container_name = f"lang-arena-http-entry-{name}"
            print(f"[2/4] Starting container (cpus={args.cpus}, memory={args.memory}, TLS+HTTP/2)...")
            t_boot = time.monotonic()
            dc.start_entry(container_name, image_tag)

            try:
                startup_ms = wait_for_health(host_url, timeout=45.0)
                entry_res["startup_ms"] = startup_ms
                print(
                    f"      Ready in {startup_ms:.1f} ms "
                    f"(total boot {(time.monotonic() - t_boot) * 1000:.1f} ms, image {entry_res['image_size_mb']:.1f} MB)"
                )

                print("[3/4] Running HTTP/2+TLS, JWT auth, gzip, security headers & XSS checks...")
                gzip_stats = verify_entry(host_url, dc)
                entry_res["gzip"] = gzip_stats
                entry_res["verified"] = True
                print(
                    f"      All HTTP/2+TLS & correctness checks PASSED! "
                    f"(gzip: HTML={gzip_stats['html_gzip_bytes']:,} B, JSON={gzip_stats['json_gzip_bytes']:,} B, total={gzip_stats['total_gzip_bytes']:,} B)"
                )

                dc.reset_database()

                if args.command == "run-all":
                    print(f"[4/4] Running k6 mixed HTTP/2+TLS production traffic ({args.warmup}s warmup + {args.duration}s measured)...")
                    in_net_url = f"https://{container_name}:8443"
                    mixed = run_mixed_benchmark(
                        in_net_url, scripts_dir, container_name, dc,
                        args.connections, args.warmup, args.duration,
                    )
                    entry_res["mixed"] = mixed
                    entry_res["peak_rss_mb"] = mixed["peak_rss_mb"]
                    print(
                        f"      mixed_h2_tls     | {mixed['rps']:9.1f} req/s "
                        f"| p50={mixed['p50_ms']:6.2f}ms p95={mixed['p95_ms']:6.2f}ms p99={mixed['p99_ms']:6.2f}ms "
                        f"| err={mixed['error_rate'] * 100:4.2f}% (chk_fail={mixed['check_failures']}) "
                        f"| RSS={mixed['avg_rss_mb']:5.1f}MB (peak {mixed['peak_rss_mb']:5.1f}MB) CPU={mixed['avg_cpu_pct']:3.0f}%"
                    )

                    p = save_entry_score(results_dir, entry_res)
                    print(f"      Saved entry score to {p.relative_to(repo_root)}")
            except Exception:
                logs = dc.container_logs(container_name)
                print(f"\n--- container logs ({container_name}) ---\n{logs}\n", file=sys.stderr)
                raise
            finally:
                dc.stop_container(container_name)

        if args.command == "run-all":
            all_stored = load_all_stored(results_dir)
            publish_merged(repo_root, results_dir, rep_cfg, all_stored, not args.no_readme)
        else:
            print("\nVerification complete: all selected entries passed!")
    finally:
        shutil.rmtree(cert_dir, ignore_errors=True)
        shutil.rmtree(scripts_dir, ignore_errors=True)
        if not args.keep_db:
            print("\nCleaning up PostgreSQL container and Docker network...")
            dc.stop_postgres()
            dc.remove_network()


if __name__ == "__main__":
    main()
