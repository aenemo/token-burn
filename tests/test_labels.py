"""Label helper used by the Other providers readers."""

import unittest

from collector.labels import harness_label, split_suffix


class LabelTests(unittest.TestCase):
    def test_harness_label(self):
        self.assertEqual(
            harness_label("filament", "jjs-ai", "jjs-agent", "xhigh"),
            "filament/jjs-ai/jjs-agent-xhigh",
        )
        self.assertEqual(
            harness_label("pi", "jjs-ai", "jjs-text", ""), "pi/jjs-ai/jjs-text"
        )
        self.assertEqual(harness_label("opencode", "", "", ""), "opencode")

    def test_default_and_blank_effort_add_no_suffix(self):
        for eff in ("", None, "default", "DEFAULT"):
            self.assertEqual(
                harness_label("pi", "jjs-ai", "jjs-agent", eff), "pi/jjs-ai/jjs-agent"
            )

    def test_split_suffix(self):
        self.assertEqual(
            split_suffix("jjs-agent-xhigh", "jjs-agent"), ("jjs-agent", "xhigh")
        )
        self.assertEqual(
            split_suffix("jjs-agent-medium-fast", "jjs-agent"),
            ("jjs-agent", "medium-fast"),
        )
        self.assertEqual(split_suffix("jjs-agent", "jjs-agent"), ("jjs-agent", ""))
        self.assertEqual(split_suffix("qwen-max", "qwen-max"), ("qwen-max", ""))
        self.assertEqual(
            split_suffix("jjs-agent2-high", "jjs-agent"), ("jjs-agent2-high", "")
        )
        self.assertEqual(split_suffix("", "jjs-agent"), ("", ""))


if __name__ == "__main__":
    unittest.main()
