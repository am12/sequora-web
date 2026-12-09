"""HTTP API: sign-in, sessions, run submission, ownership and the event stream.

The agent is replaced by a stub, so these tests make no model calls.
"""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from starlette.testclient import TestClient  # noqa: E402

from server import auth as auth_module  # noqa: E402
from server import config as config_module  # noqa: E402
from server.app import create_app  # noqa: E402

CONFIG = """
[server]
public_url = "http://testserver"
data_dir = "{data}"
[anthropic]
api_key_env = "SEQUORA_TEST_KEY"
relay_port = 18711
[budget]
per_user_usd = 15.0
min_balance_to_start_usd = 0.5
daily_global_usd = 0
total_global_usd = {total}
max_concurrent_runs = 2
[model]
id = "claude-sonnet-5-5"
input = 2.0
output = 10.0
cache_read = 0.2
cache_write = 2.5
max_run_usd = 1.5
[auth]
admin_emails = ["admin@example.org"]
[email]
provider = "console"
dev_echo_code = true
[sequora]
root = "{root}/sequora"
site_config = "{root}/sequora/site.toml"
"""

LYSOZYME = "MRSLLILVLCFLPLAALGKVFGRCELAAAMKRHGLDNYRGYSLGNWVCAAKFESNFNTQATNRNTDGSTDYGILQ"


def stub_execute(charge):
    """Replace RunManager._execute: emit a short trace, then settle like the real one."""
    async def _execute(self, run_id, user_id, parsed, question, model, hold):
        async with self.slots:
            self.waiting.remove(run_id)
            await self._emit(run_id, {"type": "status", "phase": "starting"})
            await self._emit(run_id, {"type": "tool_start", "id": "t1", "tool": "search_homologs", "server": "sequence-search", "input": {}})
            await self._emit(run_id, {"type": "tool_end", "id": "t1", "ok": True, "detail": "{}"})
            result = {"summary": "Lysozyme C [UniProt:P00698].", "claims": []}
            await self.store.call(self.store.settle_run, run_id, "done", charge, result_json=json.dumps(result))
            await self._emit(run_id, {"type": "end", "status": "done", "error": None, "cost_usd": charge, "result": result})
            live = self.live[run_id]
            async with live.changed:
                live.finished = True
                live.changed.notify_all()
    return _execute


class ApiBase(unittest.TestCase):
    total_cap = 0
    extra_config = ""     # appended to CONFIG, for tests that need another section

    def setUp(self):
        os.environ["SEQUORA_TEST_KEY"] = "test-key"
        data = tempfile.mkdtemp()
        cfg_path = Path(data) / "config.toml"
        cfg_path.write_text(CONFIG.format(data=data, root=ROOT, total=self.total_cap) + self.extra_config)
        from server import runner
        self._orig = runner.RunManager._execute
        runner.RunManager._execute = stub_execute(0.31)
        # Entering the client keeps one event loop alive across requests, as a
        # real server does, so runs started by one request can finish.
        self.client = TestClient(create_app(config_module.load(cfg_path)))
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        from server import runner
        runner.RunManager._execute = self._orig

    def sign_in(self, client, email):
        r = client.post("/api/auth/start", json={"email": email})
        self.assertEqual(r.status_code, 200, r.text)
        r = client.post("/api/auth/verify", json={"email": email, "code": r.json()["dev_code"]})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["me"]

class ApiTests(ApiBase):
    def test_failed_email_reports_reason_and_revokes_unsent_code(self):
        observed = {}

        async def refuse_email(cfg, email, code):
            observed['code'] = code
            raise auth_module.AuthError('The recipient must be verified by the email provider.',
                                        403, 'email_recipient_unverified')

        with patch.object(auth_module, 'send_code', side_effect=refuse_email):
            response = self.client.post('/api/auth/start', json={'email': 'a@example.org'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['code'], 'email_recipient_unverified')
        self.assertIn('must be verified', response.json()['error'])
        response = self.client.post('/api/auth/verify', json={'email': 'a@example.org', 'code': observed['code']})
        self.assertEqual(response.status_code, 400)
        self.assertIn('expired', response.json()['error'])

    def test_admin_traffic_counts_only_public_page_gets(self):
        self.assertEqual(self.client.get('/api/admin').status_code, 404)
        self.client.get('/')
        self.client.get('/app?not_saved=private')
        self.client.head('/')
        self.client.get('/admin')
        self.client.get('/api/config')
        self.client.get('/assets/js/admin.js')
        self.client.get('/does-not-exist')
        self.sign_in(self.client, 'admin@example.org')
        response = self.client.get('/api/admin?days=7')
        self.assertEqual(response.headers['cache-control'], 'no-store')
        data = response.json()
        self.assertEqual(data['traffic']['period_views'], 2)
        self.assertEqual({r['path']: r['views'] for r in data['traffic']['by_path']}, {'/': 1, '/app': 1})
        self.assertEqual(len(data['daily']), 7)
        self.assertEqual(data['daily'][-1]['page_views'], 2)
        self.assertNotIn('not_saved', response.text)

    def test_admin_query_metrics_and_access(self):
        self.sign_in(self.client, 'a@example.org')
        run_id = self.client.post('/api/runs', json={'sequence': LYSOZYME, 'question': 'What is it?'}).json()['id']
        with self.client.stream('GET', f'/api/runs/{run_id}/events') as stream:
            list(stream.iter_text())
        self.assertEqual(self.client.get('/api/admin').status_code, 404)
        self.assertEqual(self.client.post('/api/admin/users/1', json={'limit_usd': 100}).status_code, 404)
        self.sign_in(self.client, 'admin@example.org')
        data = self.client.get('/api/admin?days=7').json()
        self.assertEqual(data['users_summary']['total'], 2)
        self.assertEqual(data['users_summary']['new'], 2)
        self.assertEqual(data['period']['queries'], 1)
        self.assertEqual(data['period']['querying_users'], 1)
        self.assertEqual(data['runs']['by_status'], {'done': 1})
        self.assertEqual(data['queries'][0]['question'], 'What is it?')
        self.assertNotIn('sequence', data['queries'][0])
        self.assertNotIn('model', data['queries'][0])
        self.assertEqual(data['daily'][-1]['queries'], 1)
        self.assertEqual(self.client.get('/api/admin?query_offset=50').json()['queries'], [])

    def test_admin_parameters_and_finite_limits(self):
        self.sign_in(self.client, 'admin@example.org')
        for params in ('days=1', 'days=invalid', 'user_offset=-1', 'query_offset=1000001'):
            self.assertEqual(self.client.get('/api/admin?' + params).status_code, 400)
        for value in ('nan', 'inf', -1):
            self.assertEqual(self.client.post('/api/admin/users/1', json={'limit_usd': value}).status_code, 400)

    def test_analytics_failure_does_not_break_pages(self):
        with patch('server.db.Store.record_page_view', side_effect=RuntimeError('storage unavailable')):
            self.assertEqual(self.client.get('/').status_code, 200)

    def test_sign_in_and_balance(self):
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        me = self.sign_in(self.client, "Visitor@Example.org")
        self.assertEqual(me["email"], "visitor@example.org")
        self.assertEqual(me["balance"]["remaining_usd"], 15.0)
        self.assertFalse(me["is_admin"])

    def test_wrong_code_and_lockout(self):
        self.client.post("/api/auth/start", json={"email": "x@example.org"})
        for _ in range(5):
            r = self.client.post("/api/auth/verify", json={"email": "x@example.org", "code": "000000"})
        self.assertIn(r.status_code, (400,))
        r = self.client.post("/api/auth/verify", json={"email": "x@example.org", "code": "123456"})
        self.assertIn("expired", r.json()["error"])

    def test_requests_must_be_same_origin_json(self):
        r = self.client.post("/api/auth/start", content="email=a@b.org", headers={"content-type": "application/x-www-form-urlencoded"})
        self.assertEqual(r.status_code, 415)
        r = self.client.post("/api/auth/start", json={"email": "a@b.org"}, headers={"origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_run_lifecycle_and_charge(self):
        self.sign_in(self.client, "a@example.org")
        r = self.client.post("/api/runs", json={"sequence": LYSOZYME, "question": "What is it?", "title": "Lysozyme"})
        self.assertEqual(r.status_code, 201, r.text)
        run_id = r.json()["id"]
        self.assertEqual(r.json()["me"]["balance"]["held_usd"], 1.5)

        with self.client.stream("GET", f"/api/runs/{run_id}/events") as stream:
            body = "".join(stream.iter_text())
        events = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: {") and '"type"' in line]
        self.assertEqual([e["type"] for e in events][-1], "end")
        self.assertIn("tool_start", [e["type"] for e in events])

        me = self.client.get("/api/me").json()
        self.assertAlmostEqual(me["balance"]["spent_usd"], 0.31)
        self.assertAlmostEqual(me["balance"]["held_usd"], 0.0)
        run = self.client.get(f"/api/runs/{run_id}").json()
        self.assertEqual(run["status"], "done")
        self.assertEqual(run["title"], "Lysozyme")
        self.assertEqual(len(self.client.get("/api/runs").json()["runs"]), 1)

        # Replay after completion comes from the database.
        with self.client.stream("GET", f"/api/runs/{run_id}/events?after=2") as stream:
            replay = "".join(stream.iter_text())
        self.assertIn('"type":"end"', replay)

    def test_validation_and_ownership(self):
        self.sign_in(self.client, "a@example.org")
        self.assertEqual(self.client.post("/api/runs", json={"sequence": "ACGT"}).status_code, 400)
        run_id = self.client.post("/api/runs", json={"sequence": LYSOZYME}).json()["id"]

        other = TestClient(self.client.app)
        self.sign_in(other, "b@example.org")
        self.assertEqual(other.get(f"/api/runs/{run_id}").status_code, 404)
        self.assertEqual(other.get(f"/api/runs/{run_id}/events").status_code, 404)
        self.assertEqual(other.get("/api/admin").status_code, 404)

        admin = TestClient(self.client.app)
        self.sign_in(admin, "admin@example.org")
        overview = admin.get("/api/admin").json()
        self.assertEqual(len(overview["users"]), 3)
        self.assertEqual(admin.get(f"/api/runs/{run_id}").status_code, 200)

    def test_balance_gate(self):
        self.sign_in(self.client, "poor@example.org")
        admin = TestClient(self.client.app)
        self.sign_in(admin, "admin@example.org")
        uid = next(u["id"] for u in admin.get("/api/admin").json()["users"] if u["email"] == "poor@example.org")
        admin.post(f"/api/admin/users/{uid}", json={"limit_usd": 0.4})
        r = self.client.post("/api/runs", json={"sequence": LYSOZYME})
        self.assertEqual(r.status_code, 402)

    def test_pages_have_security_headers(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("default-src 'self'", r.headers["content-security-policy"])
        config_text = self.client.get("/api/config").text
        self.assertNotIn("test-key", config_text)
        self.assertNotIn("claude", config_text)  # the model is not disclosed
        run_id = None
        self.sign_in(self.client, "a@example.org")
        run_id = self.client.post("/api/runs", json={"sequence": LYSOZYME}).json()["id"]
        self.assertNotIn("model", self.client.get(f"/api/runs/{run_id}").json())
        self.assertEqual(self.client.get("/healthz").json()["ok"], True)

    def test_agent_environment_holds_no_credential(self):
        self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "sequora-relay-only")
        self.assertNotIn("test-key", "".join(os.environ.values()))



class TotalCapTests(ApiBase):
    """A lifetime cap below one run's hold refuses new runs without revealing figures."""
    total_cap = 1.0

    def test_total_cap_refuses_without_figures(self):
        self.sign_in(self.client, "a@example.org")
        r = self.client.post("/api/runs", json={"sequence": LYSOZYME})
        self.assertEqual(r.status_code, 503)
        self.assertNotRegex(r.json()["error"], r"\$|\d")
        self.assertNotIn("total", self.client.get("/api/config").text)


class TurnstileConfigurationTests(unittest.TestCase):
    def config(self, directory, turnstile):
        path = Path(directory) / 'config.toml'
        path.write_text(CONFIG.format(data=directory, root=ROOT, total=0) + turnstile)
        return path

    def test_empty_secret_cannot_silently_disable_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            secret = Path(directory) / 'turnstile.secret'
            secret.write_text(' \n')
            path = self.config(directory, f'\n[turnstile]\nsite_key="public-key"\nsecret_key_file="{secret}"\n')
            with patch.dict(os.environ, {'SEQUORA_TEST_KEY': 'test-key'}):
                with self.assertRaisesRegex(SystemExit, 'Turnstile secret is empty'):
                    config_module.load(path)

    def test_disabled_widget_does_not_load_an_unused_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.config(directory, '\n[turnstile]\nsite_key=""\nsecret_key_file="/unused/missing.secret"\n')
            with patch.dict(os.environ, {'SEQUORA_TEST_KEY': 'test-key'}):
                cfg = config_module.load(path)
            self.assertEqual(cfg.turnstile_secret, '')


class TurnstileGateTests(ApiBase):
    """With a site key configured, /api/auth/start demands a token Cloudflare vouches for."""

    extra_config = """
[turnstile]
site_key = "0x4AAAAAAGmq8BAArv7nKvQl"
secret_key_env = "SEQUORA_TEST_TURNSTILE_SECRET"
"""

    def setUp(self):
        os.environ["SEQUORA_TEST_TURNSTILE_SECRET"] = "turnstile-secret"
        self.calls = []
        self.outcome = {"success": True, "action": "signin", "hostname": "testserver"}

        async def fake_siteverify(payload):
            self.calls.append(payload)
            return self.outcome

        self._orig_siteverify = auth_module.siteverify
        auth_module.siteverify = fake_siteverify
        super().setUp()

    def tearDown(self):
        auth_module.siteverify = self._orig_siteverify
        os.environ.pop("SEQUORA_TEST_TURNSTILE_SECRET", None)
        super().tearDown()

    def start(self, **body):
        return self.client.post("/api/auth/start", json={"email": "a@example.org", **body})

    def test_site_key_is_published_and_the_secret_is_not(self):
        cfg = self.client.get("/api/config").json()
        self.assertEqual(cfg["turnstile_site_key"], "0x4AAAAAAGmq8BAArv7nKvQl")
        self.assertEqual(cfg["turnstile_action"], "signin")
        self.assertNotIn("turnstile-secret", self.client.get("/api/config").text)

    def test_a_vouched_token_is_accepted(self):
        r = self.start(turnstile="good-token")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.calls[0]["secret"], "turnstile-secret")
        self.assertEqual(self.calls[0]["response"], "good-token")

    def test_no_token_is_refused_without_calling_cloudflare(self):
        self.assertEqual(self.start().status_code, 400)
        self.assertEqual(self.calls, [])

    def test_a_token_cloudflare_rejects_is_refused(self):
        self.outcome = {"success": False, "error-codes": ["timeout-or-duplicate"]}
        self.assertEqual(self.start(turnstile="replayed").status_code, 400)

    def test_a_token_from_another_page_is_refused(self):
        self.outcome = {"success": True, "action": "signin", "hostname": "evil.example"}
        self.assertEqual(self.start(turnstile="elsewhere").status_code, 400)

    def test_a_token_for_another_action_is_refused(self):
        self.outcome = {"success": True, "action": "other-form", "hostname": "testserver"}
        self.assertEqual(self.start(turnstile="other-action").status_code, 400)


if __name__ == "__main__":
    asyncio.set_event_loop_policy(None)
    unittest.main()
