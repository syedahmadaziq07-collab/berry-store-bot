"""Durable, preview-only AI Image consent. No wallet or provider operations."""
from urllib.parse import urlparse
from uuid import UUID

import httpx
from video_myr_worker import JobError


class ImageConsentStore:
    """Access the service-only image ticket RPC, never a money-moving action."""
    def __init__(self, url, key, tenant_id, client=None):
        try:
            parsed = urlparse(url)
            if (parsed.scheme != "https" or not parsed.hostname
                    or not parsed.hostname.endswith(".supabase.co")
                    or parsed.username or parsed.password or parsed.port is not None
                    or parsed.path not in ("", "/") or parsed.query or parsed.fragment
                    or not key):
                raise ValueError()
            self.tenant_id = str(UUID(tenant_id))
        except (ValueError, TypeError, AttributeError):
            raise JobError("Invalid server-only image ticket configuration") from None
        self._url, self._key = url.rstrip("/"), key
        self._client = client or httpx.Client(timeout=10, follow_redirects=False)

    def checkout(self, user_id, ticket_id, action, payload=None):
        if type(user_id) is not int or user_id <= 0:
            raise JobError("Invalid ticket owner")
        if action not in ("prepare", "get", "cancel"):
            raise JobError("image job reservation not yet enabled")
        try:
            ticket_id = str(UUID(ticket_id))
            response = self._client.post(
                self._url + "/rest/v1/rpc/berry_image_checkout",
                headers={"apikey": self._key, "Authorization": "Bearer " + self._key},
                json={"p_tenant": self.tenant_id, "p_user": user_id, "p_ticket": ticket_id,
                      "p_action": action, "p_payload": payload or {}},
            )
            response.raise_for_status()
            data = response.json()
            if (not isinstance(data, dict) or data.get("ticket_id") != ticket_id
                    or type(data.get("user_id")) is not int or data["user_id"] != user_id
                    or data.get("state") not in ("pending", "cancelled")
                    or data.get("job") is not None or not isinstance(data.get("payload"), dict)):
                raise ValueError()
            if action == "prepare":
                expected = {k: v for k, v in (payload or {}).items() if k != "expires_at"}
                actual = {k: v for k, v in data["payload"].items() if k != "expires_at"}
                if data["state"] != "pending" or actual != expected:
                    raise ValueError()
            if action == "cancel" and data["state"] != "cancelled":
                raise ValueError()
            return data
        except (httpx.HTTPError, ValueError, TypeError):
            raise JobError("Image ticket result unconfirmed; no generation enabled") from None

    def close(self):
        self._client.close()
