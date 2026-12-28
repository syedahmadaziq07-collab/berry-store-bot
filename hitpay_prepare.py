"""HitPay preparation: sandbox-only adapter and isolated owner demo.
No import-time I/O, live endpoint, production orders, wallet or fulfilment.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import BytesIO
import hashlib
import hmac
import json
import re
from uuid import uuid4

SANDBOX_URL = "https://api.sandbox.hit-pay.com/v1/payment-requests"
REF_PATTERN = re.compile(r"BERRY-SANDBOX-[0-9a-f]{32}")
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,100}")


class PaymentError(ValueError):
    pass


def money(value):
    try:
        if isinstance(value, bool):
            raise ValueError()
        amount = Decimal(str(value))
        if (not amount.is_finite() or amount < Decimal("0.01")
                or amount > Decimal("1000") or amount != amount.quantize(Decimal("0.01"))):
            raise ValueError()
        return amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        raise PaymentError("Invalid demo amount") from None


def new_reference():
    return "BERRY-SANDBOX-" + uuid4().hex


@dataclass(frozen=True)
class SandboxPayment:
    request_id: str
    reference: str
    amount: Decimal
    qr_payload: str


def create_sandbox_payment(client, api_key, amount, reference):
    """Explicit sandbox call only. Caller must store reference before POST.
    Do not retry an ambiguous POST; reconcile first. No live URL override.
    """
    if not api_key or not REF_PATTERN.fullmatch(reference):
        raise PaymentError("Sandbox credentials/reference unavailable")
    expected = money(amount)
    response = client.post(
        SANDBOX_URL,
        headers={"X-BUSINESS-API-KEY": api_key, "X-Requested-With": "XMLHttpRequest"},
        data={"amount": str(expected), "currency": "MYR",
              "payment_methods[]": "duitnow", "generate_qr": "true",
              "reference_number": reference, "allow_repeated_payments": "false"},
        timeout=15, follow_redirects=False,
    )
    response.raise_for_status()
    data = response.json()
    pid = data.get("id")
    qr = (data.get("qr_code_data") or {}).get("qr_code")
    if (not isinstance(pid, str) or not ID_PATTERN.fullmatch(pid)
            or data.get("reference_number") != reference
            or str(data.get("currency", "")).upper() != "MYR"
            or money(data.get("amount")) != expected
            or data.get("status") != "pending"
            or data.get("allow_repeated_payments") is not False
            or not isinstance(qr, str) or not 1 <= len(qr) <= 2048):
        raise PaymentError("Unexpected sandbox response")
    return SandboxPayment(pid, reference, expected, qr)


def verify_completion(raw_body, headers, salt, expected):
    """Validate signed event against an existing sandbox payment.
    Pure function: never modifies a wallet, order or ledger.
    Caller must persist unique provider payment ID atomically before fulfilment.
    """
    if not salt or not isinstance(raw_body, bytes) or len(raw_body) > 65536:
        raise PaymentError("Invalid event")
    signature = headers.get("Hitpay-Signature", "")
    digest = hmac.new(salt.encode(), raw_body, hashlib.sha256).hexdigest()
    if (not isinstance(signature, str) or not hmac.compare_digest(digest, signature)):
        raise PaymentError("Invalid signature")
    if (headers.get("Hitpay-Event-Type") != "completed"
            or headers.get("Hitpay-Event-Object") != "payment_request"):
        raise PaymentError("Unexpected event type")
    try:
        data = json.loads(raw_body)
        if (not isinstance(data, dict) or data.get("id") != expected.request_id
                or data.get("reference_number") != expected.reference
                or not REF_PATTERN.fullmatch(expected.reference)
                or str(data.get("currency", "")).upper() != "MYR"
                or data.get("status") != "completed"
                or money(data.get("amount")) != expected.amount):
            raise PaymentError("Payment mismatch")
        payments = data.get("payments")
        if not isinstance(payments, list) or len(payments) != 1:
            raise PaymentError("Expected exactly one payment")
        p = payments[0]
        if (not isinstance(p, dict) or p.get("status") != "succeeded"
                or p.get("payment_type") != "duitnow"
                or str(p.get("currency", "")).upper() != "MYR"
                or money(p.get("amount")) != expected.amount
                or Decimal(str(p.get("refunded_amount"))) != 0
                or not isinstance(p.get("id"), str) or not ID_PATTERN.fullmatch(p["id"])):
            raise PaymentError("Payment mismatch")
        return p["id"]
    except (ValueError, TypeError, InvalidOperation, AttributeError, KeyError):
        raise PaymentError("Invalid completion payload") from None


def preview_png(amount, reference):
    """Local non-payable QR artwork; encodes plain demo text, not bank data."""
    import qrcode
    from PIL import Image, ImageDraw, ImageFont
    qr = qrcode.make("BERRY TEST ONLY - NOT PAYABLE - " + reference).convert("RGB")
    canvas = Image.new("RGB", (640, 760), "#f7f3ff")
    draw = ImageDraw.Draw(canvas)
    def center(text, y, size, color):
        try:
            font = ImageFont.truetype("DejaVuSans-Bold.ttf", size)
        except OSError:
            font = ImageFont.load_default()
        draw.text((320, y), text, fill=color, font=font, anchor="mm")
    center("BERRY STORE", 48, 34, "#4b267a")
    center("DUITNOW QR PREVIEW", 100, 27, "#4b267a")
    qr = qr.resize((400, 400), Image.Resampling.NEAREST)
    canvas.paste(qr, (120, 140))
    center("RM " + str(money(amount)), 584, 42, "#23113c")
    center("DEMO - NO REAL PAYMENT", 645, 24, "#a42445")
    center(reference[-12:].upper(), 702, 23, "#4b267a")
    out = BytesIO()
    canvas.save(out, format="PNG")
    out.seek(0)
    out.name = "berry-payment-demo.png"
    return out


def is_owner_private(update, admin_id):
    user = getattr(update, "effective_user", None)
    chat = getattr(update, "effective_chat", None)
    return bool(admin_id and user and chat and chat.type == "private"
                and user.id == admin_id and chat.id == admin_id)


def register_preview(app, admin_id, enabled=False):
    """No-op unless explicitly enabled. Local demo only, never touches checkout."""
    if not enabled or not admin_id:
        return
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    from telegram.ext import CommandHandler, CallbackQueryHandler

    async def preview(update, context):
        if not is_owner_private(update, admin_id):
            return
        try:
            if len(context.args) > 1:
                raise PaymentError("Invalid amount")
            amount = money(context.args[0] if context.args else "10.00")
        except PaymentError:
            await update.effective_message.reply_text("Usage: /hitpay_preview 10.00 (RM0.01–RM1000)")
            return
        ref = new_reference()
        context.user_data["berry_hitpay_preview"] = ref
        tag = ref[-16:]
        await update.effective_message.reply_photo(
            photo=preview_png(amount, ref),
            caption=f"🧪 PAYMENT PREVIEW ONLY\nOrder: {ref}\nAmount: RM {amount}\nStatus: Awaiting payment (demo)\nNo real payment or wallet credit.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✓ I've paid / Check status", callback_data=f"hp_preview:check:{tag}")],
                [InlineKeyboardButton("✕ Cancel preview", callback_data=f"hp_preview:cancel:{tag}")],
            ]),
        )

    async def action(update, context):
        q = update.callback_query
        if not is_owner_private(update, admin_id):
            await q.answer("Owner only", show_alert=True)
            return
        _, choice, tag = q.data.split(":")
        current = context.user_data.get("berry_hitpay_preview", "")
        if not current or not current.endswith(tag):
            await q.answer("Preview expired", show_alert=True)
            return
        if choice == "cancel":
            context.user_data.pop("berry_hitpay_preview", None)
            await q.answer("Preview cancelled")
            await q.edit_message_reply_markup(reply_markup=None)
            return
        await q.answer("Demo only: no payment received", show_alert=True)

    app.add_handler(CommandHandler("hitpay_preview", preview))
    app.add_handler(CallbackQueryHandler(action, pattern=r"^hp_preview:(check|cancel):[0-9a-f]{16}$"))
