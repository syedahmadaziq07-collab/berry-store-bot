import unittest
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
import httpx,json
from hitpay_checkout_binding import bind_pending_order, SupabaseSandboxLedger, run_linked_preview
from hitpay_prepare import PaymentError,SandboxPayment

UID=91
TENANT="93c70bd3-02e4-4af0-b223-9fabbfdc0b27"
ORD="ORD-TEST1234"
BT="BT"+"A"*24
TT="TT"+"B"*24
def order(oid,**kw):
    row=dict(id=oid,user_id=UID,status="pending",amount="10.00",receipt_file_id=None,
             product_id=1,quantity=1,product_name="Product")
    if oid==BT: row["product_name"]="Berry Credits Top Up: creator"
    row.update(kw);return row

class BindingTests(unittest.TestCase):
    def test_three_flows(self):
        for oid,kind in [(ORD,"product"),(BT,"wallet"),(TT,"turnitin")]:
            b=bind_pending_order(order(oid),oid,UID)
            self.assertEqual(b.kind,kind)
            self.assertEqual(b.amount,Decimal("10.00"))
            self.assertIn(oid,b.key)
    def test_other_owner_or_status(self):
        for row in [order(ORD,user_id=9),order(ORD,status="completed"),order(ORD,receipt_file_id="receipt"),
                    order(ORD,product_id=None),order(ORD,quantity=0),order(ORD,id="ORD-OTHER")]:
            with self.assertRaises(PaymentError):bind_pending_order(row,ORD,UID)
    def test_topup_amount_server_validation(self):
        with self.assertRaises(PaymentError):bind_pending_order(order(BT,amount="5"),BT,UID)
        with self.assertRaises(PaymentError):bind_pending_order(order(BT,product_name="Other"),BT,UID)
    def test_tenant_scoped_ledger(self):
        rows=[]
        def remote(req):
            self.assertIn("/berry_hitpay_sandbox_payments",str(req.url))
            if req.method=="POST":
                data=json.loads(req.content)
                self.assertEqual(data["tenant_id"],TENANT)
                rows.append(data);return httpx.Response(201,json=[data])
            filters={k:v[3:] for k,v in req.url.params.items() if v.startswith("eq.")}
            self.assertEqual(filters["tenant_id"],TENANT)
            matches=[r for r in rows if all(str(r.get(k))==v for k,v in filters.items())]
            if req.method=="PATCH":
                for r in matches:r.update(json.loads(req.content))
            return httpx.Response(200,json=matches)
        client=httpx.Client(transport=httpx.MockTransport(remote))
        ledger=SupabaseSandboxLedger(client,"https://test.supabase.co","fake",TENANT)
        key=bind_pending_order(order(ORD),ORD,UID).key
        r,fresh=ledger.reserve(key,"product","10")
        self.assertTrue(fresh)
        self.assertFalse(ledger.reserve(key,"product","10")[1])
        ledger.attach(SandboxPayment("provider-1",r["reference"],Decimal("10.00"),"TEST"))
        self.assertTrue(ledger.complete(r["reference"],"payment-1","provider-1"))
        self.assertFalse(ledger.complete(r["reference"],"payment-1","provider-1"))
        self.assertEqual(ledger.get(r["reference"])["state"],"completed")
        with self.assertRaises(PaymentError):ledger.reserve(key,"wallet","10")

class OwnerTests(unittest.IsolatedAsyncioTestCase):
    def setup_update(self,uid=UID):
        return NS(effective_user=NS(id=uid),effective_chat=NS(id=uid,type="private"),
                  effective_message=NS(reply_text=AsyncMock(),reply_photo=AsyncMock()),
                  callback_query=None)
    async def test_non_owner_blocked(self):
        read=Mock()
        await run_linked_preview(self.setup_update(9),NS(args=[ORD]),Mock(),UID,read,AsyncMock(),True)
        read.assert_not_called()
    async def test_disabled_blocked(self):
        read=Mock()
        await run_linked_preview(self.setup_update(),NS(args=[ORD]),Mock(),UID,read,AsyncMock(),False)
        read.assert_not_called()
    async def test_turnitin_gate(self):
        service=Mock()
        await run_linked_preview(self.setup_update(),NS(args=[TT]),service,UID,Mock(return_value=order(TT)),AsyncMock(return_value=False),True)
        service.create.assert_not_called()
    async def test_three_owner_bindings(self):
        for oid,kind in [(ORD,"product"),(BT,"wallet"),(TT,"turnitin")]:
            service=Mock()
            service.create.return_value={"state":"completed","reference":"test"}
            u=self.setup_update()
            await run_linked_preview(u,NS(args=[oid]),service,UID,Mock(return_value=order(oid)),AsyncMock(return_value=True),True)
            service.create.assert_called_once_with(bind_pending_order(order(oid),oid,UID).key,kind,Decimal("10.00"))
            u.effective_message.reply_photo.assert_not_called()

if __name__=="__main__":unittest.main()
