"""Sequence parsing, tool policy, pricing and the spend ledger. No network, no model calls."""

import asyncio
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import auth as auth_module  # noqa: E402
from server.billing import CostMeter, hold_for  # noqa: E402
from server.config import Model, turnstile_allowlist  # noqa: E402
from server.db import Store  # noqa: E402
from server.policy import ToolPolicy  # noqa: E402
from server.sequences import SequenceError, parse  # noqa: E402

SONNET = Model("claude-sonnet-4-6", 3.0, 15.0, 0.30, 3.75, 2.0)
OPUS = Model("claude-opus-5-5", 4.0, 20.0, 0.20, 5.0, 3.0)


class SequenceTests(unittest.TestCase):
    def test_fasta_protein(self):
        p = parse(">sp|P00698|LYSC\nMRSLLILVLC FLPLAALGKV\nFGRCELAAAM*", 1000)
        self.assertEqual(p.kind, "protein")
        self.assertEqual(p.sequence, "MRSLLILVLCFLPLAALGKVFGRCELAAAM")
        self.assertEqual(p.header, "sp|P00698|LYSC")

    def test_nucleotides_and_numbering(self):
        self.assertEqual(parse("1 acgtacgtac gtacgtacgt\n21 acgt", 1000).kind, "dna")
        self.assertEqual(parse("ACGUACGUACGUACGU", 1000).kind, "rna")

    def test_rejections(self):
        for text, limit in [("", 100), ("ACGT", 100), (">a\nACGTACGTACGT\n>b\nACGTACGTACGT", 100),
                            ("ACGTACGTAC-GTACGT", 100), ("ACGTACGTACGT", 5)]:
            with self.assertRaises(SequenceError, msg=text):
                parse(text, limit)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = ToolPolicy(("generate_report", "openfold_structure"))
        self.run_dir = tempfile.mkdtemp()

    def check(self, tool, args):
        return self.policy.check(tool, args, self.run_dir)

    def test_mcp_tools(self):
        self.assertIsNone(self.check("mcp__sequence-search__search_homologs", {"sequence": "MKT"}))
        self.assertIsNotNone(self.check("mcp__literature-utilities__generate_report", {}))
        self.assertIsNotNone(self.check("mcp__paperclip__search", {}))

    def test_builtins(self):
        self.assertIsNone(self.check("ToolSearch", {"query": "select:x"}))
        for tool in ("Bash", "Write", "WebFetch", "Task", "Glob"):
            self.assertIsNotNone(self.check(tool, {}), tool)

    def test_read_scope(self):
        self.assertIsNone(self.check("Read", {"file_path": f"{self.run_dir}/.genex_sequence_ab.fasta"}))
        self.assertIsNone(self.check("Read", {"file_path": "/etc/agents/AGENTS.md"}))
        for path in ("/home/someone/.keys/anthropic.key", f"{self.run_dir}/../x", "~/.ssh/id_rsa", "/etc/agents/../passwd"):
            self.assertIsNotNone(self.check("Read", {"file_path": path}), path)

    def test_path_arguments(self):
        tool = "mcp__genome-annotation__translate_dna_to_protein"
        self.assertIsNotNone(self.check(tool, {"sequence_file": "/etc/passwd"}))
        self.assertIsNone(self.check(tool, {"sequence_file": f"{self.run_dir}/seq.fa"}))
        self.assertIsNotNone(self.check("mcp__sequence-search__mmseqs_protein", {"database": "/data/secret"}))
        self.assertIsNone(self.check("mcp__sequence-search__mmseqs_protein", {"database": "swissprot"}))
        self.assertIsNotNone(self.check("mcp__x__y", {"options": {"nested": "/root/file"}}))

    def test_allows_used_for_allowed_tools(self):
        self.assertTrue(self.policy.allows("mcp__sequence-search__search_homologs"))
        self.assertFalse(self.policy.allows("mcp__protein-analysis__openfold_structure"))


class MeterTests(unittest.TestCase):
    def test_counts_each_message_once_at_its_largest_usage(self):
        m = CostMeter({SONNET.id: SONNET}, SONNET)
        m.observe("msg1", SONNET.id, {"input_tokens": 1000, "output_tokens": 1, "cache_read_input_tokens": 10000})
        m.observe("msg1", SONNET.id, {"output_tokens": 500})
        m.observe("msg1", SONNET.id, {"input_tokens": 1000, "output_tokens": 2})
        expected = (1000 * 3.0 + 500 * 15.0 + 10000 * 0.30) / 1e6
        self.assertAlmostEqual(m.total, expected)

    def test_cache_writes_and_unknown_models(self):
        m = CostMeter({SONNET.id: SONNET, OPUS.id: OPUS}, SONNET)
        m.observe("a", "claude-sonnet-4-6-20260101", {"cache_creation_input_tokens": 1000,
                                                      "cache_creation": {"ephemeral_1h_input_tokens": 400}})
        self.assertAlmostEqual(m.total, (600 * 3.75 + 400 * 3.0 * 2) / 1e6)
        m2 = CostMeter({SONNET.id: SONNET, OPUS.id: OPUS}, SONNET)
        m2.observe("b", "claude-unknown", {"output_tokens": 1000})
        self.assertAlmostEqual(m2.total, 1000 * 20.0 / 1e6)  # priced at the dearest configured rate

    def test_hold(self):
        self.assertEqual(hold_for(OPUS, 10.0), 3.0)
        self.assertEqual(hold_for(OPUS, 1.25), 1.25)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path(tempfile.mkdtemp()) / "t.db")
        self.user = self.store.create_user("a@example.org")

    def run_row(self, run_id, hold):
        return {"id": run_id, "user_id": self.user["id"], "created_at": 0.0, "status": "queued", "model": "m",
                "seq_type": "protein", "seq_length": 10, "sequence": "MKTAYIAKQR", "question": "", "title": "t",
                "hold_usd": hold}

    def test_reserve_then_settle(self):
        self.assertEqual(self.store.create_run(self.run_row("r1", 2.0), 15.0), "ok")
        self.assertEqual(self.store.create_run(self.run_row("r2", 2.0), 15.0), "busy")
        self.assertAlmostEqual(self.store.user(self.user["id"])["held_usd"], 2.0)
        self.store.settle_run("r1", "done", 0.37)
        u = self.store.user(self.user["id"])
        self.assertAlmostEqual(u["held_usd"], 0.0)
        self.assertAlmostEqual(u["spent_usd"], 0.37)
        self.store.settle_run("r1", "done", 5.0)  # settling twice is a no-op
        self.assertAlmostEqual(self.store.user(self.user["id"])["spent_usd"], 0.37)

    def test_limit_is_enforced(self):
        self.store.set_user(self.user["id"], spent_usd=14.0)
        self.assertEqual(self.store.create_run(self.run_row("r1", 2.0), 15.0), "funds")
        self.assertEqual(self.store.create_run(self.run_row("r2", 1.0), 15.0), "ok")

    def test_concurrent_requests_reserve_once(self):
        results = []
        threads = [threading.Thread(target=lambda i=i: results.append(self.store.create_run(self.run_row(f"c{i}", 2.0), 15.0)))
                   for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count("ok"), 1)
        self.assertAlmostEqual(self.store.user(self.user["id"])["held_usd"], 2.0)

    def test_restart_settles_at_estimate(self):
        self.store.create_run(self.run_row("r1", 2.0), 15.0)
        self.store.update_run("r1", status="running", est_cost_usd=0.42)
        self.assertEqual(self.store.recover_interrupted(), 1)
        u = self.store.user(self.user["id"])
        self.assertAlmostEqual(u["spent_usd"], 0.42)
        self.assertAlmostEqual(u["held_usd"], 0.0)
        self.assertEqual(self.store.run("r1")["status"], "interrupted")


class TurnstileConfigTests(unittest.TestCase):
    def test_defaults_to_the_public_hostname(self):
        self.assertEqual(turnstile_allowlist({}, "https://sequora.bio"), ("sequora.bio",))
        self.assertEqual(turnstile_allowlist({}, "http://localhost:8710"), ("localhost",))

    def test_explicit_list_wins_and_is_normalized(self):
        section = {"hostnames": ["Sequora.bio", " www.sequora.bio "]}
        self.assertEqual(turnstile_allowlist(section, "https://sequora.bio"), ("sequora.bio", "www.sequora.bio"))

    def test_https_deployment_may_not_admit_localhost(self):
        for host in ("localhost", "127.0.0.1"):
            with self.assertRaises(SystemExit):
                turnstile_allowlist({"hostnames": ["sequora.bio", host]}, "https://sequora.bio")


class TurnstileVerifyTests(unittest.TestCase):
    """The siteverify response is checked against the widget it was issued for."""

    class Cfg:
        turnstile_secret = "secret"
        turnstile_action = "signin"
        turnstile_hostnames = ("sequora.bio",)

    def verify(self, outcome, token="token", patch_siteverify=True):
        self.seen = []

        async def fake_siteverify(payload):
            self.seen.append(payload)
            return outcome

        original = auth_module.siteverify
        if patch_siteverify:
            auth_module.siteverify = fake_siteverify
        try:
            return asyncio.run(auth_module.verify_turnstile(self.Cfg(), token, "203.0.113.7"))
        finally:
            auth_module.siteverify = original

    def test_accepts_a_good_token(self):
        self.assertTrue(self.verify({"success": True, "action": "signin", "hostname": "sequora.bio"}))
        self.assertEqual(self.seen, [{"secret": "secret", "response": "token", "remoteip": "203.0.113.7"}])

    def test_refuses_an_unsuccessful_check(self):
        self.assertFalse(self.verify({"success": False, "error-codes": ["timeout-or-duplicate"]}))

    def test_refuses_an_unreachable_siteverify(self):
        self.assertFalse(self.verify({}))

    def test_refuses_another_form_s_action(self):
        self.assertFalse(self.verify({"success": True, "action": "contact", "hostname": "sequora.bio"}))
        self.assertFalse(self.verify({"success": True, "hostname": "sequora.bio"}))

    def test_refuses_a_token_solved_on_another_hostname(self):
        self.assertFalse(self.verify({"success": True, "action": "signin", "hostname": "evil.example"}))
        self.assertFalse(self.verify({"success": True, "action": "signin"}))

    def test_never_calls_out_for_a_missing_or_oversized_token(self):
        good = {"success": True, "action": "signin", "hostname": "sequora.bio"}
        self.assertFalse(self.verify(good, token=""))
        self.assertEqual(self.seen, [])
        self.assertFalse(self.verify(good, token="x" * 2049))
        self.assertEqual(self.seen, [])


if __name__ == "__main__":
    unittest.main()
