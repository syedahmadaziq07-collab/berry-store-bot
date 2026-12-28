"""Read-only checkout bindings for isolated HitPay sandbox verification.
Never settle Telegram goods, wallet, Turnitin or modify an existing order.
"""
from dataclasses import dataclass
from decimal import Decimal
import re
import uuid

from hitpay_prepare import PaymentError, money, new_reference, is_owner_private, REF_PATTERN
from hitpay_live import PostgrestLedger, RetryLater

ORDER_RE = re.compile(r"(?:ORD[A-Za-z0-9-]{1,45}|(?:BT|TT)[0-9A-F]{24})")
TOPUP = {"starter":5, "creator":10, "pro":20, "studio":50}


@dataclass(frozen=True)
class OrderBinding:
    order_id: str
    user_id: int
    kind: str
    amount: Decimal

    @property
    def key(self):
        return f"checkout:{self.kind}:{self.order_id}:{self.user_id}"


def bind_pending_order(row, order_id, user_id):
    if (not ORDER_RE.fullmatch(order_id) or not isinstance(row,dict)
            or row.get("id")!=order_id or str(row.get("user_id"))!=str(user_id)
            or row.get("status")!="pending" or row.get("receipt_file_id")):
        raise PaymentError("Order is not eligible for sandbox checkout")
    amount=money(row.get("amount"))
    if order_id.startswith("BT"):
        name=str(row.get("product_name") or "")
        plan=name.removeprefix("Berry Credits Top Up: ")
        if name!="Berry Credits Top Up: "+plan or plan not in TOPUP or amount!=Decimal(TOPUP[plan]):
            raise PaymentError("Top-up plan mismatch")
        kind="wallet"
    elif order_id.startswith("TT"):
        kind="turnitin"
    else:
        if not row.get("product_id") or not isinstance(row.get("quantity"),int) or row["quantity"]<1:
            raise PaymentError("Invalid shop order")
        kind="product"
    return OrderBinding(order_id,int(user_id),kind,amount)


class SupabaseSandboxLedger(PostgrestLedger):
    """Durable isolated test ledger. All queries scoped to the current tenant."""
    def __init__(self,client,base_url,key,tenant_id):
        super().__init__(client,base_url,key,tenant_id)
        self.url=base_url.rstrip("/")+"/rest/v1/berry_hitpay_sandbox_payments"

    def reserve(self,key,scenario,amount):
        expected=money(amount)
        if scenario not in ("product","wallet","turnitin"):
            raise PaymentError("Invalid sandbox scenario")
        if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9:-]{1,180}",key):
            raise PaymentError("Invalid sandbox key")
        def check(row):
            if row["scenario"]!=scenario or money(row["amount"])!=expected:
                raise PaymentError("Sandbox reservation mismatch")
            return row,False
        rows=self._request("GET",{"request_key":"eq."+key,"limit":"1"})
        if rows:return check(rows[0])
        doc={"tenant_id":self.tenant,"request_key":key,"scenario":scenario,
             "reference":new_reference(),"amount":str(expected),"state":"creating"}
        try:
            rows=self._request("POST",{},doc)
        except PaymentError:
            rows=self._request("GET",{"request_key":"eq."+key,"limit":"1"})
            if rows:return check(rows[0])
            raise
        if len(rows)!=1:raise RetryLater("Sandbox reservation uncertain")
        return rows[0],True

    def attach(self,payment):
        return super().attach(payment.reference,{"provider_request_id":payment.request_id,
                                                   "qr_payload":payment.qr_payload})

    def complete(self,reference,provider_id,request_id):
        row=self.get(reference)
        if not row:raise PaymentError("Unknown sandbox request")
        return super().complete(reference,request_id,provider_id,money(row["amount"]))


async def run_linked_preview(update,context,service,admin_id,read_order,validate_turnitin,enabled):
    """Owner-only sandbox QR from the authoritative pending order, no checkout writes."""
    if not enabled or service is None or not is_owner_private(update,admin_id):
        return
    q=update.callback_query
    if q:
        order_id=q.data.split(":",1)[1]
    else:
        if len(context.args)!=1:
            await update.effective_message.reply_text("Usage: /hitpay_sandbox_order ORDER_ID")
            return
        order_id=context.args[0]
    if not ORDER_RE.fullmatch(order_id):
        await update.effective_message.reply_text("Invalid order ID")
        return
    try:
        import asyncio
        row=await asyncio.to_thread(read_order,order_id,admin_id)
        binding=bind_pending_order(row,order_id,admin_id)
        if binding.kind=="turnitin":
            if not await validate_turnitin(context,order_id,admin_id):
                raise PaymentError("Turnitin is not pending payment")
        out=await asyncio.to_thread(service.create,binding.key,binding.kind,binding.amount)
        if out["state"]!="pending":
            await update.effective_message.reply_text(
                f"Sandbox status: {out['state']}\nReference: {out['reference']}\nNo real order change.")
            return
        from hitpay_staged import render_sandbox_card
        image=await asyncio.to_thread(render_sandbox_card,out)
        await update.effective_message.reply_photo(photo=image,caption=(
            "🧪 SANDBOX — NOT PAYABLE\n"
            f"Order: {binding.order_id}\nFlow: {binding.kind}\n"
            f"Amount: RM {binding.amount}\n"
            f"Reference: {out['reference']}\n"
            f"Status: /hitpay_sandbox_status {out['reference']}\n"
            "No real payment, stock, credit or Turnitin change."))
    except Exception:
        await update.effective_message.reply_text(
            "Sandbox checkout unavailable. Semak order dan status sandbox dahulu; tiada bayaran sebenar dibuat.")
