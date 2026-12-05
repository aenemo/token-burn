"""Pi reader: assistant usage, toolResult usage, usage entries and compaction usage."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from collector import util
from collector.adapters import pi
from collector.store import Store

NOW = 1792000000.0
SID = "01a224bf-a22d-72ae-98f9-2506770dd7d7"


def usage(i=10, o=5, cr=2, cw=1, reasoning=3, cost=0.25):
    return {
        "input": i,
        "output": o,
        "cacheRead": cr,
        "cacheWrite": cw,
        "reasoning": reasoning,
        "totalTokens": i + o + cr + cw,
        "cost": {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
            "total": cost,
            "totalFromProvider": False,
        },
    }


def assistant(eid, **kw):
    msg = {
        "role": "assistant",
        "provider": "jjs-ai",
        "model": "jjs-agent",
        "thinkingLevel": "high",
        "stopReason": "stop",
        "timestamp": int(NOW * 1000) - 60000,
        "usage": usage(),
    }
    msg.update(kw)
    return {
        "type": "message",
        "id": eid,
        "parentId": "p",
        "timestamp": util.iso(NOW - 60),
        "message": msg,
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp) / "sessions"
        self.proj = self.root / "--C-work-proj--"
        self.proj.mkdir(parents=True)
        self.file = self.proj / ("2026-11-29T00-41-08-397Z_%s.jsonl" % SID)
        self.store = Store(os.path.join(self.tmp, "t.db"))
        p = mock.patch.dict(os.environ, {"PI_CODING_AGENT_SESSION_DIR": str(self.root)})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(self.store.close)

    def write(self, entries, mode="w"):
        with open(self.file, mode, encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")

    def session_file(self):
        return [
            {
                "type": "session",
                "id": SID,
                "cwd": "C:/work/proj",
                "timestamp": util.iso(NOW - 600),
                "version": "1",
            },
            {
                "type": "model_change",
                "id": "mc1",
                "provider": "jjs-ai",
                "modelId": "jjs-agent",
                "timestamp": util.iso(NOW - 590),
            },
            {
                "type": "session_info",
                "id": "si1",
                "name": "My session",
                "timestamp": util.iso(NOW - 580),
            },
        ]

    def run_collect(self, now=NOW, **kw):
        return pi.collect(self.store, now, None, **kw)

    def rows(self, plat="other"):
        return [dict(r) for r in self.store.usage_rows(plat, 0)]


class RecordTests(Base):
    def test_assistant_usage_reasoning_not_added(self):
        self.write(self.session_file() + [assistant("a1")])
        res = self.run_collect()
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["meta"]["requests"], 1)
        r = self.rows()[0]
        self.assertEqual(r["model"], "pi/jjs-ai/jjs-agent-high")
        self.assertEqual(r["effort"], "")
        self.assertEqual(
            (r["input"], r["output"], r["cache_read"], r["cache_write"]), (10, 5, 2, 1)
        )
        self.assertAlmostEqual(r["cost"], 0.25)
        self.assertEqual(self.store.session_titles("other")[SID], "My session")

    def test_tool_result_usage_uses_parent_assistant_model(self):
        tr = {
            "type": "message",
            "id": "t1",
            "parentId": "a1",
            "timestamp": util.iso(NOW - 50),
            "message": {
                "role": "toolResult",
                "provider": "",
                "model": "",
                "usage": usage(4, 2, 0, 0, cost=0.1),
            },
        }
        self.write(self.session_file() + [assistant("a1"), tr])
        self.assertEqual(self.run_collect()["meta"]["requests"], 2)
        labels = sorted(r["model"] for r in self.rows())
        self.assertEqual(labels, ["pi/jjs-ai/jjs-agent", "pi/jjs-ai/jjs-agent-high"])

    def test_usage_entry_and_compaction_are_counted(self):
        u = {
            "type": "usage",
            "id": "u1",
            "provider": "jjs-ai",
            "model": "jjs-text",
            "usage": usage(7, 3, 0, 0, cost=0.05),
            "timestamp": util.iso(NOW - 40),
        }
        c = {
            "type": "compaction",
            "id": "c1",
            "usage": usage(9, 4, 1, 0, cost=0.02),
            "timestamp": util.iso(NOW - 30),
        }
        self.write(self.session_file() + [u, c])
        self.assertEqual(self.run_collect()["meta"]["requests"], 2)
        self.assertEqual(
            sorted(r["model"] for r in self.rows()),
            ["pi/jjs-ai/jjs-agent", "pi/jjs-ai/jjs-text"],
        )
        self.assertEqual(sum(r["requests"] for r in self.rows()), 2)

    def test_pending_or_empty_usage_skipped(self):
        self.write(
            self.session_file()
            + [
                assistant("a1", stopReason="pending", usage=usage(0, 0, 0, 0)),
                assistant("a2", usage={}),
            ]
        )
        self.assertEqual(self.run_collect()["meta"]["requests"], 0)

    def test_named_provider_goes_to_its_column(self):
        self.write(
            self.session_file()
            + [
                assistant(
                    "a1",
                    provider="deepseek",
                    model="deepseek-chat",
                    thinkingLevel="xhigh",
                ),
            ]
        )
        self.run_collect()
        self.assertEqual(self.rows("other"), [])
        r = self.rows("deepseek")[0]
        self.assertEqual((r["model"], r["effort"]), ("deepseek-chat", "extra"))

    def test_idempotent_incremental_and_rewritten(self):
        self.write(self.session_file() + [assistant("a1")])
        self.run_collect()
        self.run_collect()
        self.assertEqual(len(self.rows()), 1)
        self.write([assistant("a2")], mode="a")
        self.assertEqual(self.run_collect()["meta"]["requests"], 1)
        self.assertEqual(sum(r["requests"] for r in self.rows()), 2)
        self.write([assistant("a2")])  # the file shrank and was rewritten
        self.assertEqual(self.run_collect()["meta"]["requests"], 0)
        self.assertEqual(sum(r["requests"] for r in self.rows()), 2)


class StatusTests(Base):
    def test_missing_folder(self):
        shutil.rmtree(self.root)
        res = self.run_collect()
        self.assertEqual(res["status"], "Pi sessions folder not found")
        self.assertEqual(self.rows(), [])

    def test_installed_and_switch(self):
        self.assertTrue(pi.installed())
        with mock.patch.dict(os.environ, {"TOKEN_BURN_PI": "off"}):
            self.assertFalse(pi.installed())

    def test_disabled_reader_reads_nothing(self):
        self.write(self.session_file() + [assistant("a1")])
        with mock.patch.dict(os.environ, {"TOKEN_BURN_PI": "0"}):
            res = self.run_collect()
        self.assertEqual(res["status"], "off")
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
