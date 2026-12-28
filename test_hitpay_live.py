import binascii, hashlib, hmac, json, os, unittest
from unittest.mock import patch
from decimal import Decimal
from flask import Flask
import httpx
from hitpay_prepare import PaymentError
from hitpay_live import (LIVE_URL, ExternalOrder, LiveService, PostgrestLedger, RetryLater,
    service_from_env, register_live_webhook, validate_dynamic_qr, render_live_card)

TENANT="93c70bd3-02e4-4af0-b223-9fabbfdc0b27"
def fake_qr(amount="10.00"):
    # Non-payable synthetic test: no merchant identifier/account information.
    value="000201010212530345854"+str(len(amount)).zfill(2)+amount+"5802MY6304"
    return value+format(binascii.crc_hqx(value.encode(),0xffff),"04X")

class MockRemote:
    def __init__(self):
        self.rows=[]; self.calls=0; self.fail=False; self.bad_amount=False
    def __call__(self,r):
        if str(r.url)==LIVE_URL:
            self.calls+=1
            if self.fail: raise httpx.ReadTimeout("mock")
            from urllib.parse import parse_qs
            d=parse_qs(r.content.decode())
            return httpx.Response(200,json=dict(id="request-"+str(self.calls),status="pending",
                amount=d["amount"][0],currency="MYR",reference_number=d["reference_number"][0],
                payment_methods=["duitnow"],allow_repeated_payments=False,
                qr_code_data={"qr_code":fake_qr("9.00" if self.bad_amount else d["amount"][0])}))
        assert r.url.host=="test.supabase.co"
        assert r.headers["authorization"]=="Bearer fake-db"
        if r.method=="POST":
            assert json.loads(r.content)["tenant_id"]==TENANT
            doc=json.loads(r.content)
            if any(x["external_order_id"]==doc["external_order_id"] for x in self.rows):
                return httpx.Response(409,json={})
            self.rows.append(doc)
            return httpx.Response(201,json=[doc])
        filters={k:v[3:] for k,v in r.url.params.items() if v.startswith("eq.")}
        assert filters["tenant_id"]==TENANT
        matches=[x for x in self.rows if all(str(x.get(k))==v for k,v in filters.items())]
        if r.method=="PATCH":
            doc=json.loads(r.content)
            if doc.get("provider_payment_id") and any(x.get("provider_payment_id")==doc["provider_payment_id"] for x in self.rows if x not in matches):
                return httpx.Response(409,json={})
            for row in matches: row.update(doc)
        return httpx.Response(200,json=matches)

class LiveTests(unittest.TestCase):
    def setUp(self):
        self.remote=MockRemote()
        self.client=httpx.Client(transport=httpx.MockTransport(self.remote))
        self.service=LiveService(self.client,PostgrestLedger(self.client,"https://test.supabase.co","fake-db",TENANT),"fake-key","fake-salt")
        app=Flask(__name__);register_live_webhook(app,self.service);self.web=app.test_client()
    def order(self,suffix="12345678"):
        return ExternalOrder("WEB-"+suffix,Decimal("10.00"))
    def event(self,row,payment="pay-1",**overrides):
        d=dict(reference_number=row["reference"],id=row["provider_request_id"],amount=row["amount"],currency="MYR",status="completed",
            payments=[dict(id=payment,status="succeeded",payment_type="duitnow",currency="MYR",amount=row["amount"],refunded_amount="0.00")])
        d.update(overrides); raw=json.dumps(d).encode()
        headers={"Hitpay-Signature":hmac.new(b"fake-salt",raw,hashlib.sha256).hexdigest(),"Hitpay-Event-Type":"completed","Hitpay-Event-Object":"payment_request"}
        return raw,headers
    def post(self,r,**kw):
        raw,headers=self.event(r,**kw)
        return self.web.post("/webhooks/hitpay/live",data=raw,headers=headers)
    def test_real_endpoint_only_mocked(self):
        r=self.service.create(self.order())
        self.assertEqual(r["state"],"pending")
        self.assertEqual(self.remote.calls,1)
        self.assertEqual(self.service.create(self.order())["reference"],r["reference"])
        self.assertEqual(self.remote.calls,1)
        self.assertEqual(render_live_card(r).read(8),b"\x89PNG\r\n\x1a\n")
    def test_event_replay(self):
        r=self.service.create(self.order())
        self.assertFalse(self.post(r).json["duplicate"])
        self.assertTrue(self.post(r).json["duplicate"])
        self.assertEqual(self.post(r,payment="wrong").status_code,400)
    def test_wrong_amount_and_currency(self):
        r=self.service.create(self.order())
        self.assertEqual(self.post(r,amount="9.00").status_code,400)
        self.assertEqual(self.post(r,currency="USD").status_code,400)
        self.assertEqual(self.service.ledger.get(r["reference"])["state"],"pending")
    def test_bad_sig(self):
        r=self.service.create(self.order())
        raw,headers=self.event(r);headers["Hitpay-Signature"]="bad"
        self.assertEqual(self.web.post("/webhooks/hitpay/live",data=raw,headers=headers).status_code,400)
    def test_cross_order_replay(self):
        a=self.service.create(self.order());b=self.service.create(self.order("87654321"))
        self.assertEqual(self.post(a).status_code,200)
        self.assertEqual(self.post(b).status_code,400)
    def test_uncertain_no_retry(self):
        self.remote.fail=True
        with self.assertRaises(RetryLater):self.service.create(self.order())
        self.remote.fail=False
        self.assertEqual(self.service.create(self.order())["state"],"unknown")
        self.assertEqual(self.remote.calls,1)
    def test_qr_amount_crc(self):
        validate_dynamic_qr(fake_qr(),Decimal("10"))
        with self.assertRaises(PaymentError):validate_dynamic_qr(fake_qr("9.00"),Decimal("10"))
        with self.assertRaises(PaymentError):validate_dynamic_qr(fake_qr()[:-1]+"X",Decimal("10"))
        self.remote.bad_amount=True
        with self.assertRaises(RetryLater):self.service.create(self.order())
    def test_reject_telegram_order_ids(self):
        for key in ["ORD12345678","BT12345678","TT12345678"]:
            with self.assertRaises(PaymentError):ExternalOrder(key,Decimal("10"))
    def test_live_disabled_by_default(self):
        with patch.dict(os.environ,{"BERRY_HITPAY_LIVE_API_KEY":"fake","BERRY_HITPAY_LIVE_WEBHOOK_SALT":"fake"},clear=True):
            self.assertIsNone(service_from_env("","",TENANT))
        with patch.dict(os.environ,{"BERRY_HITPAY_LIVE_ENABLED":"true"},clear=True):
            with self.assertRaises(PaymentError):service_from_env("","",TENANT)
        app=Flask("off");register_live_webhook(app,None)
        self.assertEqual(app.test_client().post("/webhooks/hitpay/live").status_code,404)

if __name__=="__main__":unittest.main()
