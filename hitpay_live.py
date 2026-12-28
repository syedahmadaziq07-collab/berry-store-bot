"""Staged real HitPay API for an independently approved sales channel.
No Telegram digital checkout, wallet credit, or fulfillment is connected here.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from io import BytesIO
import hashlib
import hmac
import json
import os
import re
import uuid
from urllib.parse import urlsplit

from hitpay_prepare import PaymentError, ID_PATTERN

LIVE_URL = "https://api.hit-pay.com/v1/payment-requests"
REF_RE = re.compile(r"BERRY-LIVE-[0-9a-f]{32}")
ORDER_RE = re.compile(r"WEB-[A-Za-z0-9_-]{8,80}")
MAX_EVENT = 65536
TABLE = "berry_hitpay_live_payments"


def live_money(value):
    try:
        if isinstance(value, bool):
            raise ValueError()
        n = Decimal(str(value))
        if not n.is_finite() or not Decimal("0.01") <= n <= Decimal("1000000.00") or n != n.quantize(Decimal("0.01")):
            raise ValueError()
        return n.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        raise PaymentError("Invalid live amount") from None


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _id(value):
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise PaymentError("Invalid provider ID")
    return value


def _expiry(data):
    raw = (data.get("qr_code_data") or {}).get("qr_code_expiry") or data.get("expiry_date")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        # Do not fabricate a timezone or expiry if the provider omits it.
        return dt.astimezone(timezone.utc).isoformat() if dt.tzinfo else None
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class ExternalOrder:
    """Must be constructed from a trusted server-side independent checkout."""
    order_id: str
    amount: Decimal

    def __post_init__(self):
        if not ORDER_RE.fullmatch(self.order_id):
            raise PaymentError("Independent WEB order required")
        object.__setattr__(self, "amount", live_money(self.amount))


def validate_dynamic_qr(qr, amount):
    """Fail closed unless EMV QR contains the exact MYR amount and valid CRC."""
    import binascii
    if not isinstance(qr,str) or not qr.startswith("000201") or not 20<=len(qr)<=2048:
        raise PaymentError("Invalid live QR payload")
    raw=qr.encode("utf-8")
    tags={}
    pos=0
    try:
        while pos<len(raw):
            tag=raw[pos:pos+2].decode("ascii")
            count=int(raw[pos+2:pos+4])
            if len(tag)!=2 or not tag.isdigit() or count<=0 or pos+4+count>len(raw) or tag in tags:
                raise ValueError()
            tags[tag]=raw[pos+4:pos+4+count]
            pos+=4+count
        if (raw[-8:-4]!=b"6304" or tags.get("63",b"").upper()!=format(binascii.crc_hqx(raw[:-4],0xffff),"04X").encode()
                or tags.get("00")!=b"01" or tags.get("01")!=b"12" or tags.get("53")!=b"458"
                or live_money(tags.get("54",b"").decode("ascii"))!=live_money(amount)):
            raise ValueError()
    except (ValueError,UnicodeError,InvalidOperation):
        raise PaymentError("QR fixed amount or CRC mismatch") from None
    return qr


def create_live_request(client, key, row):
    """Real endpoint; invoked only by explicitly enabled independent service."""
    if not key or not REF_RE.fullmatch(row["reference"]):
        raise PaymentError("Invalid live reservation")
    expected = live_money(row["amount"])
    r = client.post(LIVE_URL,
        headers={"X-BUSINESS-API-KEY":key,"X-Requested-With":"XMLHttpRequest"},
        data={"amount":str(expected),"currency":"MYR","payment_methods[]":"duitnow",
              "generate_qr":"true","reference_number":row["reference"],
              "allow_repeated_payments":"false"},
        timeout=15,follow_redirects=False)
    r.raise_for_status()
    p = r.json()
    qr = (p.get("qr_code_data") or {}).get("qr_code")
    if (p.get("reference_number") != row["reference"] or p.get("status") != "pending"
            or str(p.get("currency","")).upper() != "MYR" or live_money(p.get("amount")) != expected
            or p.get("allow_repeated_payments") is not False or p.get("payment_methods") != ["duitnow"]
            or not isinstance(qr,str) or not qr.startswith("000201") or not 20 <= len(qr) <= 2048):
        raise PaymentError("Unexpected live QR response")
    validate_dynamic_qr(qr,expected)
    return {"provider_request_id":_id(p.get("id")),"qr_payload":qr,"expires_at":_expiry(p)}


def verify_live_event(raw, headers, salt):
    if not salt or not isinstance(raw,bytes) or not 0 < len(raw) <= MAX_EVENT:
        raise PaymentError("Invalid live event")
    digest = hmac.new(salt.encode(),raw,hashlib.sha256).hexdigest()
    sig = headers.get("Hitpay-Signature","")
    if not isinstance(sig,str) or not hmac.compare_digest(digest,sig):
        raise PaymentError("Invalid webhook signature")
    if headers.get("Hitpay-Event-Type") != "completed" or headers.get("Hitpay-Event-Object") != "payment_request":
        raise PaymentError("Unexpected event")
    try:
        p = json.loads(raw)
        ref = p.get("reference_number")
        if not isinstance(ref,str) or not REF_RE.fullmatch(ref) or p.get("status") != "completed" or str(p.get("currency","")).upper() != "MYR":
            raise PaymentError("Unexpected live event")
        amount = live_money(p.get("amount"))
        payments = p.get("payments")
        if not isinstance(payments,list) or len(payments) != 1:
            raise PaymentError("Expected one successful payment")
        x = payments[0]
        if (x.get("status") != "succeeded" or x.get("payment_type") != "duitnow"
                or str(x.get("currency","")).upper() != "MYR" or live_money(x.get("amount")) != amount
                or Decimal(str(x.get("refunded_amount"))) != 0):
            raise PaymentError("Invalid live completion")
        return ref,_id(p.get("id")),_id(x.get("id")),amount
    except (ValueError,TypeError,AttributeError,InvalidOperation,KeyError):
        raise PaymentError("Invalid live completion") from None


class RetryLater(RuntimeError):
    pass


class PostgrestLedger:
    """Dedicated tenant-scoped ledger, compare-and-set via atomic REST updates."""
    def __init__(self, client, base_url, service_key, tenant_id):
        u = urlsplit(base_url)
        if u.scheme != "https" or not u.hostname or not u.hostname.endswith(".supabase.co") or u.username or u.password or u.path not in ("","/"):
            raise PaymentError("Invalid live database URL")
        if not service_key:
            raise PaymentError("Live database credential required")
        self.client,self.url,self.key = client,base_url.rstrip("/")+"/rest/v1/"+TABLE,service_key
        self.tenant = str(uuid.UUID(tenant_id))

    def _request(self, method, filters, body=None, prefer="return=representation"):
        params={} if method=="POST" else {"tenant_id":"eq."+self.tenant, **filters}
        headers={"apikey":self.key,"Authorization":"Bearer "+self.key,"Prefer":prefer}
        r=self.client.request(method,self.url,params=params,json=body,headers=headers,
                              timeout=12,follow_redirects=False)
        if r.status_code == 409:
            raise PaymentError("Ledger uniqueness conflict")
        r.raise_for_status()
        rows=r.json()
        if not isinstance(rows,list):
            raise RetryLater("Ledger unavailable")
        return rows

    def get(self,reference):
        rows=self._request("GET",{"reference":"eq."+reference,"limit":"1"})
        return rows[0] if rows else None

    def by_order(self,order):
        rows=self._request("GET",{"external_order_id":"eq."+order,"limit":"1"})
        return rows[0] if rows else None

    def reserve(self, order):
        row=self.by_order(order.order_id)
        if row:
            if live_money(row["amount"]) != order.amount:
                raise PaymentError("Order amount conflict")
            return row,False
        doc={"tenant_id":self.tenant,"external_order_id":order.order_id,
             "reference":"BERRY-LIVE-"+uuid.uuid4().hex,"amount":str(order.amount),"state":"creating"}
        try:
            rows=self._request("POST",{},doc)
        except PaymentError:
            existing=self.by_order(order.order_id)
            if not existing or live_money(existing["amount"]) != order.amount:
                raise
            return existing,False
        if len(rows)!=1:
            raise RetryLater("Reservation uncertain")
        return rows[0],True

    def attach(self, reference, provider):
        rows=self._request("PATCH",{"reference":"eq."+reference,"state":"eq.creating"},
                           {**provider,"state":"pending"})
        if len(rows)!=1:
            raise RetryLater("Create response requires reconciliation")
        return rows[0]

    def unknown(self,reference):
        self._request("PATCH",{"reference":"eq."+reference,"state":"eq.creating"},{"state":"unknown"})

    def complete(self,reference,request_id,payment_id,amount):
        row=self.get(reference)
        if not row:
            raise PaymentError("Unknown live reference")
        if row["state"] in ("creating","unknown"):
            raise RetryLater("Request needs reconciliation")
        if row.get("provider_request_id") != request_id or live_money(row["amount"]) != amount:
            raise PaymentError("Live order mismatch")
        if row["state"]=="completed":
            if row.get("provider_payment_id") != payment_id:
                raise PaymentError("Conflicting payment")
            return False
        if row["state"]!="pending":
            raise PaymentError("Unexpected ledger state")
        rows=self._request("PATCH",{"reference":"eq."+reference,"state":"eq.pending",
              "provider_request_id":"eq."+request_id,"amount":"eq."+str(amount)},
              {"state":"completed","provider_payment_id":payment_id,"completed_at":_utc()})
        if len(rows)==1:
            return True
        existing=self.get(reference)
        if existing and existing.get("provider_payment_id")==payment_id and existing["state"]=="completed":
            return False
        raise RetryLater("Completion race requires retry")


@dataclass
class LiveService:
    client: object
    ledger: PostgrestLedger
    api_key: str
    salt: str

    def create(self, order):
        if not isinstance(order,ExternalOrder):
            raise PaymentError("Trusted external order required")
        row,fresh=self.ledger.reserve(order)
        if not fresh:
            return row
        try:
            result=create_live_request(self.client,self.api_key,row)
            return self.ledger.attach(row["reference"],result)
        except Exception:
            # Never retry an ambiguous provider POST automatically.
            try: self.ledger.unknown(row["reference"])
            except Exception: pass
            raise RetryLater("Live creation uncertain; reconcile provider dashboard first") from None

    def receive(self,raw,headers):
        ref,pid,payment,amount=verify_live_event(raw,headers,self.salt)
        return self.ledger.complete(ref,pid,payment,amount)


def service_from_env(base_url,service_key,tenant_id):
    if os.getenv("BERRY_HITPAY_LIVE_ENABLED","").lower()!="true":
        return None
    # Explicit separate approval gate; credentials alone cannot enable anything.
    if os.getenv("BERRY_HITPAY_LIVE_CHANNEL","")!="approved_independent_store":
        raise PaymentError("Independent approved sales channel required")
    key=os.getenv("BERRY_HITPAY_LIVE_API_KEY","").strip()
    salt=os.getenv("BERRY_HITPAY_LIVE_WEBHOOK_SALT","").strip()
    if not key or not salt:
        raise PaymentError("Missing live credentials")
    import httpx
    client=httpx.Client()
    return LiveService(client,PostgrestLedger(client,base_url,service_key,tenant_id),key,salt)


def register_live_webhook(flask_app, service):
    from flask import request,jsonify
    @flask_app.post("/webhooks/hitpay/live")
    def hitpay_live_webhook():
        if service is None:
            return jsonify(ok=False),404
        if request.content_length is not None and request.content_length>MAX_EVENT:
            return jsonify(ok=False),413
        try:
            changed=service.receive(request.stream.read(MAX_EVENT+1),request.headers)
        except PaymentError:
            return jsonify(ok=False),400
        except Exception:
            return jsonify(ok=False),503
        return jsonify(ok=True,duplicate=not changed),200


def render_live_card(row):
    """Production QR: render exact provider bytes; never reuse sandbox payload."""
    if row.get("state")!="pending" or not REF_RE.fullmatch(row["reference"]):
        raise PaymentError("Live payment not pending")
    qr=row.get("qr_payload")
    validate_dynamic_qr(qr,row["amount"])
    if row.get("expires_at") and datetime.fromisoformat(row["expires_at"].replace("Z","+00:00"))<=datetime.now(timezone.utc):
        raise PaymentError("Live QR expired")
    import qrcode
    from PIL import Image,ImageDraw
    from berry_payment_artwork import _load,_center,_png,_manual_card_matches
    code=qrcode.QRCode(box_size=1,border=4)
    code.add_data(qr.encode("utf-8"),optimize=0);code.make(fit=True)
    image=code.make_image(fill_color="black",back_color="white").convert("RGB")
    scale=350//image.width
    if scale<2: raise PaymentError("Live QR too dense")
    image=image.resize((image.width*scale,image.height*scale),Image.Resampling.NEAREST)
    canvas=_load("berry_qr_template.b64")
    canvas.paste(image,(512-image.width//2,579-image.height//2))
    draw=ImageDraw.Draw(canvas)
    _center(draw,"RM "+str(live_money(row["amount"])),840,53,"white",max_width=380)
    _center(draw,"Order "+row["external_order_id"],906,22,"#071f40",max_width=740,bold=False)
    draw.rounded_rectangle((235,941,789,983),radius=8,fill="#c5dfef")
    _center(draw,"DUITNOW QR • FIXED AMOUNT",962,22,"#071f40",max_width=530)
    _manual_card_matches(canvas,qr.encode("utf-8"))
    return _png(canvas,"berry-live-payment.png")
