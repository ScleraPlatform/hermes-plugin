"""Tool schemas — what the LLM sees."""

CALL_ACTION = {
    "name": "call_action",
    "description": (
        "Call an action on a device or app connected through Sclera. "
        "Requires an active, logged-in Sclera session. Use the connectionId and "
        "actionId strings from the Sclera context block injected each turn "
        "(mapped from each connection's id and each action's id)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "connectionId": {
                "type": "string",
                "description": (
                    "Exact connectionId from injected Sclera context "
                    "(same value as connection.id in the API)"
                ),
            },
            "actionId": {
                "type": "string",
                "description": (
                    "Exact actionId from injected Sclera context for that connection "
                    "(same value as action.id in the API)"
                ),
            },
            "parameters": {
                "type": "object",
                "description": "Action parameters as key-value pairs",
                "additionalProperties": True,
            },
        },
        "required": ["connectionId", "actionId"],
    },
}
