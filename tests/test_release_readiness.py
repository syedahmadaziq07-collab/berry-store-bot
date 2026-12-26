import json
import unittest
from uuid import uuid4

import httpx
from release_readiness import MODULE_CONTRACTS, audit_schema, bot_flags, format_bot_report
from ai_image_consent_store import ImageConsentStore
from video_myr_worker import JobError

URL = "https://fixture.supabase.co"
TENANT = str(uuid4())
KEY = "secret-fixture-not-for-display"
TICKET = str(uuid4())


class ReadinessTests(unittest.TestCase):
    def test_metadata_only_and_no_false_production_pass(self):
        def handler(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, "/rest/v1/")
            self.assertEqual(request.headers["Authorization"], "Bearer " + KEY)
            paths = {"/" + c: {} for values in MODULE_CONTRACTS.values() for c in values}
            return httpx.Response(200, json={"paths": paths, "secret": KEY})
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            report = audit_schema(URL, KEY, TENANT, c)
        self.assertFalse(report["productionVerified"])
        self.assertTrue(all(not x["unverified"] for x in report["modules"].values()))
        self.assertNotIn(KEY, str(report))
        self.assertNotIn(KEY, format_bot_report(report, bot_flags({"BOT_TOKEN": KEY})))

    def test_invalid_host_no_request(self):
        def handler(request):
            self.fail("Invalid host must not be contacted")
        with httpx.Client(transport=httpx.MockTransport(handler)) as c:
            report = audit_schema("https://fixture.supabase.co.evil.test", KEY, TENANT, c)
        self.assertEqual(report["schemaStatus"], "not_configured")

    def test_metadata_missing_is_unverified_not_zero_ready(self):
        with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(403))) as c:
            report = audit_schema(URL, KEY, TENANT, c)
        self.assertEqual(report["schemaStatus"], "metadata_unavailable")
        self.assertFalse(report["productionVerified"])
        self.assertTrue(report["modules"]["video"]["unverified"])

    def test_flag_snapshot_does_not_expose_secrets(self):
        flags = bot_flags({"BERRY_TOPUP_CHECKOUT_ENABLED": "true", "BOT_TOKEN": KEY})
        self.assertEqual(flags["BERRY_TOPUP_CHECKOUT_ENABLED"], "enabled")
        self.assertEqual(flags["BERRY_VIDEO_STUDIO_ENABLED"], "disabled")
        self.assertNotIn(KEY, str(flags))


class DurableImagePreviewTests(unittest.TestCase):
    def test_prepare_and_cancel_survive_store_restart(self):
        state = {}
        def handler(req):
            body = json.loads(req.content)
            self.assertEqual(req.url.path, "/rest/v1/rpc/berry_image_checkout")
            self.assertEqual(body["p_tenant"], TENANT)
            self.assertEqual(body["p_user"], 123)
            if body["p_action"] == "prepare":
                state.update(ticket_id=TICKET, user_id=123, state="pending",
                             payload=body["p_payload"], job=None)
            elif body["p_action"] == "cancel":
                state["state"] = "cancelled"
            return httpx.Response(200, json=state)
        transport = httpx.MockTransport(handler)
        first = ImageConsentStore(URL, KEY, TENANT, httpx.Client(transport=transport))
        second = ImageConsentStore(URL, KEY, TENANT, httpx.Client(transport=transport))
        self.addCleanup(first.close); self.addCleanup(second.close)
        result = first.checkout(123, TICKET, "prepare", {"request_hash": "a"*64})
        self.assertEqual(result["state"], "pending")
        self.assertEqual(second.checkout(123, TICKET, "get")["state"], "pending")
        self.assertEqual(second.checkout(123, TICKET, "cancel")["state"], "cancelled")

    def test_no_confirm_even_with_valid_ticket(self):
        def handler(req):
            self.fail("Confirm must not call the database")
        store = ImageConsentStore(URL, KEY, TENANT, httpx.Client(transport=httpx.MockTransport(handler)))
        self.addCleanup(store.close)
        with self.assertRaises(JobError):
            store.checkout(123, TICKET, "confirm")

    def test_wrong_owner_or_unconfirmed_cancellation_rejected(self):
        for owner, state in [(124, "cancelled"), (123, "pending")]:
            def handler(req):
                return httpx.Response(200, json={"ticket_id": TICKET, "user_id": owner,
                    "state": state, "payload": {}, "job": None})
            store = ImageConsentStore(URL, KEY, TENANT, httpx.Client(transport=httpx.MockTransport(handler)))
            self.addCleanup(store.close)
            with self.assertRaises(JobError):
                store.checkout(123, TICKET, "cancel")

    def test_wrong_host_rejected(self):
        with self.assertRaises(JobError):
            ImageConsentStore("http://fixture.supabase.co", KEY, TENANT)


if __name__ == "__main__":
    unittest.main()
