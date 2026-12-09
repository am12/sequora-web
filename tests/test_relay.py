"""Model relay: run tokens, credential swap, path limits, budget stop. Uses a mock upstream."""

import asyncio
import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from server.billing import CostMeter  # noqa: E402
from server.config import Model  # noqa: E402
from server.relay import Relay  # noqa: E402

MODEL = Model("claude-sonnet-5-5", 2.0, 10.0, 0.2, 2.5, 1.5)


class FakeConfig:
    upstream_url = "https://upstream.test"
    api_key = "real-key"
    gateway_token = ""
    relay_port = 18711


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.seen = []

        def upstream(request: httpx.Request) -> httpx.Response:
            self.seen.append(request)
            return httpx.Response(200, headers={"content-type": "text/event-stream", "request-id": "req_1"},
                                  content=b"event: message_start\ndata: {}\n\n")

        self.cfg = FakeConfig()
        self.relay = Relay(self.cfg, transport=httpx.MockTransport(upstream))
        self.client = TestClient(self.relay.app)
        self.token = self.relay.grant("run1", "u7", limit_usd=1.5, ttl_s=60)

    def post(self, path="/v1/messages?beta=true", token=None, headers=None):
        h = {"x-api-key": token or self.token, "anthropic-version": "2023-06-01", **(headers or {})}
        return self.client.post(path, content=json.dumps({"model": "x"}), headers=h)

    def test_swaps_run_token_for_real_key(self):
        r = self.post(headers={"authorization": "Bearer other"})
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"message_start", r.content)
        sent = self.seen[0]
        self.assertEqual(str(sent.url), "https://upstream.test/v1/messages?beta=true")
        self.assertEqual(sent.headers["x-api-key"], "real-key")
        self.assertNotIn("authorization", sent.headers)
        self.assertEqual(sent.headers["anthropic-version"], "2023-06-01")
        self.assertNotIn(self.token, json.dumps(dict(sent.headers)))

    def test_unknown_or_revoked_tokens_are_refused(self):
        self.assertEqual(self.post(token="sq-run-guess").status_code, 401)
        self.relay.revoke(self.token)
        self.assertEqual(self.post().status_code, 401)
        self.assertEqual(self.seen, [])

    def test_only_model_api_paths(self):
        self.assertEqual(self.post(path="/api/oauth/profile").status_code, 404)
        self.assertEqual(self.seen, [])

    def test_budget_stop(self):
        meter = CostMeter({MODEL.id: MODEL}, MODEL)
        self.relay.grants[self.token].meter = meter
        self.assertEqual(self.post().status_code, 200)
        meter.observe("m1", MODEL.id, {"output_tokens": 200_000})  # $2.00 > $1.50 limit
        r = self.post()
        self.assertEqual(r.status_code, 400)
        self.assertIn("spending limit", r.json()["error"]["message"])
        self.assertEqual(len(self.seen), 1)

    def test_gateway_mode_sends_gateway_token_and_metadata(self):
        self.cfg.api_key, self.cfg.gateway_token = "", "aig-token"
        self.assertEqual(self.post().status_code, 200)
        sent = self.seen[0]
        self.assertNotIn("x-api-key", sent.headers)
        self.assertEqual(sent.headers["cf-aig-authorization"], "Bearer aig-token")
        self.assertEqual(json.loads(sent.headers["cf-aig-metadata"]), {"user": "u7", "run": "run1"})

    def tearDown(self):
        asyncio.run(self.relay.close())


if __name__ == "__main__":
    unittest.main()
