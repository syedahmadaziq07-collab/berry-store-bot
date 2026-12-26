"""STEP 3 — Dynamic pricing engine with verified FX + operational costs.

Formula (all Decimal; no floats in money paths):
  provider_cost_myr = max(verified_live_rate, conservative_floor_rate)
                      * planning_billed_seconds * (fx + fx_buffer)
  total_cost_myr    = provider_cost_myr + operational_costs_myr
  selling_myr_cents = ceil_to_RM0.02(
      (total_cost_myr + MIN_PROFIT_MYR) / (1 - fee_fraction))
  credits           = ceil(selling_myr * 1250) aligned to 25-credit units

Fail-closed inputs: FX rate must be present, positive, non-expired and carry
a source + timestamp; operational costs must come from approved config.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
from typing import Optional

from fal_pricing import PricingUnavailable, VerifiedFalPricing

CREDITS_PER_MYR = 1250
MIN_PROFIT_MYR = Decimal("1.00")
FEE_FRACTION_MAX = Decimal("0.9")
DEFAULT_PLANNING_SECONDS = 11  # 10s requested + whole-second allowance
# FX freshness for a DAILY reference rate (frankfurter/central-bank): a
# published rate stays usable for up to 4 calendar days (weekends + one
# market holiday). The 6h intraday TTL was wrong for this rate type.
MAX_FX_AGE_SECONDS = 4 * 86400


@dataclass(frozen=True)
class FXRate:
    myr_per_usd: Decimal
    source: str
    timestamp: int          # unix seconds
    buffer_fraction: Decimal  # e.g. 0.02 => +2% safety margin


def effective_fx(rate: FXRate, now: int) -> Decimal:
    if not isinstance(rate, FXRate):
        raise PricingUnavailable("FX rate object required")
    if not isinstance(rate.myr_per_usd, Decimal) or not rate.myr_per_usd.is_finite() or rate.myr_per_usd <= 0:
        raise PricingUnavailable("Invalid FX rate")
    if rate.timestamp > now:
        raise PricingUnavailable("FX timestamp in the future")
    if now - rate.timestamp > MAX_FX_AGE_SECONDS:
        raise PricingUnavailable("FX rate expired")
    if (not isinstance(rate.buffer_fraction, Decimal) or not rate.buffer_fraction.is_finite()
            or not (Decimal("0") <= rate.buffer_fraction < FEE_FRACTION_MAX)):
        raise PricingUnavailable("Invalid FX buffer")
    if not rate.source or len(rate.source) > 128:
        raise PricingUnavailable("FX source required for audit")
    return rate.myr_per_usd * (Decimal("1") + rate.buffer_fraction)


@dataclass(frozen=True)
class OperationalCosts:
    payment_gateway_fee_fraction: Decimal   # e.g. 0.029
    fixed_operational_myr: Decimal          # hosting/storage/delivery share


def validate_operational_costs(costs: OperationalCosts) -> Decimal:
    if not isinstance(costs, OperationalCosts):
        raise PricingUnavailable("Operational costs required")
    fee = costs.payment_gateway_fee_fraction
    if not isinstance(fee, Decimal) or not fee.is_finite() or not (Decimal("0") <= fee <= FEE_FRACTION_MAX):
        raise PricingUnavailable("Invalid payment gateway fee fraction")
    fixed = costs.fixed_operational_myr
    if not isinstance(fixed, Decimal) or not fixed.is_finite() or fixed < 0:
        raise PricingUnavailable("Invalid fixed operational cost")
    return fee


def price_product(product, pricing: VerifiedFalPricing, *, fx_rate: FXRate,
                  operational: OperationalCosts, now: int,
                  planning_seconds: Optional[int] = None) -> dict:
    """Compute the fail-closed selling price for a catalog product.

    Returns integer-cent breakdown with the conservative provider floor.
    """
    fee_fraction = validate_operational_costs(operational)
    fx = effective_fx(fx_rate, now)
    price, unit = pricing.exact_price(product.model_id)
    if unit not in {"seconds", "second", "video_second"}:
        raise PricingUnavailable("Unexpected provider billing unit for product")
    live = Decimal_price(price)
    # Conservative floor: never price below the documented standard rate.
    from minimax_retail_guard import STANDARD_480P_USD_PER_SECOND as FLOOR_USD
    rate = live if live > FLOOR_USD else FLOOR_USD
    seconds = planning_seconds if planning_seconds is not None \
        else DEFAULT_PLANNING_SECONDS
    if type(seconds) is not int or seconds < product.duration_seconds:
        raise PricingUnavailable("Planning seconds below product duration")
    provider_cost = rate * Decimal(seconds) * fx
    total_cost = provider_cost + operational.fixed_operational_myr
    # Round provider/operational cost and estimated gateway fee UP independently.
    # Ensure the recorded *estimated net* margin, not just the pre-fee margin,
    # remains at least RM1 (actual settlement still requires reconciliation).
    cost_cents = int((total_cost * 100).to_integral_value(rounding=ROUND_CEILING))
    target_cents = cost_cents + int(MIN_PROFIT_MYR * 100)
    selling_cents = int(((Decimal(target_cents) / (1 - fee_fraction)) / 2)
                        .to_integral_value(rounding=ROUND_CEILING) * 2)
    fee_cents = int((Decimal(selling_cents) * fee_fraction)
                    .to_integral_value(rounding=ROUND_CEILING))
    margin_cents = selling_cents - cost_cents - fee_cents
    if margin_cents < int(MIN_PROFIT_MYR * 100):
        raise PricingUnavailable("Estimated net margin below RM1 minimum")
    if selling_cents > 999999999999:
        raise PricingUnavailable("Selling price exceeds wallet limit")
    debit_cents = selling_cents
    credits = selling_cents * 25 // 2
    return {
        "product_id": product.product_id,
        "product_key": product.product_key,
        "model_id": product.model_id,
        "mapping_revision": product.mapping_revision,
        "provider_rate_usd": str(rate),
        "live_rate_usd": str(live),
        "planning_seconds": seconds,
        "fx_effective": str(fx),
        "fx_source": fx_rate.source,
        "fx_timestamp": fx_rate.timestamp,
        "total_cost_cents": cost_cents,
        "estimated_payment_fee_cents": fee_cents,
        "selling_cents": selling_cents,
        "credits": credits,
        "debit_cents": debit_cents,
        "estimated_margin_cents": margin_cents,
        "catalog_revision": 1,
    }


def Decimal_price(value):
    from fal_pricing import Decimal_price as _dp
    return _dp(value)
