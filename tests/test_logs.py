"""运行日志（LogBook）、Runner 落盘与管理台 /api/logs 测试。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import load_core_config  # noqa: E402
from app.core.logbook import LogBook  # noqa: E402
from app.core.webapp import WebContext, make_server  # noqa: E402
from app.main import Runner  # noqa: E402


def _core(tmp: str, **extra: str):
    env = {"CARRIER_DATA_DIR": tmp, "TZ": "Asia/Shanghai", **extra}
    with mock.patch.dict(os.environ, env, clear=True):
        return load_core_config()


class LogBookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_read_by_day(self):
        book = LogBook(self.data, keep_days=7)
        book.write("[12-26 08:45:00] 第一行", date(2026, 12, 26))
        book.write("[12-27 08:45:00] 第二行\n[12-27 08:45:01] 第三行\n", date(2026, 12, 27))
        self.assertEqual(book.days(), ["2026-12-27", "2026-12-26"])

        got = book.read()
        self.assertEqual(got["day"], "2026-12-27")
        self.assertEqual(got["lines"], ["[12-27 08:45:00] 第二行", "[12-27 08:45:01] 第三行"])
        self.assertEqual(got["total"], 2)

        self.assertEqual(book.read("2026-12-26")["lines"], ["[12-26 08:45:00] 第一行"])
        # 不存在的日期回退到最新一天
        self.assertEqual(book.read("2000-01-01")["day"], "2026-12-27")

    def test_read_limit_and_bad_limit(self):
        book = LogBook(self.data)
        for i in range(30):
            book.write(f"line {i}", date(2026, 12, 27))
        got = book.read(limit=5)
        self.assertEqual(got["lines"], [f"line {i}" for i in range(25, 30)])
        self.assertEqual(got["total"], 30)
        self.assertEqual(len(book.read(limit="abc")["lines"]), 30)

    def test_prune_keeps_recent_days(self):
        book = LogBook(self.data, keep_days=3)
        today = date(2026, 12, 27)
        for delta in (0, 1, 2, 5):
            book.write(f"day-{delta}", today - timedelta(days=delta))
        book.write("today-line", today)  # 触发清理
        self.assertEqual(book.days(), ["2026-12-27", "2026-12-26", "2026-12-25"])
        # 非日志文件不受影响
        (book.dir / "readme.txt").write_text("keep", encoding="utf-8")
        book.write("again", today)
        self.assertTrue((book.dir / "readme.txt").exists())

    def test_empty_and_unwritable(self):
        book = LogBook(self.data / "nope")
        self.assertEqual(book.days(), [])
        got = book.read()
        self.assertEqual((got["day"], got["lines"], got["total"]), ("", [], 0))
        # 数据目录其实是个文件 → 写入静默失败，不抛异常
        blocker = self.data / "blocker"
        blocker.write_text("x", encoding="utf-8")
        bad = LogBook(blocker)
        bad.write("boom")
        self.assertEqual(bad.days(), [])

    def test_log_keep_days_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(_core(tmp, LOG_KEEP_DAYS="3").log_keep_days, 3)
            self.assertEqual(_core(tmp).log_keep_days, 14)
            for bad in ("0", "366", "abc"):
                with self.assertRaises(ValueError):
                    _core(tmp, LOG_KEEP_DAYS=bad)


class RunnerLogTests(unittest.TestCase):
    def test_runner_log_writes_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = _core(tmp, PUSH_MODE="off")
            runner = Runner(core, [])
            runner.log("测试日志一行")
            day = datetime.now(core.tz).date().isoformat()
            path = core.data_dir / "logs" / f"{day}.log"
            self.assertTrue(path.exists())
            text = path.read_text(encoding="utf-8")
            self.assertIn("测试日志一行", text)
            self.assertRegex(text, r"^\[\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] ")

    def test_runner_logs_account_details(self):
        from app.providers.base import Account, AccountOutcome, CarrierProvider

        class Stub(CarrierProvider):
            key = "stub"
            name = "测试运营商"

            def load(self):
                return None

            def run(self, log, only=None):
                acc = Account(index=1, name="主号", mobile="13800138000", managed=True)
                outcome = AccountOutcome(
                    account=acc,
                    res={"status": "ok"},
                    logs=["签到区: +0.11元", "   "],
                    extra={"logs": ["通通乡村: +175g"]},
                )
                return [outcome], []

            def compose(self, outcomes, stamp):
                return []

        with tempfile.TemporaryDirectory() as tmp:
            core = _core(tmp, PUSH_MODE="off")
            runner = Runner(core, [Stub(core)])
            self.assertTrue(runner.run_round("test"))
            day = datetime.now(core.tz).date().isoformat()
            text = (core.data_dir / "logs" / f"{day}.log").read_text(encoding="utf-8")
            self.assertIn("[结果] 测试运营商 账号1 138****8000：成功", text)
            self.assertIn("    签到区: +0.11元", text)
            self.assertIn("    通通乡村: +175g", text)


class WebLogsApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.core = _core(self.tmp.name)
        ctx = WebContext(self.core, [], run_now=lambda only=None: True, refresh=lambda: [], next_run_text=lambda: "")
        self.server = make_server(ctx, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _get(self, path, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_logs_endpoint(self):
        status, raw = self._get("/api/logs")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual((data["lines"], data["days"], data["day"]), ([], [], ""))

        book = LogBook(self.core.data_dir)
        book.write("[12-26 08:45:00] 昨天", date(2026, 12, 26))
        book.write("[12-27 08:45:00] 今天签到成功", date(2026, 12, 27))

        status, raw = self._get("/api/logs?limit=10")
        data = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(data["day"], "2026-12-27")
        self.assertIn("今天签到成功", data["lines"][-1])
        self.assertEqual(data["days"], ["2026-12-27", "2026-12-26"])

        status, raw = self._get("/api/logs?day=2026-12-26")
        data = json.loads(raw)
        self.assertEqual(data["day"], "2026-12-26")
        self.assertEqual(data["lines"], ["[12-26 08:45:00] 昨天"])

    def test_logs_requires_access_key(self):
        tmp = tempfile.TemporaryDirectory()
        core = _core(tmp.name, WEB_ACCESS_KEY="k")
        ctx = WebContext(core, [], run_now=lambda only=None: True, refresh=lambda: [], next_run_text=lambda: "")
        server = make_server(ctx, "127.0.0.1", 0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        try:
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/logs", timeout=5)
            self.assertEqual(cm.exception.code, 401)
            req = urllib.request.Request(f"http://127.0.0.1:{port}/api/logs", headers={"X-Access-Key": "k"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            server.shutdown()
            server.server_close()
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
