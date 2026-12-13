import re
import unittest
from pathlib import Path

BOT = Path(__file__).resolve().parents[1]


class NoAgentSdkTests(unittest.TestCase):
    def test_no_agent_sdk_import(self):
        this = Path(__file__).resolve()
        hits = [
            f"{p}:{n}"
            for p in BOT.rglob("*.py")
            if p.resolve() != this
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
            if "claude_agent_sdk" in line
        ]
        self.assertEqual(hits, [])

    def test_requirements_pin_anthropic(self):
        text = (BOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertTrue(re.search(r"^anthropic==", text, re.M))
        active = [line for line in text.splitlines() if not line.startswith("#")]
        self.assertFalse([line for line in active if "claude-agent-sdk" in line])


if __name__ == "__main__":
    unittest.main()
