# -*- coding: utf-8 -*-
"""一个假的「自己的智能体」服务，用来验证桥接层真的能把活派出去。

只在本地跑，端口 8990，返回 OpenAI 兼容结构。
"""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "replace")
        try:
            body = json.loads(raw or "{}")
        except Exception:
            body = {}
        # 故意只认 messages，验证适配层的取文逻辑
        msgs = body.get("messages") or []
        prompt = ""
        if msgs:
            prompt = msgs[-1].get("content") or ""
        elif "prompt" in body:
            prompt = body["prompt"]
        out = {
            "id": "mock-1",
            "choices": [{"message": {"role": "assistant",
                                     "content": f"我是自建智能体，收到任务：{prompt[:120]}"}}],
            "usage": {"total_tokens": 12},
        }
        data = json.dumps(out, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        data = b'{"ok":true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", 8990), H)
    print("mock agent on 8990", flush=True)
    srv.serve_forever()
