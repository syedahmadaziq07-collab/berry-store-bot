"""Berry Store payment artwork. The QR template is explicitly non-payable."""
from base64 import b64decode
from datetime import datetime
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont, ImageOps

MY_TZ = ZoneInfo("Asia/Kuala_Lumpur")
ASSETS = Path(__file__).resolve().parent


def _load(name):
    return Image.open(BytesIO(b64decode((ASSETS / name).read_bytes(), validate=True))).convert("RGB")


def _font(size, bold=True):
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default(size=size)


def _center(draw, text, y, size, color, *, max_width=850, bold=True):
    while size > 12:
        font = _font(size, bold)
        if draw.textlength(text, font=font) <= max_width:
            break
        size -= 1
    draw.text((512, y), text, font=font, fill=color, anchor="mm")


def _png(image, name):
    out = BytesIO()
    image.save(out, "PNG")
    out.seek(0)
    out.name = name
    return out


def render_preview_qr(amount, reference, expires):
    import qrcode
    canvas = _load("berry_qr_template.b64")
    qr = qrcode.QRCode(box_size=1, border=4)
    qr.add_data("BERRY TEST ONLY - NOT PAYABLE - " + reference)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    scale = max(1, 350 // img.width)
    img = img.resize((img.width * scale, img.height * scale), Image.Resampling.NEAREST)
    canvas.paste(img, (512 - img.width // 2, 579 - img.height // 2))
    draw = ImageDraw.Draw(canvas)
    _center(draw, f"RM {amount}", 840, 53, "white", max_width=380)
    expiry = expires.astimezone(MY_TZ).strftime("%I:%M %p").lstrip("0")
    _center(draw, f"Valid until {expiry}  •  Order DEMO-{reference[-12:].upper()}",
            906, 22, "#071f40", max_width=740, bold=False)
    return _png(canvas, "berry-payment-demo.png")


def paid_png(*, demo=False):
    canvas = _load("berry_paid_template.b64")
    if demo:
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((210, 935, 814, 982), radius=10, fill="#092144")
        _center(draw, "DEMO — NO REAL PAYMENT", 958, 25, "white", max_width=570)
    return _png(canvas, "berry-paid-demo.png" if demo else "berry-paid.png")


def paid_caption(order, order_id, *, demo=False, now=None):
    product, separator, plan = str(order.get("product_name") or "Berry Store product").partition(" — ")
    now = now or datetime.now(MY_TZ)
    stamp = now.astimezone(MY_TZ).strftime("%d/%m/%Y %I:%M %p")
    return (
        ("🧪 DEMO — simulated approval only" if demo else "✅ Payment received!")
        + f"\n\nOrder: {order_id}\nTime: {stamp}\nProduct: {product}"
        + (f"\nPlan: {plan}" if separator and plan else "")
        + (f"\nQuantity: {order['quantity']}" if order.get("quantity") is not None else "")
        + (f"\nTotal: RM {order['amount']}" if order.get("amount") is not None else "")
        + ("\n\nNo real payment, order or wallet credit." if demo else "\n\nPayment verified by Berry Store.")
    )[:1024]


def _single_qr_payload(image):
    """Decode exactly one distinct QR payload; never log or return it to users."""
    import zxingcpp
    hits = zxingcpp.read_barcodes(image, formats=zxingcpp.BarcodeFormat.QRCode)
    payloads = {bytes(hit.bytes) for hit in hits if hit.valid and hit.bytes}
    if len(payloads) != 1:
        raise ValueError("QR source is unreadable or ambiguous")
    return payloads.pop()


def _manual_card_matches(canvas, payload):
    """Check both full-resolution artwork and approximate Telegram compression."""
    if _single_qr_payload(canvas) != payload:
        raise ValueError("Manual QR payload mismatch")
    for side, quality in ((1024, 75), (800, 70)):
        compact = canvas.resize((side, side), Image.Resampling.LANCZOS)
        jpg = BytesIO()
        compact.save(jpg, "JPEG", quality=quality)
        jpg.seek(0)
        with Image.open(jpg) as encoded:
            if _single_qr_payload(encoded) != payload:
                raise ValueError("Compressed QR payload mismatch")


def manual_qr_png(source: bytes):
    """Only return artwork when its QR decodes exactly like the owner source."""
    if not source or len(source) > 5_000_000:
        raise ValueError("Invalid QR image size")
    with Image.open(BytesIO(source)) as original:
        if original.width * original.height > 16_000_000:
            raise ValueError("QR image too large")
        qr = ImageOps.exif_transpose(original).convert("RGB")
    if min(qr.size) < 100:
        raise ValueError("QR source too small")
    payload = _single_qr_payload(qr)
    canvas = _load("berry_manual_template.b64")
    # Preserve the original photo where it still scans reliably.
    fitted = ImageOps.contain(qr, (438, 418), Image.Resampling.NEAREST)
    canvas.paste(fitted, (627 - fitted.width // 2, 709 - fitted.height // 2))
    try:
        _manual_card_matches(canvas, payload)
    except ValueError:
        # If the old picture has too much decoration, re-encode its exact bytes.
        # Never generate or modify a payment address, merchant or amount.
        import qrcode
        qr_code = qrcode.QRCode(box_size=1, border=4,
                                 error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr_code.add_data(payload, optimize=0)
        qr_code.make(fit=True)
        fitted = qr_code.make_image(fill_color="black", back_color="white").convert("RGB")
        scale = 418 // fitted.width
        if scale < 2:
            raise ValueError("QR too dense for template")
        fitted = fitted.resize((fitted.width * scale, fitted.height * scale),
                               Image.Resampling.NEAREST)
        canvas = _load("berry_manual_template.b64")
        canvas.paste(fitted, (627 - fitted.width // 2, 709 - fitted.height // 2))
        _manual_card_matches(canvas, payload)
    return _png(canvas, "berry-manual-payment.png")
