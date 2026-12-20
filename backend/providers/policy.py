from __future__ import annotations

from typing import Any, Iterable

POLICIES_SETTING = "provider_policies"
ORDER_SETTING = "provider_route_order"
ROUTING_SETTINGS = {POLICIES_SETTING, ORDER_SETTING, "provider_failover"}


def local_only(settings: dict[str, Any], provider_id: str) -> bool:
    """Absent policy preserves legacy behavior; malformed present policy fails closed."""
    policies = settings.get(POLICIES_SETTING)
    if policies is None:
        return False
    if not isinstance(policies, dict):
        return True
    if provider_id not in policies:
        return False
    policy = policies[provider_id]
    if not isinstance(policy, dict):
        return True
    value = policy.get("local_only")
    if value is True:
        return True
    if value is False:
        return False
    return True


def with_local_only(settings: dict[str, Any], provider_id: str, enabled: bool) -> dict[str, Any]:
    raw = settings.get(POLICIES_SETTING)
    if raw is not None and not isinstance(raw, dict):
        raise ValueError("Stored provider policy is invalid; reset provider routing before editing it.")
    policies = dict(raw) if isinstance(raw, dict) else {}
    policies[provider_id] = {"local_only": bool(enabled)}
    return policies


def without_provider(settings: dict[str, Any], provider_id: str) -> dict[str, Any]:
    raw_policies = settings.get(POLICIES_SETTING)
    if raw_policies is not None and not isinstance(raw_policies, dict):
        raise ValueError("Stored provider policy is invalid; reset provider routing before editing it.")
    policies = dict(raw_policies) if isinstance(raw_policies, dict) else {}
    policies.pop(provider_id, None)
    raw_order = settings.get(ORDER_SETTING)
    if raw_order is not None and (
        not isinstance(raw_order, list)
        or any(not isinstance(item, str) for item in raw_order)
        or len(set(raw_order)) != len(raw_order)
    ):
        raise ValueError("Stored provider route order is invalid; reset provider routing before editing it.")
    order = [item for item in raw_order or [] if item != provider_id]
    return {POLICIES_SETTING: policies, ORDER_SETTING: order}


def ordered_rows(rows: Iterable[Any], settings: dict[str, Any], *, exclude_id: str | None = None) -> list[Any]:
    """Apply explicit priority, then creation order for unspecified providers."""
    raw_order = settings.get(ORDER_SETTING)
    if raw_order is not None and (
        not isinstance(raw_order, list)
        or any(not isinstance(item, str) for item in raw_order)
        or len(set(raw_order)) != len(raw_order)
    ):
        raise ValueError("Stored provider route order is invalid; reset provider routing before editing it.")
    order = raw_order or []
    rank = {provider_id: index for index, provider_id in enumerate(order)}
    items = [row for row in rows if row["id"] != exclude_id]
    return sorted(items, key=lambda row: (rank.get(row["id"], len(rank)), row["created_at"], row["id"]))
