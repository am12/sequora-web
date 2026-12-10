"""Website effort reaches the actual SDK/CLI without changing the research agent."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "sequora"))

from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
from genex_sdk.agent import SequenceAnalysisAgent
from server.agent import DemoAgent
from server.config import load
from server.policy import ToolPolicy


class AgentEffortTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        config_path = self.root / "config.toml"
        config_path.write_text('''
[server]
public_url = "http://testserver"
[anthropic]
api_key_env = "SEQUORA_OPTIONS_TEST_KEY"
[model]
id = "claude-sonnet-5-5"
input = 2.0
output = 10.0
cache_read = 0.2
cache_write = 2.5
max_run_usd = 1.50
[email]
provider = "console"
dev_echo_code = true
''')
        with patch.dict(os.environ, {"SEQUORA_OPTIONS_TEST_KEY": "test-key"}):
            self.cfg = load(config_path)

    def agent(self, cfg):
        async def emit(event):
            pass
        return DemoAgent(cfg, cfg.model, ToolPolicy(()), self.root, cfg.model.max_run_usd,
                         emit, self.root / "claude", "http://127.0.0.1:18711", "test-run-token")

    def test_default_xhigh_is_adaptive_and_reaches_cli(self):
        self.assertEqual(self.cfg.reasoning_effort, "xhigh")
        agent = self.agent(self.cfg)
        options = agent._build_options()
        self.assertEqual(agent.reasoning_effort, "xhigh")
        self.assertEqual(options.effort, "xhigh")
        self.assertEqual(options.env["CLAUDE_CODE_EFFORT_LEVEL"], "xhigh")
        self.assertEqual(options.thinking, {"type": "adaptive"})
        self.assertIsNone(options.max_thinking_tokens)
        self.assertEqual(options.max_budget_usd, 1.2)
        transport = SubprocessCLITransport(prompt="test", options=options)
        if transport._cli_path is None:
            transport._cli_path = transport._find_cli()
        command = transport._build_command()
        self.assertEqual(command[command.index("--effort") + 1], "xhigh")
        self.assertEqual(command[command.index("--thinking") + 1], "adaptive")
        self.assertNotIn("--max-thinking-tokens", command)

    def test_explicit_lower_effort_is_respected(self):
        for effort in ("low", "medium", "high", "max"):
            with self.subTest(effort=effort):
                options = self.agent(replace(self.cfg, reasoning_effort=effort))._build_options()
                self.assertEqual(options.effort, effort)
                self.assertEqual(options.thinking, {"type": "adaptive"})

    def test_website_override_does_not_change_research_instances(self):
        self.agent(self.cfg)
        research = SequenceAnalysisAgent(model=self.cfg.model.id, reasoning_effort="high")
        self.assertEqual(research.reasoning_effort, "high")


if __name__ == "__main__":
    unittest.main()
