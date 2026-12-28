import hashlib, hmac, json, os, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
from flask import Flask
from hitpay_prepare import PaymentError, SANDBOX_URL
from hitpay_staged import SandboxLedger, SandboxService, register_webhook, service_from_env, render_sandbox_card

class Response:
    def __init__(self, doc): self.doc = doc
    def raise_for_status(self): pass
    def json(self): return self.doc

class FakeProvider:
    def __init__(self): self.calls = []; self.fail = False
    def post(self, url, **kw):
        self.calls.append((url, kw))
        if self.fail: raise TimeoutError()
        d = kw["data"]
        return Response(dict(id="request-" + str(len(self.calls)), reference_number=d["reference_number"],
            amount=d["amount"], currency="MYR", status="pending", allow_repeated_payments=False,
            qr_code_data={"qr_code":"https://securecheckout.sandbox.hit-pay.com/test/" + str(len(self.calls))}))

class StagedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name)/"sandbox.sqlite3")
        self.fake = FakeProvider()
        self.service = SandboxService(self.fake, "sandbox-key", "sandbox-salt", SandboxLedger(self.path))
        self.app = Flask(__name__)
        register_webhook(self.app,self.service)
        self.web = self.app.test_client()

    def tearDown(self): self.temp.cleanup()
    def event(self,row,payment="payment-1",**overrides):
        data=dict(id=row["provider_request_id"],reference_number=row["reference"],currency="MYR",
            status="completed",amount=row["amount"],payments=[dict(id=payment,status="succeeded",
            payment_type="duitnow",currency="MYR",amount=row["amount"],refunded_amount="0.00")])
        data.update(overrides)
        raw=json.dumps(data).encode()
        headers={"Hitpay-Signature":hmac.new(b"sandbox-salt",raw,hashlib.sha256).hexdigest(),
            "Hitpay-Event-Type":"completed","Hitpay-Event-Object":"payment_request"}
        return raw,headers

    def post(self,row,**overrides):
        raw,headers=self.event(row,**overrides)
        return self.web.post("/webhooks/hitpay/sandbox",data=raw,headers=headers)

    def test_all_scenarios(self):
        for i,kind in enumerate(("product","wallet","turnitin")):
            row=self.service.create("key"+str(i),kind,"10.00")
            self.assertEqual(row["scenario"],kind)
            self.assertEqual(self.fake.calls[-1][0],SANDBOX_URL)
            self.assertEqual(self.fake.calls[-1][1]["data"]["amount"],"10.00")
            self.assertEqual(self.post(row,payment="p"+str(i)).status_code,200)
            self.assertEqual(SandboxLedger(self.path).get(row["reference"])["state"],"completed")

    def test_duplicate_request_and_webhook(self):
        row=self.service.create("same","wallet","5")
        self.assertEqual(row,self.service.create("same","wallet","5.00"))
        self.assertEqual(len(self.fake.calls),1)
        self.assertFalse(self.post(row).json["duplicate"])
        self.assertTrue(self.post(row).json["duplicate"])
        self.assertEqual(self.post(row,payment="different").status_code,400)

    def test_mismatch_and_wrong_signature(self):
        row=self.service.create("key","product","10")
        self.assertEqual(self.post(row,amount="9.00").status_code,400)
        self.assertEqual(self.post(row,currency="USD").status_code,400)
        raw,headers=self.event(row)
        headers["Hitpay-Signature"]="bad"
        self.assertEqual(self.web.post("/webhooks/hitpay/sandbox",data=raw,headers=headers).status_code,400)
        self.assertEqual(self.service.ledger.get(row["reference"])["state"],"pending")

    def test_payment_id_unique(self):
        a=self.service.create("a","product","10")
        b=self.service.create("b","wallet","10")
        self.assertEqual(self.post(a).status_code,200)
        self.assertEqual(self.post(b).status_code,400)
        self.assertEqual(self.service.ledger.get(b["reference"])["state"],"pending")

    def test_ambiguous_create_not_retried(self):
        self.fake.fail=True
        with self.assertRaises(PaymentError): self.service.create("key","turnitin","10")
        self.fake.fail=False
        self.assertEqual(self.service.create("key","turnitin","10")["state"],"unknown")
        self.assertEqual(len(self.fake.calls),1)

    def test_disabled_or_live_fails_closed(self):
        with patch.dict(os.environ,{},clear=True):
            self.assertIsNone(service_from_env())
        with patch.dict(os.environ,{"BERRY_HITPAY_SANDBOX_ENABLED":"true","BERRY_HITPAY_MODE":"live"},clear=True):
            with self.assertRaises(PaymentError): service_from_env()

    def test_sandbox_artwork(self):
        row=self.service.create("key","product","10")
        f=render_sandbox_card(row)
        self.assertEqual(f.read(8),b"\x89PNG\r\n\x1a\n")

if __name__=="__main__": unittest.main()
