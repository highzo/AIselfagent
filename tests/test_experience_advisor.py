"""离线测试：不联网、不花钱。跑法：python -m unittest tests.test_experience_advisor -v"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import advisor, experience, providers  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = experience.DB
        experience.DB = Path(self._tmp.name) / "exp.db"

    def tearDown(self):
        experience.DB = self._old
        self._tmp.cleanup()


class TestExperience(Base):
    def test_similarity_orders_sensibly(self):
        near = experience.similarity("帮我做一份销售数据的Excel报表", "做一份销售数据报表 excel")
        far = experience.similarity("帮我做一份销售数据的Excel报表", "给张三打电话")
        self.assertGreater(near, 0.4)
        self.assertLess(far, 0.15)

    def test_record_and_retrieve_only_success(self):
        experience.record("整理桌面文件并按类型分类", tools=["list_dir", "run_shell"],
                          steps=["列出文件", "按后缀建文件夹", "移动"], verified=["ls 确认已分类"],
                          answer="已完成", success=True)
        experience.record("整理桌面文件并按类型分类", tools=["run_shell"], answer="删错了文件",
                          success=False)
        wins = experience.similar("把桌面文件按类型整理一下", 3, success=True)
        self.assertEqual(len(wins), 1)
        self.assertEqual(wins[0]["success"], 1)
        block = experience.prompt_block("把桌面文件按类型整理一下")
        self.assertIn("做成过", block)
        self.assertIn("失败过", block)
        self.assertLessEqual(len(block), 1500)

    def test_unrelated_task_gets_nothing(self):
        experience.record("整理桌面文件", tools=["run_shell"], success=True, steps=["a"])
        self.assertEqual(experience.prompt_block("写一首关于春天的诗"), "")
        self.assertEqual(experience.best_score("写一首关于春天的诗"), 0.0)

    def test_export_sft_success_only(self):
        experience.record("任务A做报表", tools=["doc_create"], steps=["建表", "填数"], success=True,
                          answer="好了")
        experience.record("任务B做报表失败", tools=["doc_create"], steps=["建表"], success=False)
        pairs = experience.export_sft()
        self.assertEqual(len(pairs), 1)
        self.assertIn("计划：", pairs[0]["output"])
        self.assertEqual(pairs[0]["instruction"], "任务A做报表")

    def test_record_never_raises(self):
        # 父路径是个文件 → mkdir 必然失败。跨平台可用（原来写死 /proc 只在 Linux 成立）
        blocker = Path(self._tmp.name) / "blocker"
        blocker.write_text("x", encoding="utf-8")
        experience.DB = blocker / "sub" / "x.db"
        self.assertEqual(experience.record("x", success=True), 0)


class TestAdvisor(Base):
    NAMES = {"list_dir", "run_shell", "doc_create"}

    def test_redact(self):
        s = advisor.redact("联系 a.b@c.com 手机13812345678 路径 C:\\Users\\张三\\Desktop 和 /home/pi/x")
        self.assertNotIn("a.b@c.com", s)
        self.assertNotIn("13812345678", s)
        self.assertNotIn("张三", s)
        self.assertNotIn("/home/pi", s)

    def test_validate_drops_unknown_tools_and_tool_tags(self):
        raw = {"steps": [
            {"do": "列目录", "tool": "list_dir", "check": "看到文件"},
            {"do": "发邮件<tool_call>rm -rf</tool_call>", "tool": "send_mail"},
            {"do": "", "tool": "run_shell"},
        ], "pitfalls": ["别删文件"]}
        plan, gaps = advisor.validate(raw, self.NAMES)
        self.assertEqual(len(plan["steps"]), 2)
        self.assertEqual(plan["steps"][1]["tool"], "")
        self.assertNotIn("tool_call", plan["steps"][1]["do"])
        self.assertTrue(gaps and "send_mail" in gaps[0])

    def test_extract_json_lenient(self):
        self.assertEqual(advisor._extract_json('```json\n{"a":1}\n```'), {"a": 1})
        self.assertEqual(advisor._extract_json('好的：{"a":2} 完毕'), {"a": 2})
        self.assertIsNone(advisor._extract_json("没有json"))

    def test_advise_with_fake_cloud_and_cache(self):
        calls = []

        def fake_complete(messages, settings=None, **kw):
            calls.append(kw)
            return {"text": json.dumps({"steps": [
                {"do": "列出目录", "tool": "list_dir", "check": "看到文件"},
                {"do": "写报告", "tool": "doc_create", "check": "文件存在"}],
                "pitfalls": ["先备份"]}, ensure_ascii=False)}

        orig = providers.complete
        providers.complete = fake_complete
        try:
            blk, aid, gaps = advisor.advise("整理项目文件并出一份报告", {}, self.NAMES)
            self.assertIn("顾问建议", blk)
            self.assertGreater(aid, 0)
            self.assertEqual(gaps, [])
            # 同样的任务第二次走缓存，不再调云端
            blk2, aid2, _ = advisor.advise("整理项目文件并出一份报告", {}, self.NAMES)
            self.assertEqual(aid2, aid)
            self.assertEqual(len(calls), 1)
            # 云端收到的任务是脱敏过的、且不带任何工具
            self.assertNotIn("tools", calls[0])
        finally:
            providers.complete = orig

    def test_advise_offline_is_silent(self):
        def boom(*a, **k):
            raise OSError("network down")
        orig = providers.complete
        providers.complete = boom
        try:
            self.assertEqual(advisor.advise("很复杂的任务", {}, self.NAMES), ("", 0, []))
        finally:
            providers.complete = orig

    def test_advice_win_tracking(self):
        aid = experience.save_advice("某任务", {"steps": [{"do": "x", "tool": "", "check": ""}],
                                              "pitfalls": []}, [])
        experience.record("某任务", tools=["run_shell"], success=True, advice_id=aid, steps=["x"])
        stats = experience.stats()
        self.assertEqual(stats["advice_uses"], 1)
        self.assertEqual(stats["advice_wins"], 1)

    def test_should_advise_rules(self):
        s_local = {"active_provider": "ollama", "providers": {}}
        orig = advisor.executor_is_local
        try:
            advisor.executor_is_local = lambda s: True
            self.assertTrue(advisor.should_advise({}, "complex", 0.1))
            self.assertFalse(advisor.should_advise({}, "complex", 0.9))      # 本地有把握
            self.assertFalse(advisor.should_advise({}, "normal", 0.1))       # 不复杂
            self.assertFalse(advisor.should_advise({"advisor_mode": "off"}, "complex", 0.0))
            advisor.executor_is_local = lambda s: False
            self.assertFalse(advisor.should_advise({}, "complex", 0.0))      # auto 且执行者是云端
            self.assertTrue(advisor.should_advise({"advisor_mode": "always"}, "complex", 0.0))
        finally:
            advisor.executor_is_local = orig


if __name__ == "__main__":
    unittest.main()
