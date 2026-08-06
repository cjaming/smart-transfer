"""
bench_server.py — 压测专用临时后端（端口 5010）
直接调用 translator.py，完全绕过系统代理（http.client 直连）
用法：在 tests/ 目录外的项目根目录运行：
    python tests/bench_server.py
"""
import sys
import os
import json
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler

# 把 backend 加入 path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

# 加载 .env
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(__file__), "..", "backend", ".env"), override=True)
except ImportError:
    pass

# 强制使用 hy_mt 引擎
os.environ["TRANSLATE_ENGINE"] = "hy_mt"
# 清除代理环境变量
for v in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(v, None)

from translator import translate, TranslateError

PORT = 5010


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # 静默日志

    def do_POST(self):
        if self.path == "/api/translate/text":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length))
            text = body.get("text", "")
            src = body.get("src", "auto")
            tgt = body.get("tgt", "zh")
            try:
                result, detected = translate(text, src, tgt, return_detected=True)
                resp = json.dumps({"result": result, "detected": detected}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
            except Exception as e:
                resp = json.dumps({"error": str(e)}).encode("utf-8")
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self):
        if self.path == "/api/health":
            resp = json.dumps({"status": "ok", "engine": "hy_mt"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)
        elif self.path == "/api/engine":
            resp = json.dumps({"engine": "hy_mt"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)
        else:
            self.send_response(404)
            self.end_headers()


if __name__ == "__main__":
    server = HTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[bench_server] 压测服务器启动 → http://127.0.0.1:{PORT}")
    print(f"[bench_server] 翻译引擎: hy_mt (直连 192.168.0.201:19891)")
    print(f"[bench_server] 按 Ctrl+C 停止")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[bench_server] 已停止")
