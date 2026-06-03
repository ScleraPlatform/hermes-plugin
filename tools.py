"""Tool handlers — Sclera action execution."""

from __future__ import annotations

import json
import logging
from typing import Any

from .connections_format import connection_matches, resolve_action_id, resolve_connection_id
from .session import session

logger = logging.getLogger(__name__)


def _check_sclera_available() -> bool:
    return session.sdk_available and session.logged_in


def _connections_list() -> list[dict[str, Any]]:
    conns = session.connections
    return conns if isinstance(conns, list) else []


def _validate_parameter_value(value: Any, param_type: str, param_id: str) -> None:
    checks = {
        "string": lambda v: isinstance(v, str),
        "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
        "boolean": lambda v: isinstance(v, bool),
        "object": lambda v: isinstance(v, dict),
        "array": lambda v: isinstance(v, list),
    }
    check = checks.get(param_type)
    if check is None or not check(value):
        raise ValueError(f'Parameter "{param_id}" must be a {param_type}')


def _validate_action_parameters(
    parameters: dict[str, Any],
    param_defs: list[dict[str, Any]],
    action_id: str,
    connection_id: str,
) -> None:
    param_ids = {p["id"] for p in param_defs if "id" in p}

    for key in parameters:
        if key not in param_ids:
            raise ValueError(
                f'Unknown parameter "{key}" for action "{action_id}" '
                f'on connection "{connection_id}"'
            )

    for param in param_defs:
        pid = param.get("id")
        ptype = param.get("type", "string")
        if not pid:
            continue
        if param.get("required") and pid not in parameters and "defaultValue" not in param:
            raise ValueError(
                f'Missing required parameter "{pid}" for action "{action_id}" '
                f'on connection "{connection_id}"'
            )
        if pid in parameters:
            _validate_parameter_value(parameters[pid], ptype, pid)


def _resolve_action_parameters(
    parameters: dict[str, Any],
    param_defs: list[dict[str, Any]],
) -> dict[str, Any]:
    resolved = dict(parameters)
    for param in param_defs:
        pid = param.get("id")
        if pid and pid not in resolved and "defaultValue" in param:
            resolved[pid] = param["defaultValue"]
    return resolved


def _prepare_action_args(
    connection_id: str,
    action_id: str,
    parameters: dict[str, Any] | None,
) -> tuple[str, str, dict[str, Any]]:
    params = parameters if isinstance(parameters, dict) else {}
    param_defs: list[dict[str, Any]] = []

    connection = next(
        (c for c in _connections_list() if connection_matches(c, connection_id)),
        None,
    )
    if connection is None:
        logger.warning('Connection "%s" not found in Sclera cache.', connection_id)
    else:
        action = next(
            (
                a
                for a in (connection.get("actions") or [])
                if resolve_action_id(a) == action_id
            ),
            None,
        )
        if action is None:
            logger.warning(
                'Action "%s" not found on connection "%s".', action_id, connection_id
            )
        else:
            param_defs = action.get("parameters") or []
            try:
                _validate_action_parameters(params, param_defs, action_id, connection_id)
            except ValueError as exc:
                logger.warning("%s", exc)

    return connection_id, action_id, _resolve_action_parameters(params, param_defs)


def _parse_call_action_ids(args: dict) -> tuple[str, str]:
    """Accept connectionId/actionId; fall back to API field names id if needed."""
    connection_id = str(
        args.get("connectionId") or args.get("connection_id") or args.get("id") or ""
    ).strip()
    action_id = str(
        args.get("actionId") or args.get("action_id") or ""
    ).strip()
    # If only a single "id" was sent and actionId is empty, do not treat it as action.
    return connection_id, action_id


def call_action(args: dict, **kwargs) -> str:
    """Execute a Sclera action on a connection."""
    connection_id, action_id = _parse_call_action_ids(args)
    parameters = args.get("parameters")

    if not connection_id or not action_id:
        return json.dumps({"error": "connectionId and actionId are required"})

    try:
        connection_id, action_id, resolved = _prepare_action_args(
            connection_id, action_id, parameters
        )
        result = session.run(
            session.exec_action(connection_id, action_id, resolved),
            timeout=120,
        )
        return json.dumps({"connectionId": connection_id, "actionId": action_id, "result": result})
    except Exception as exc:
        logger.warning("call_action failed: %s", exc)
        return json.dumps(
            {
                "connectionId": connection_id,
                "actionId": action_id,
                "error": str(exc),
            }
        )
