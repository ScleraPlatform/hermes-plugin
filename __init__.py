"""Sclera plugin — Hermes integration for devices and apps."""

import logging

from . import schemas, tools
from .session import session

logger = logging.getLogger(__name__)


def _on_session_start(session_id, model, platform, **kwargs) -> None:
    """Start Sclera when a new Hermes session begins."""
    logger.debug(
        "on_session_start: auto-starting Sclera (session=%s model=%s platform=%s)",
        session_id,
        model,
        platform,
    )
    session.start_if_needed()


def _on_pre_llm_call(**kwargs) -> dict[str, str]:
    """Inject Sclera context every turn (connections when logged in, else status)."""
    session.refresh_sdk_status()
    context = session.build_llm_context()
    logger.debug(
        "pre_llm_call: injecting Sclera context (started=%s logged_in=%s)",
        session.started,
        session.logged_in,
    )
    return {"context": context}


def _on_session_finalize(session_id, platform, **kwargs) -> None:
    """Close Sclera when the Hermes session is torn down (/new, quit, gateway GC)."""
    if session.started:
        logger.debug(
            "on_session_finalize: stopping Sclera (hermes_session=%s platform=%s)",
            session_id,
            platform,
        )
        try:
            session.stop()
        except Exception as exc:
            logger.warning("Sclera cleanup on finalize failed: %s", exc)


def _cmd_sclerastop(_raw_args: str) -> str:
    return session.stop()


def _cmd_sclerapair(_raw_args: str) -> str:
    return session.pair()


def _cmd_sclerastatus(_raw_args: str) -> str:
    lines = [session.status_message()]
    if session.logged_in:
        try:
            conns = session.refresh_connections()
            lines.append(f"Connections: {len(conns)}")
        except Exception as exc:
            lines.append(f"(could not refresh connections: {exc})")
    if session.pairing_user_code:
        lines.append(f"Pairing code: {session.pairing_user_code}")
    return "\n".join(lines)


def register(ctx) -> None:
    """Wire tools, hooks, and slash commands."""
    ctx.register_tool(
        name="call_action",
        toolset="sclera",
        schema=schemas.CALL_ACTION,
        handler=tools.call_action,
        # check_fn=tools._check_sclera_available,
    )

    ctx.register_hook("on_session_start", _on_session_start)
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    ctx.register_hook("on_session_finalize", _on_session_finalize)

    ctx.register_command(
        "sclerastop",
        handler=_cmd_sclerastop,
        description="Stop the Sclera session and close the connection",
    )
    ctx.register_command(
        "sclerapair",
        handler=_cmd_sclerapair,
        description="Pair this Hermes agent with Sclera (device linking flow)",
    )
    ctx.register_command(
        "sclerastatus",
        handler=_cmd_sclerastatus,
        description="Show Sclera connection and login status",
    )
