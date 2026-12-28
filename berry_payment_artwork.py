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


def manual_qr_png(source: bytes):
    """Frame the currently configured QR image without changing its contents."""
    if not source or len(source) > 5_000_000:
        raise ValueError("Invalid QR image size")
    with Image.open(BytesIO(source)) as original:
        if original.width * original.height > 16_000_000:
            raise ValueError("QR image too large")
        qr = ImageOps.exif_transpose(original).convert("RGB")
    if min(qr.size) < 100:
        raise ValueError("QR source too small")
    canvas = _load("berry_manual_template.b64")
    # Full source image, no crop/stretch, using a crisp nearest-neighbour fit.
    # Keep the white margin clear around its edges.
    qr = ImageOps.contain(qr, (438, 418), Image.Resampling.NEAREST)
    if min(qr.size) < 100:
        raise ValueError("QR source aspect ratio unsuitable for template")
    canvas.paste(qr, (627 - qr.width // 2, 709 - qr.height // 2))
    return _png(canvas, "berry-manual-payment.png")
