"""Filament reader: direct provider requests only, labelled filament/<provider>/<model>[-effort]."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from collector import util
from collector.adapters import filament
from collector.store import Store

NOW = 1792000000.0


def rec(i, **kw):
    r = {
        "id": "r%d" % i,
        "ts": util.iso(NOW - 60 - i),
        "status": "ok",
        "tokens": {
            "input": 10,
            "output": 5,
            "cacheRead": 2,
            "cacheWrite": 1,
            "thinking": 3,
        },
        "cost": 0.02,
        "model": "jjs/jjs-agent-xhigh",
        "route": "jjs/*",
        "upstream": "jjs",
        "upstreamModel": "jjs-agent",
        "clientSession": "cs1",
        "url": "https://ai-api.jjswaste.com.au/v1/chat/completions",
        "ua": "node",
    }
    r.update(kw)
    return r


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp) / "Filament"
        self.root.mkdir()
        self.log = self.root / "requests.jsonl"
        self.store = Store(os.path.join(self.tmp, "t.db"))
        p = mock.patch.dict(os.environ, {"TOKEN_BURN_FILAMENT_DIR": str(self.root)})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(self.store.close)

    def write(self, records, mode="w"):
        with open(self.log, mode, encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r) + "\n")

    def run_collect(self, now=NOW, **kw):
        return filament.collect(self.store, now, None, **kw)

    def rows(self, plat="other"):
        return [dict(r) for r in self.store.usage_rows(plat, 0)]


class RecordTests(Base):
    def test_direct_request_shape(self):
        self.write([rec(1)])
        res = self.run_collect()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["meta"]["requests"], 1)
        r = self.rows()[0]
        self.assertEqual(r["model"], "filament/jjs-ai/jjs-agent-xhigh")
        self.assertEqual(r["effort"], "")
        self.assertEqual(
            (r["input"], r["output"], r["cache_read"], r["cache_write"]), (10, 5, 2, 1)
        )
        self.assertAlmostEqual(r["cost"], 0.02)
        self.assertEqual(r["session_id"], "cs1")

    def test_jjs_ai_upstream_and_fast_suffix(self):
        self.write(
            [
                rec(
                    1,
                    upstream="jjs-ai",
                    route="jjs-ai/*",
                    model="jjs-ai/jjs-agent-medium-fast",
                )
            ]
        )
        self.run_collect()
        self.assertEqual(
            self.rows()[0]["model"], "filament/jjs-ai/jjs-agent-medium-fast"
        )

    def test_model_name_ending_in_a_word_is_not_an_effort(self):
        self.write(
            [
                rec(
                    1,
                    upstream="acme",
                    route="acme/*",
                    model="qwen-max",
                    upstreamModel="qwen-max",
                )
            ]
        )
        self.run_collect()
        self.assertEqual(self.rows()[0]["model"], "filament/acme/qwen-max")

    def test_duplicates_and_other_traffic_skipped(self):
        self.write(
            [
                rec(
                    1,
                    upstream="agent-loop",
                    route="agent:jjs/jjs-agent",
                    model="jjs/jjs-agent",
                ),
                rec(
                    2,
                    upstream="opencode",
                    model="opencode/jjs-ai/jjs-agent",
                    url="acp://x",
                ),
                rec(3, url="acp://C:/x"),
                rec(4, ua="Cursor/1.0"),
                rec(5, ua="claude-cli/1.0"),
                rec(6, status="pending"),
                rec(
                    7, tokens={"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
                ),
                rec(8),
            ]
        )
        res = self.run_collect()
        self.assertEqual(res["meta"]["requests"], 1)
        self.assertEqual(
            [r["model"] for r in self.rows()], ["filament/jjs-ai/jjs-agent-xhigh"]
        )

    def test_error_and_aborted_with_tokens_are_counted(self):
        self.write([rec(1, status="error"), rec(2, status="aborted")])
        res = self.run_collect()
        self.assertEqual(res["meta"]["requests"], 2)

    def test_named_provider_goes_to_its_column(self):
        self.write(
            [
                rec(
                    1,
                    upstream="deepseek",
                    route="deepseek/*",
                    model="deepseek/deepseek-chat-high",
                    upstreamModel="deepseek-chat",
                )
            ]
        )
        self.run_collect()
        self.assertEqual(self.rows("other"), [])
        r = self.rows("deepseek")[0]
        self.assertEqual((r["model"], r["effort"]), ("deepseek-chat", "high"))

    def test_idempotent_and_incremental(self):
        self.write([rec(1)])
        self.run_collect()
        self.run_collect()
        self.assertEqual(len(self.rows()), 1)
        self.write([rec(2)], mode="a")
        self.assertEqual(self.run_collect()["meta"]["requests"], 1)
        self.assertEqual(sum(r["requests"] for r in self.rows()), 2)

    def test_rewritten_file_does_not_double_count(self):
        self.write([rec(1), rec(2)])
        self.run_collect()
        self.write([rec(2)])  # the file shrank
        self.assertEqual(self.run_collect()["meta"]["requests"], 0)
        self.assertEqual(sum(r["requests"] for r in self.rows()), 2)


class StatusTests(Base):
    def test_missing_log(self):
        res = self.run_collect()
        self.assertEqual(res["status"], "Filament request log not found")
        self.assertEqual(self.rows(), [])

    def test_installed_and_switch(self):
        self.assertTrue(filament.installed())
        with mock.patch.dict(os.environ, {"TOKEN_BURN_FILAMENT": "0"}):
            self.assertFalse(filament.installed())

    def test_disabled_reader_reads_nothing(self):
        self.write([rec(1)])
        with mock.patch.dict(os.environ, {"TOKEN_BURN_FILAMENT": "0"}):
            res = self.run_collect()
        self.assertEqual(res["status"], "off")
        self.assertEqual(self.rows(), [])

    def test_split_model_effort(self):
        self.assertEqual(
            filament.split_model_effort("jjs/jjs-agent-xhigh", "jjs-agent"),
            ("jjs-agent", "xhigh"),
        )
        self.assertEqual(
            filament.split_model_effort("jjs-ai/jjs-agent-xhigh-fast", "jjs-agent"),
            ("jjs-agent", "xhigh-fast"),
        )
        self.assertEqual(
            filament.split_model_effort("jjs/jjs-agent", "jjs-agent"), ("jjs-agent", "")
        )
        self.assertEqual(
            filament.split_model_effort("qwen-max", "qwen-max"), ("qwen-max", "")
        )


if __name__ == "__main__":
    unittest.main()
