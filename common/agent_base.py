"""Agent factory + Chat Protocol scaffolding shared by every Coverage agent.

Every agent (not only the Concierge) speaks AgentChatProtocol 0.3.0, so each specialist
has its own Agentverse profile and can be hired directly by people or other agents.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

from uagents import Agent, Context, Protocol
from uagents_core.contrib.protocols.chat import (
    ChatAcknowledgement,
    ChatMessage,
    EndSessionContent,
    StartSessionContent,
    TextContent,
    chat_protocol_spec,
)

from common.config import AGENTS, REPO_ROOT, agent_mode, seed_for

# httpx logs full request URLs (ZIP codes, etc.) at INFO. Keep user data out of logs.
logging.getLogger("httpx").setLevel(logging.WARNING)

ChatHandler = Callable[[Context, str, str], Awaitable[list[ChatMessage]]]


MAX_DESCRIPTION_CHARS = 300  # Agentverse AgentProfile limit; longer breaks mailbox connect


def make_agent(key: str, description: str, *, bureau: bool = False) -> Agent:
    spec = AGENTS[key]
    if len(description) > MAX_DESCRIPTION_CHARS:
        raise ValueError(f"{key}: description is {len(description)} chars; Agentverse allows {MAX_DESCRIPTION_CHARS}")
    readme = REPO_ROOT / "agents" / key / "README.md"
    kwargs: dict = dict(
        name=spec.name,
        seed=seed_for(key),
        description=description,
        readme_path=str(readme) if readme.exists() else None,
        publish_agent_details=True,
        handle_messages_concurrently=True,
    )
    if bureau:
        pass  # Bureau supplies the endpoint and routes messages in-process
    elif agent_mode() == "local":
        kwargs.update(port=spec.port, endpoint=[f"http://127.0.0.1:{spec.port}/submit"])
    else:
        kwargs.update(port=spec.port, mailbox=True)
    return Agent(**kwargs)


def message_text(msg: ChatMessage) -> str:
    return "\n".join(c.text for c in msg.content if isinstance(c, TextContent)).strip()


def has_end_session(msg: ChatMessage) -> bool:
    return any(isinstance(c, EndSessionContent) for c in msg.content)


def is_start_only(msg: ChatMessage) -> bool:
    return all(isinstance(c, StartSessionContent) for c in msg.content)


def build_chat_protocol(handler: ChatHandler, *, on_end: Callable[[Context, str], Awaitable[None]] | None = None) -> Protocol:
    """Chat protocol that always acks, then calls handler(ctx, sender, text) and sends its replies.

    The handler must never raise to the user: any exception becomes a friendly message.
    """
    proto = Protocol(spec=chat_protocol_spec)

    @proto.on_message(ChatMessage)
    async def _on_chat(ctx: Context, sender: str, msg: ChatMessage):
        await ctx.send(sender, ChatAcknowledgement(timestamp=datetime.now(timezone.utc), acknowledged_msg_id=msg.msg_id))
        if has_end_session(msg):
            if on_end:
                await on_end(ctx, sender)
            return
        text = message_text(msg)
        if not text:
            return
        try:
            replies = await handler(ctx, sender, text)
        except Exception as e:  # noqa: BLE001: never a stack trace to the user
            ctx.logger.error(f"chat handler error: {type(e).__name__}")
            from common.cards import text_message

            replies = [text_message("Sorry, something went wrong on my side. Please try again, or type 'start over'.")]
        for r in replies:
            await ctx.send(sender, r)

    @proto.on_message(ChatAcknowledgement)
    async def _on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement):
        pass

    return proto


def readme_path(key: str) -> Path:
    return REPO_ROOT / "agents" / key / "README.md"
