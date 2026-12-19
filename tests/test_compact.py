"""精简模式 + ollama 适配的离线测试（含一个假 Ollama 服务做真实 HTTP 往返）。
跑法：python -m unittest tests.test_compact -v"""
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import agent, compact, config, experience, providers  # noqa: E402


class TestUnits(unittest.TestCase):
    def test_strip_think_across_chunks(self):
        chunks = ["你好<th", "ink>我在想", "很多</thi", "nk>结论<tool>{}</tool>", "<t", "ail"]
        out = "".join(providers._strip_think(chunks))
        self.assertEqual(out, "你好结论<tool>{}</tool><tail")
        self.assertEqual("".join(providers._strip_think(["没有思考标签"])), "没有思考标签")

    def test_ollama_extra_has_ctx_and_qwen3_think_off(self):
        e = providers._ollama_extra("qwen3:4b", 0.3)
        self.assertEqual(e["options"]["num_ctx"], 8192)
        self.assertIs(e["think"], False)
        self.assertNotIn("think", providers._ollama_extra("llama3.2:3b", 0.3))
        self.assertTrue(e["keep_alive"])

    def test_clip(self):
        t = "x" * 10000
        c = compact.clip(t, 2500)
        self.assertLess(len(c), 2700)
        self.assertIn("省略", c)
        self.assertEqual(compact.clip("短", 2500), "短")

    def test_fit_shrinks_keeps_head_and_tail(self):
        convo = [{"role": "system", "content": "S" * 500},
                 {"role": "user", "content": "任务目标"}]
        for i in range(12):
            convo.append({"role": "assistant", "content": "A" * 800})
            convo.append({"role": "user", "content": "<tool_result name=\"x\" ok=\"True\">\n"
                          + "R" * 3000 + "\n</tool_result>"})
        before = sum(len(m["content"]) for m in convo)
        out = compact.fit(convo, 9000)
        after = sum(len(m["content"]) for m in out)
        self.assertLess(after, before)
        self.assertLessEqual(after, 9000 + 400)            # 允许多一条「已省略」提示
        self.assertEqual(out[0]["role"], "system")
        self.assertEqual(out[1]["content"], "任务目标")
        # 预算紧时最新一条可以被压缩，但开头和收尾标签必须还在（否则模型读不懂）
        self.assertTrue(out[-1]["content"].startswith(convo[-1]["content"][:200]))
        self.assertTrue(out[-1]["content"].rstrip().endswith("</tool_result>"))
        self.assertEqual(len(convo), 26)                   # 原对话没被改
        # 预算充足时一个字都不动
        roomy = compact.fit(convo, 10 ** 6)
        self.assertEqual([m["content"] for m in roomy], [m["content"] for m in convo])

    def test_tool_docs_only_allowed(self):
        names = compact.allowed_tools({}, {n for n, _, _ in agent.TOOL_SPECS})
        self.assertIn("run_shell", names)
        self.assertNotIn("mail_send", names)
        docs = compact.tool_docs(agent.TOOL_SPECS, names)
        self.assertIn("list_dir", docs)
        self.assertNotIn("mail_send", docs)
        self.assertNotIn("browser_use", docs)

    def test_extra_tools_opt_in(self):
        known = {n for n, _, _ in agent.TOOL_SPECS}
        self.assertIn("robot", compact.allowed_tools({"compact_extra_tools": ["robot"]}, known))

    def test_prompt_is_small(self):
        names = compact.allowed_tools({}, {n for n, _, _ in agent.TOOL_SPECS})
        sp = compact.system_prompt({}, "x", agent.TOOL_SPECS, names, "Windows", True)
        self.assertLess(len(sp), 3500)


class _FakeOllama(BaseHTTPRequestHandler):
    script: list = []
    seen: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append(body)
        text = type(self).script.pop(0) if type(self).script else "好的。"
        data = json.dumps({"message": {"role": "assistant", "content": text}, "done": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class TestOllamaEndToEnd(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_db = experience.DB
        experience.DB = Path(self._tmp.name) / "exp.db"
        self.srv = HTTPServer(("127.0.0.1", 0), _FakeOllama)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        _FakeOllama.seen = []
        s = config.load_settings()
        s["active_provider"] = "ollama"
        s["active_model"] = "qwen3:4b"
        s.setdefault("providers", {})["ollama"] = {"base_url": f"http://127.0.0.1:{self.srv.server_port}"}
        s["advisor_mode"] = "off"
        s["hybrid"] = False
        self.s = s

    def tearDown(self):
        self.srv.shutdown()
        experience.DB = self._old_db
        self._tmp.cleanup()

    def run_task(self, script, task="看看当前目录里有什么"):
        _FakeOllama.script = list(script)
        return list(agent.run_agent([{"role": "user", "content": task}], self.s,
                                    session_id=None, mode="agent"))

    def test_request_is_compact_and_tool_loop_works(self):
        ev = self.run_task([
            '<think>先看看目录</think><tool>{"name":"list_dir","args":{"path":"."}}</tool>',
            "<think>好了</think>目录里有一些文件，已经列出来了。"])
        first = _FakeOllama.seen[0]
        self.assertEqual(first["options"]["num_ctx"], 8192)       # 不再被默认几千截断
        self.assertIs(first.get("think"), False)
        sys_msg = first["messages"][0]["content"]
        self.assertLess(len(sys_msg), 6000)                        # 原来是 1.4 万字以上
        self.assertIn("list_dir", sys_msg)
        self.assertNotIn("mail_send(", sys_msg)
        results = [e for e in ev if e.get("type") == "tool_result"]
        self.assertTrue(results and results[0]["ok"])
        done = [e for e in ev if e.get("type") == "done"]
        self.assertTrue(done)
        self.assertNotIn("<think>", done[-1]["text"])
        self.assertTrue(experience.stats()["experiences"] >= 1)    # 干完活写进了经验库

    def test_dangerous_tool_is_refused_in_compact_mode(self):
        ev = self.run_task([
            '<tool>{"name":"mail_send","args":{"to":"a@b.com","body":"hi"}}</tool>',
            "这步我还做不了，没有发邮件的工具。"], task="给 a@b.com 发一封邮件")
        res = [e for e in ev if e.get("type") == "tool_result"]
        self.assertTrue(res)
        self.assertFalse(res[0]["ok"])
        self.assertIn("精简模式", res[0]["output"])


if __name__ == "__main__":
    unittest.main()
