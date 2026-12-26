"""Read-only release inventory for the four Berry modules.

OpenAPI visibility is only a schema hint, not proof of grants, a working
transaction, provider entitlement, financial reconciliation or production
activation. This module never executes a database RPC, writes a row, or calls
a billable provider. It does not return URLs, tokens or customer records.
"""
from urllib.parse import urlparse
from uuid import UUID

import httpx

MODULE_CONTRACTS = {
    "wallet_topup": ("ai_wallets", "ai_wallet_transactions", "rpc/ai_wallet_apply_transaction",
                      "rpc/berry_create_topup_order", "rpc/berry_approve_topup_order"),
    "video": ("rpc/berry_ai_quote_create", "rpc/berry_ai_quote_get", "rpc/berry_ai_quote_rate",
              "rpc/berry_video_checkout", "rpc/berry_video_job",
              "rpc/berry_video_recoverable_jobs", "rpc/berry_video_reconcile"),
    "image": ("rpc/berry_image_checkout",),
    "admin": ("rpc/berry_admin_catalog_mutation", "rpc/berry_admin_variant_mutation"),
}


def audit_schema(url, key, tenant_id, client=None):
    """GET PostgREST schema metadata; does not read table rows or invoke RPCs."""
    try:
        target = urlparse(url)
        UUID(str(tenant_id))
        if not (key and target.scheme == "https" and target.hostname
                and target.hostname.endswith(".supabase.co") and target.port is None
                and not target.username and not target.password and target.path in ("", "/")
                and not target.query and not target.fragment):
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        return _report("not_configured", None)
    try:
        headers = {"apikey": key, "Authorization": "Bearer " + key,
                   "Accept": "application/openapi+json"}
        if client is None:
            with httpx.Client(timeout=8, follow_redirects=False) as active:
                response = active.get(url.rstrip("/") + "/rest/v1/", headers=headers)
        else:
            response = client.get(url.rstrip("/") + "/rest/v1/", headers=headers)
        response.raise_for_status()
        document = response.json()
        paths = document.get("paths") if isinstance(document, dict) else None
        if not isinstance(paths, dict):
            raise ValueError()
        return _report("metadata_available", paths)
    except (httpx.HTTPError, ValueError, TypeError):
        return _report("metadata_unavailable", None)


def _report(schema_status, paths):
    modules = {}
    for module, contracts in MODULE_CONTRACTS.items():
        visible = [] if paths is None else [c for c in contracts if "/" + c in paths]
        unknown = list(contracts) if paths is None else [c for c in contracts if c not in visible]
        modules[module] = {"visible": visible, "unverified": unknown,
                           "status": "schema_visible" if not unknown else "unverified",
                           "productionVerified": False}
    return {"schemaStatus": schema_status, "modules": modules,
            "productionVerified": False,
            "note": "Metadata sahaja. Kelulusan, hak akses, transaksi, provider dan E2E belum disahkan."}


def bot_flags(environ):
    """Literal runtime flag snapshot, never inferred from the admin host."""
    flags = ("BERRY_TOPUP_CHECKOUT_ENABLED", "BERRY_IMAGE_STUDIO_ENABLED",
             "BERRY_VIDEO_STUDIO_ENABLED", "BERRY_QUOTE_FLOW_ENABLED")
    return {name: "enabled" if (environ.get(name) or "").strip() == "true"
            else "disabled" for name in flags}


def format_bot_report(report, flags):
    labels = {"wallet_topup": "Berry Credits & Top Up", "video": "AI Video",
              "image": "AI Image", "admin": "Gemini Admin"}
    lines = ["BERRY STORE — RELEASE CHECK", f"Supabase: {report['schemaStatus']}"]
    for module, checks in report["modules"].items():
        total = len(checks["visible"]) + len(checks["unverified"])
        lines.append(f"{labels[module]}: {len(checks['visible'])}/{total} schema kelihatan")
        for contract in checks["unverified"]:
            lines.append(f"  Belum disahkan: {contract}")
    lines.extend(["", "Flag pada bot ini:", *[f"{k}: {v}" for k, v in flags.items()],
                  "", report["note"], "Tiada duit, order atau provider job disentuh."])
    return "\n".join(lines)
