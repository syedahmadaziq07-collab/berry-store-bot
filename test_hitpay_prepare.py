import hashlib
import hmac
import json
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock
from hitpay_prepare import (SANDBOX_URL, PaymentError, SandboxPayment,
                            create_sandbox_payment, new_reference, money,
                            verify_completion, is_owner_private)


class HitPayPreparationTests(unittest.TestCase):
    def setUp(self):
        self.ref = new_reference()
        self.expected = SandboxPayment("req-1", self.ref, Decimal("10.00"), "TEST")
        self.event = {"id": "req-1", "reference_number": self.ref,
                      "currency": "MYR", "amount": "10.00", "status": "completed",
                      "payments": [{"id": "pay-1", "status": "succeeded", "currency": "myr",
                                    "amount": "10.00", "refunded_amount": "0.00",
                                    "payment_type": "duitnow"}]}
        self.salt = "test-salt"

    def signed(self):
        raw = json.dumps(self.event).encode()
        return raw, {"Hitpay-Signature": hmac.new(self.salt.encode(), raw, hashlib.sha256).hexdigest(),
                     "Hitpay-Event-Type": "completed", "Hitpay-Event-Object": "payment_request"}

    def verify(self):
        raw, headers = self.signed()
        return verify_completion(raw, headers, self.salt, self.expected)

    def test_money(self):
        self.assertEqual(money("10"), Decimal("10.00"))
        for v in ["NaN", "Infinity", "0", "-1", "1.001", "1001", True]:
            with self.subTest(v=v), self.assertRaises(PaymentError):
                money(v)

    def test_api_sandbox_only(self):
        client = Mock()
        client.post.return_value.json.return_value = {
            "id": "req-1", "reference_number": self.ref, "currency": "MYR",
            "amount": "10.00", "status": "pending", "allow_repeated_payments": False,
            "qr_code_data": {"qr_code": "TEST"},
        }
        self.assertEqual(create_sandbox_payment(client, "sandbox-key", "10", self.ref), self.expected)
        args, kwargs = client.post.call_args
        self.assertEqual(args[0], SANDBOX_URL)
        self.assertFalse(kwargs["follow_redirects"])
        self.assertEqual(kwargs["data"]["payment_methods[]"], "duitnow")
        self.assertEqual(kwargs["data"]["amount"], "10.00")

    def test_api_mismatch(self):
        client = Mock()
        client.post.return_value.json.return_value = {
            "id": "req-1", "reference_number": self.ref, "currency": "MYR",
            "amount": "9.00", "status": "pending", "allow_repeated_payments": False,
            "qr_code_data": {"qr_code": "TEST"},
        }
        with self.assertRaises(PaymentError):
            create_sandbox_payment(client, "sandbox-key", "10", self.ref)

    def test_verified_completion(self):
        self.assertEqual(self.verify(), "pay-1")

    def test_wrong_signature(self):
        raw, headers = self.signed()
        headers["Hitpay-Signature"] = "0" * 64
        with self.assertRaises(PaymentError):
            verify_completion(raw, headers, self.salt, self.expected)

    def test_amount_mismatch(self):
        self.event["payments"][0]["amount"] = "9.00"
        with self.assertRaises(PaymentError):
            self.verify()

    def test_wrong_reference(self):
        self.event["reference_number"] = new_reference()
        with self.assertRaises(PaymentError):
            self.verify()

    def test_duplicate_payment(self):
        self.event["payments"].append(dict(self.event["payments"][0]))
        with self.assertRaises(PaymentError):
            self.verify()

    def test_refund(self):
        self.event["payments"][0]["refunded_amount"] = "1.00"
        with self.assertRaises(PaymentError):
            self.verify()

    def test_owner_guard(self):
        u = SimpleNamespace(effective_user=SimpleNamespace(id=42),
                            effective_chat=SimpleNamespace(id=42, type="private"))
        self.assertTrue(is_owner_private(u, 42))
        self.assertFalse(is_owner_private(u, 43))
        u.effective_chat.type = "group"
        self.assertFalse(is_owner_private(u, 42))


if __name__ == "__main__":
    unittest.main()
