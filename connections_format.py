"""Map Sclera API connection payloads to call_action-friendly field names."""

from __future__ import annotations

from typing import Any

# Fields copied from the API connection object (excluding raw id / actions).
_CONNECTION_META_KEYS = (
    "name",
    "displayName",
    "type",
    "description",
    "events",
    "icon",
    "status",
)

# Fields copied from each action (excluding raw id).
_ACTION_META_KEYS = (
    "name",
    "displayName",
    "description",
    "parameters",
    "type",
)


def resolve_connection_id(connection: dict[str, Any]) -> str:
    """API uses ``id``; call_action expects ``connectionId`` (same value)."""
    return str(connection.get("connectionId") or connection.get("id") or "").strip()


def resolve_action_id(action: dict[str, Any]) -> str:
    """API uses ``id``; call_action expects ``actionId`` (same value)."""
    return str(action.get("actionId") or action.get("id") or "").strip()


def connection_matches(connection: dict[str, Any], connection_id: str) -> bool:
    needle = (connection_id or "").strip()
    if not needle:
        return False
    return resolve_connection_id(connection) == needle


def format_connections_for_llm(raw_connections: list[Any]) -> list[dict[str, Any]]:
    """Expose ``connectionId`` / ``actionId`` so the model matches call_action parameters.

    Raw API shape (simplified)::

        [{"id": "conn-abc", "name": "…", "actions": [{"id": "turn_on", "parameters": [...]}]}]

    Injected shape::

        [{"connectionId": "conn-abc", "name": "…",
          "actions": [{"actionId": "turn_on", "parameters": [...]}]}]
    """
    formatted: list[dict[str, Any]] = []
    if not isinstance(raw_connections, list):
        return formatted

    for raw in raw_connections:
        if not isinstance(raw, dict):
            continue
        connection_id = resolve_connection_id(raw)
        if not connection_id:
            continue

        entry: dict[str, Any] = {"connectionId": connection_id}
        for key in _CONNECTION_META_KEYS:
            if key in raw:
                entry[key] = raw[key]

        actions_out: list[dict[str, Any]] = []
        for raw_action in raw.get("actions") or []:
            if not isinstance(raw_action, dict):
                continue
            action_id = resolve_action_id(raw_action)
            if not action_id:
                continue
            action_entry: dict[str, Any] = {"actionId": action_id}
            for key in _ACTION_META_KEYS:
                if key in raw_action:
                    action_entry[key] = raw_action[key]
            actions_out.append(action_entry)

        entry["actions"] = actions_out
        formatted.append(entry)

    return formatted
