"""Disabled-by-default HitPay sandbox harness. Never writes Berry production orders."""
from dataclasses import dataclass
from contextlib import contextmanager
from decimal import Decimal
from io import BytesIO
import hashlib
import hmac
import json
import os
import re
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

from hitpay_prepare import (PaymentError, SandboxPayment, money, new_reference,
                            create_sandbox_payment, verify_completion, is_owner_private,
                            REF_PATTERN)

KINDS = {"product", "wallet", "turnitin"}
MAX_EVENT = 65536
LOCAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS sandbox_payments (
    reference TEXT PRIMARY KEY,
    request_key TEXT NOT NULL UNIQUE,
    scenario TEXT NOT NULL CHECK(scenario IN ('product','wallet','turnitin')),
    amount TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('creating','pending','unknown','completed')),
    provider_request_id TEXT UNIQUE,
    qr_payload TEXT,
    provider_payment_id TEXT UNIQUE,
    created_at TEXT NOT NULL,
    completed_at TEXT
);
"""


def _stamp():
    return datetime.now(timezone.utc).isoformat()


class SandboxLedger:
    """SQLite is only for isolated tests; require explicit persistent path."""
    def __init__(self, path):
        p = Path(path)
        if not p.is_absolute() or not p.parent.is_dir():
            raise PaymentError("Explicit persistent sandbox database path required")
        self.path = str(p)
        with self._connect() as db:
            db.executescript(LOCAL_SCHEMA)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, reference):
        with self._connect() as db:
            row = db.execute("SELECT * FROM sandbox_payments WHERE reference=?", (reference,)).fetchone()
            return dict(row) if row else None

    def reserve(self, key, scenario, amount):
        if scenario not in KINDS:
            raise PaymentError("Invalid sandbox scenario")
        expected = str(money(amount))
        reference = new_reference()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sandbox_payments WHERE request_key=?", (key,)).fetchone()
            if row:
                if row["amount"] != expected or row["scenario"] != scenario:
                    raise PaymentError("Idempotency conflict")
                return dict(row), False
            db.execute("INSERT INTO sandbox_payments(reference,request_key,scenario,amount,state,created_at) VALUES(?,?,?,?,?,?)",
                       (reference, key, scenario, expected, "creating", _stamp()))
        return self.get(reference), True

    def attach(self, payment):
        with self._connect() as db:
            changed = db.execute("""UPDATE sandbox_payments SET state='pending', provider_request_id=?, qr_payload=?
                WHERE reference=? AND state='creating' AND amount=?""",
                (payment.request_id, payment.qr_payload, payment.reference, str(payment.amount))).rowcount
            if changed != 1:
                raise PaymentError("Sandbox reservation conflict")
        return self.get(payment.reference)

    def unknown(self, reference):
        with self._connect() as db:
            db.execute("UPDATE sandbox_payments SET state='unknown' WHERE reference=? AND state='creating'", (reference,))

    def complete(self, reference, provider_id, request_id):
        """One atomic transition, including replay and unique provider payment ID."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM sandbox_payments WHERE reference=?", (reference,)).fetchone()
            if not row or row["provider_request_id"] != request_id:
                raise PaymentError("Unknown sandbox request")
            if row["state"] == "completed":
                if row["provider_payment_id"] != provider_id:
                    raise PaymentError("Conflicting completion")
                return False
            if row["state"] != "pending":
                raise PaymentError("Sandbox request not pending")
            try:
                db.execute("""UPDATE sandbox_payments SET state='completed',provider_payment_id=?,completed_at=?
                    WHERE reference=? AND state='pending'""", (provider_id, _stamp(), reference))
            except sqlite3.IntegrityError:
                raise PaymentError("Provider payment already assigned") from None
            return True


@dataclass
class SandboxService:
    client: object
    api_key: str
    salt: str
    ledger: SandboxLedger

    def create(self, request_key, scenario, amount):
        row, fresh = self.ledger.reserve(request_key, scenario, amount)
        if not fresh:
            return row
        try:
            p = create_sandbox_payment(self.client, self.api_key, row["amount"], row["reference"])
            return self.ledger.attach(p)
        except Exception:
            # A POST may have succeeded remotely even if response was lost.
            # Never issue another POST with the same reservation.
            self.ledger.unknown(row["reference"])
            raise PaymentError("Sandbox creation uncertain; reconcile before retry") from None

    def receive(self, raw, headers):
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_EVENT:
            raise PaymentError("Invalid event size")
        sig = headers.get("Hitpay-Signature", "")
        digest = hmac.new(self.salt.encode(), raw, hashlib.sha256).hexdigest()
        if not isinstance(sig, str) or not hmac.compare_digest(digest, sig):
            raise PaymentError("Invalid signature")
        try:
            obj = json.loads(raw)
            ref = obj.get("reference_number")
            if not isinstance(ref, str) or not REF_PATTERN.fullmatch(ref):
                raise PaymentError("Not an isolated sandbox reference")
        except (ValueError, AttributeError, TypeError):
            raise PaymentError("Invalid sandbox reference") from None
        row = self.ledger.get(ref)
        if not row:
            raise PaymentError("Sandbox request not registered")
        if not row.get("provider_request_id"):
            raise RuntimeError("Sandbox reservation needs reconciliation")
        expected = SandboxPayment(row["provider_request_id"], ref, Decimal(row["amount"]), row["qr_payload"])
        pid = verify_completion(raw, headers, self.salt, expected)
        return self.ledger.complete(ref, pid, expected.request_id)


def service_from_env(base_url=None, service_key=None, tenant_id=None):
    """No connection, key access or database creation until explicit sandbox flag."""
    if os.getenv("BERRY_HITPAY_SANDBOX_ENABLED", "").lower() != "true":
        return None
    if os.getenv("BERRY_HITPAY_MODE", "") != "sandbox":
        raise PaymentError("Only sandbox mode permitted")
    key = os.getenv("BERRY_HITPAY_SANDBOX_API_KEY", "").strip()
    salt = os.getenv("BERRY_HITPAY_SANDBOX_WEBHOOK_SALT", "").strip()
    path = os.getenv("BERRY_HITPAY_SANDBOX_DB_PATH", "").strip()
    if not key or not salt:
        raise PaymentError("Sandbox credentials required")
    import httpx
    client = httpx.Client()
    backend = os.getenv("BERRY_HITPAY_SANDBOX_DB_BACKEND", "sqlite")
    if backend == "supabase":
        from hitpay_checkout_binding import SupabaseSandboxLedger
        ledger = SupabaseSandboxLedger(client, base_url, service_key, tenant_id)
    elif backend == "sqlite" and path:
        ledger = SandboxLedger(path)
    else:
        raise PaymentError("Explicit sandbox database required")
    return SandboxService(client, key, salt, ledger)


def register_webhook(flask_app, service):
    """Separate sandbox-only endpoint; no fulfillment or real order lookup."""
    from flask import request, jsonify
    @flask_app.post("/webhooks/hitpay/sandbox")
    def hitpay_sandbox_webhook():
        if service is None:
            return jsonify(ok=False), 404
        if request.content_length is not None and request.content_length > MAX_EVENT:
            return jsonify(ok=False), 413
        raw = request.stream.read(MAX_EVENT + 1)
        try:
            changed = service.receive(raw, request.headers)
        except PaymentError:
            return jsonify(ok=False), 400
        except Exception:
            # Generic response only; do not expose secrets or PII.
            return jsonify(ok=False), 503
        return jsonify(ok=True, duplicate=not changed), 200


def render_sandbox_card(row):
    """Existing Berry template with real sandbox QR, unmistakably nonpayable."""
    import qrcode
    from PIL import Image, ImageDraw
    from berry_payment_artwork import _load, _center, _png
    qr = qrcode.QRCode(box_size=1, border=4)
    qr.add_data(row["qr_payload"])
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    scale = 350 // image.width
    if scale < 2:
        raise PaymentError("Sandbox QR too dense for card")
    image = image.resize((image.width * scale, image.height * scale), Image.Resampling.NEAREST)
    canvas = _load("berry_qr_template.b64")
    canvas.paste(image, (512-image.width//2, 579-image.height//2))
    draw = ImageDraw.Draw(canvas)
    _center(draw, "RM " + row["amount"], 840, 53, "white", max_width=380)
    _center(draw, "SANDBOX • " + row["scenario"].upper(), 906, 24, "#071f40", max_width=740)
    return _png(canvas, "berry-hitpay-sandbox.png")


def register_owner(app, admin_id, service):
    """Owner-only commands for sandbox; normal shop checkout stays untouched."""
    if service is None or not admin_id:
        return
    import asyncio
    from telegram.ext import CommandHandler

    async def create(update, context):
        if not is_owner_private(update, admin_id):
            return
        if len(context.args) != 2 or context.args[0] not in KINDS:
            await update.effective_message.reply_text("Usage: /hitpay_sandbox product|wallet|turnitin 10.00")
            return
        try:
            row = await asyncio.to_thread(service.create, f"owner:{admin_id}:update:{update.update_id}",
                                           context.args[0], context.args[1])
            if row["state"] != "pending":
                await update.effective_message.reply_text("Sandbox status: " + row["state"] + "\nReference: " + row["reference"])
                return
            image = await asyncio.to_thread(render_sandbox_card, row)
            await update.effective_message.reply_photo(photo=image, caption=(
                "🧪 HITPAY SANDBOX ONLY — no real funds or fulfillment\n"
                f"Scenario: {row['scenario']}\nAmount: RM {row['amount']}\n"
                f"Reference: {row['reference']}\n"
                f"Check: /hitpay_sandbox_status {row['reference']}"))
        except Exception:
            await update.effective_message.reply_text("Sandbox unavailable. Do not retry an uncertain payment request; review provider dashboard.")

    async def status(update, context):
        if not is_owner_private(update, admin_id):
            return
        if len(context.args) != 1 or not REF_PATTERN.fullmatch(context.args[0]):
            await update.effective_message.reply_text("Usage: /hitpay_sandbox_status BERRY-SANDBOX-…")
            return
        row = await asyncio.to_thread(service.ledger.get, context.args[0])
        if not row:
            await update.effective_message.reply_text("Sandbox reference not found")
            return
        if row["state"] == "completed":
            from berry_payment_artwork import paid_png
            await update.effective_message.reply_photo(photo=paid_png(demo=True),
                caption=f"✅ SANDBOX CONFIRMED\nScenario: {row['scenario']}\nRM {row['amount']}\nNo real order, wallet credit or report fulfillment.")
        else:
            await update.effective_message.reply_text("Sandbox status: " + row["state"])

    app.add_handler(CommandHandler("hitpay_sandbox", create))
    app.add_handler(CommandHandler("hitpay_sandbox_status", status))
