#!/usr/bin/env python3
"""lang-arena-real-world Web Score Viewer (Python 3 stdlib only)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def find_repo_root() -> Path:
    here = Path(__file__).resolve().parent
    for cand in [Path.cwd(), here, here.parent]:
        if (cand / "sections").is_dir():
            return cand.resolve()
    raise RuntimeError("Could not locate sections/ directory")


def make_handler(repo_root: Path, static_dir: Path):
    class ArenaHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(static_dir), **kwargs)

        def log_message(self, fmt: str, *args) -> None:
            sys.stderr.write(f"[web] {self.address_string()} - {fmt % args}\n")

        def send_json(self, status: int, payload: object) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]

            if path == "/api/sections":
                sections = [
                    {
                        "id": "http",
                        "name": "HTTP Server",
                        "status": "active",
                        "description": (
                            "REST routing, JSON request parsing, multi-table PostgreSQL transactions, "
                            "complex 6-table analytical queries, and HTML template rendering with layouts."
                        ),
                        "has_results": False,
                        "entry_count": 0,
                    },
                    {
                        "id": "game-server",
                        "name": "Game Server",
                        "status": "planned",
                        "description": (
                            "Real-time multiplayer simulation tick loop, networking, spatial queries, "
                            "and state replication."
                        ),
                        "has_results": False,
                        "entry_count": 0,
                    },
                ]
                for sec in sections:
                    latest = repo_root / "sections" / sec["id"] / "results" / "latest.json"
                    if latest.is_file():
                        try:
                            data = json.loads(latest.read_text(encoding="utf-8"))
                            sec["has_results"] = True
                            sec["entry_count"] = len(data.get("entries", []))
                        except Exception:
                            pass
                self.send_json(HTTPStatus.OK, {"sections": sections})
                return

            if path.startswith("/api/sections/"):
                parts = [p for p in path[len("/api/sections/") :].split("/") if p]
                if len(parts) != 2 or parts[1] != "results":
                    self.send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
                    return
                sec_id = parts[0]
                if ".." in sec_id or "/" in sec_id or "\\" in sec_id:
                    self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid section"})
                    return

                latest = repo_root / "sections" / sec_id / "results" / "latest.json"
                if not latest.is_file():
                    self.send_json(
                        HTTPStatus.NOT_FOUND,
                        {"error": f"no results recorded yet for section {sec_id}"},
                    )
                    return

                try:
                    report = json.loads(latest.read_text(encoding="utf-8"))
                except Exception as exc:
                    self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                    return

                scores_dir = repo_root / "sections" / sec_id / "results" / "scores"
                stored = []
                if scores_dir.is_dir():
                    stored = sorted(p.stem for p in scores_dir.glob("*.json"))
                report["stored_entries"] = stored
                self.send_json(HTTPStatus.OK, report)
                return

            super().do_GET()

    return ArenaHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve lang-arena-real-world benchmark scores")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "3000")),
        help="Bind port (default: 3000)",
    )
    parser.add_argument("--root", default="", help="Repository root (auto-detected if omitted)")
    args = parser.parse_args()

    repo_root = Path(args.root).resolve() if args.root else find_repo_root()
    static_dir = Path(__file__).resolve().parent / "static"

    server = ThreadingHTTPServer((args.host, args.port), make_handler(repo_root, static_dir))
    print(f"lang-arena-real-world dashboard listening on http://{args.host}:{args.port} (repo: {repo_root})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")


if __name__ == "__main__":
    main()
