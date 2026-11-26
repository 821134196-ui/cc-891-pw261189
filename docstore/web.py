"""零依赖 Web 服务：静态页面 + JSON REST API。

运行：python3 -m docstore.web  （默认 http://127.0.0.1:8000）
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from .seed import SAMPLE_QUERIES, build_seed_store
from .store import (
    ANY_ELEMENT,
    DocumentValidationError,
    IndexLimitExceeded,
)
from .values import NestedArrayError

STATIC_DIR = Path(__file__).resolve().parent.parent / "web_static"


class ServerState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.store, self.seed_rejection = build_seed_store()


STATE = ServerState()


class Handler(BaseHTTPRequestHandler):
    server_version = "DocStoreDemo/1.0"

    # ---------- 基础工具 ----------
    def _send_json(self, payload, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        if not length:
            raise ValueError("请求体为空，需要 JSON")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def log_message(self, fmt: str, *args) -> None:  # 安静一点
        print("[web]", fmt % args)

    # ---------- 路由 ----------
    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/state":
            with STATE.lock:
                self._send_json({
                    "store": STATE.store.stats(),
                    "docs": [{"id": i, "doc": d} for i, d in sorted(STATE.store.docs.items())],
                    "seed_rejection": STATE.seed_rejection,
                    "sample_queries": SAMPLE_QUERIES,
                })
        elif path == "/":
            self._serve_file("index.html", "text/html; charset=utf-8")
        elif path in ("/app.js", "/styles.css"):
            ctype = "text/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8"
            self._serve_file(path.lstrip("/"), ctype)
        else:
            self._send_json({"error": "not found"}, 404)

    def _serve_file(self, name: str, content_type: str) -> None:
        target = (STATIC_DIR / name).resolve()
        if STATIC_DIR not in target.parents or not target.is_file():
            self._send_json({"error": "not found"}, 404)
            return
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            data = self._read_json()
            if path == "/api/docs":
                with STATE.lock:
                    doc_id = data.get("id") or None
                    new_id = STATE.store.put(doc_id, data["doc"])
                    self._send_json({"id": new_id, "stats": STATE.store.stats()}, 201)
            elif path == "/api/query":
                strategy = data.get("strategy", ANY_ELEMENT)
                route = data.get("route", "positional")
                with STATE.lock:
                    explanation = STATE.store.query(
                        data.get("predicates", []), strategy=strategy, route=route
                    )
                self._send_json(explanation)
            elif path == "/api/reset":
                with STATE.lock:
                    STATE.store, STATE.seed_rejection = build_seed_store()
                self._send_json({"ok": True})
            elif path == "/api/stats/reset":
                with STATE.lock:
                    STATE.store.reset_write_stats()
                self._send_json({"ok": True, "stats": STATE.store.stats()})
            else:
                self._send_json({"error": "not found"}, 404)
        except IndexLimitExceeded as exc:
            self._send_json({"error": "index_limit_exceeded", "message": str(exc)}, 422)
        except (DocumentValidationError, NestedArrayError,
                ValueError, KeyError, json.JSONDecodeError) as exc:
            self._send_json({"error": "bad_request", "message": str(exc)}, 400)

    def do_PUT(self) -> None:
        path = urlparse(self.path).path
        try:
            data = self._read_json()
            if path.startswith("/api/docs/"):
                doc_id = path.rsplit("/", 1)[-1]
                with STATE.lock:
                    STATE.store.put(doc_id, data["doc"])
                    self._send_json({"id": doc_id, "stats": STATE.store.stats()})
            elif path == "/api/cap":
                with STATE.lock:
                    STATE.store.set_array_cap(int(data["cap"]))
                    self._send_json({"ok": True, "stats": STATE.store.stats()})
            else:
                self._send_json({"error": "not found"}, 404)
        except IndexLimitExceeded as exc:
            self._send_json({"error": "index_limit_exceeded", "message": str(exc)}, 422)
        except (DocumentValidationError, ValueError, KeyError, json.JSONDecodeError) as exc:
            self._send_json({"error": "bad_request", "message": str(exc)}, 400)

    def do_DELETE(self) -> None:
        path = urlparse(self.path).path
        if path.startswith("/api/docs/"):
            doc_id = path.rsplit("/", 1)[-1]
            with STATE.lock:
                removed = STATE.store.delete(doc_id)
            if removed:
                self._send_json({"ok": True})
            else:
                self._send_json({"error": "not found"}, 404)
        else:
            self._send_json({"error": "not found"}, 404)


def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"文档库演示服务已启动：http://{host}:{port}")
    print("种子数据加载完成（超限样本的拒绝信息见 /api/state）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭…")
        server.shutdown()


if __name__ == "__main__":
    serve()
