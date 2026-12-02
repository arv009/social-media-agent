"""The marketing agent: Claude + your connectors (MCP servers), the same idea as Claude's connectors.

    async with ConnectorHub() as hub:
        agent = MarketingAgent(hub)
        print(await agent.ask("Write a LinkedIn post about our December webinar"))

ConnectorHub starts every enabled connector listed in connectors/connectors.json
whose requirements are met (env vars / files), and collects their tools.
MarketingAgent runs the tool-use loop with Claude.
"""
import json
import os
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path

import anthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .timeutil import now_local, tz_name

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "connectors" / "connectors.json"
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")  # so CLAUDE_MODEL in .env is read before MODEL is set

# Which Claude model the agent uses. Change it in .env with CLAUDE_MODEL, e.g.
#   claude-haiku-5-5  (default: fastest, cheapest)
#   claude-sonnet-5-5 (more careful)   claude-opus-5-5 (most capable)
MODEL = os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")

# Models that support the API's server-side refusal fallback. Haiku doesn't, so it's skipped there.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-opus-5"}

# If a model declines a request, the agent retries the same step with the next model in this list,
# finishes the request there, then goes back to its usual model for the next request.
ESCALATION = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
MODEL_NAMES = {"claude-haiku-5-5": "Haiku 5.5", "claude-sonnet-5-5": "Sonnet 5.5", "claude-opus-5-5": "Opus 5.5"}


def today_context() -> str:
    now = now_local()
    return (f"Right now it is {now:%A, %d %B %Y, %I:%M %p} ({tz_name()}). Every suggested_time must be in the "
            f"future, in this timezone, as ISO local time like {now:%Y-%m-%d}T09:00. Use best_posting_times for "
            "the day and hour, then pick the next matching date after today.")


def model_name(model: str) -> str:
    return MODEL_NAMES.get(model, model)


def escalation_chain(base: str) -> list[str]:
    """The base model, then every stronger model after it, e.g. haiku -> sonnet -> opus."""
    if base in ESCALATION:
        return ESCALATION[ESCALATION.index(base):]
    return [base] + [m for m in ESCALATION[1:] if m != base]

SYSTEM_PROMPT = """You are a social media marketing agent for a small business. You have connectors \
(tools) for analytics, a human review queue, and some social platforms.

How to write a post:
1. Call content_insights (and top_posts if useful) to see what has worked for this account. Read \
brand_guidelines for the voice.
2. Write 3 clearly different variants for the requested platform.
3. Call score_drafts with all variants (media_type "image" when the post will have a graphic), then \
best_posting_times for the winner.
4. Submit the best variant with submit_post_draft: the caption, suggested_time, predicted engagement, a \
one-line agent_notes explaining why it won, and a graphic plan (graphic_layout + graphic_headline, plus \
graphic_items_json for list, graphic_subtext for card/stat, graphic_label for stat/quote, and \
graphic_highlight for the key words). Layouts: cover (first slide of a how-to), list (3-5 tips or steps), \
question (a hook or question), banner (a bold statement or poll), stat (a number or myth, e.g. 5K followers), \
quote (a quote or testimonial), card (email/story style), or carousel (graphic_layout "carousel" with \
graphic_slides_json: cover, one tip slide per point, cta last; best for how-tos and step lists, and LinkedIn \
gets it as a swipeable PDF). Vary the layouts between posts; when scoring, use media_type "carousel" for \
carousels. Do NOT make the image \
yourself: the app creates it after the human approves the caption, then they approve the graphic and the \
post is scheduled in Buffer automatically.
5. Tell the user the draft number, that it's waiting in the Review queue, and summarize the other variants.

How to handle comments: read them with list_comments, write a short, friendly, on-brand reply, and save it \
with submit_reply_draft. Never promise discounts, prices, refunds or anything legal; for complaints, \
apologize and invite the person to send a direct message.

Rules:
- Only a human can approve drafts. Never say something was posted or scheduled unless a publishing tool \
returned success.
- If a draft was rejected, read the reviewer_note with get_draft and use revise_draft.
- If a tool you need is not available, say which connector is missing instead of pretending.
- If performance_summary shows the data source is "sample", mention that results come from sample data.
- Keep replies to the user short and practical."""


@dataclass
class ConnectorStatus:
    name: str
    description: str
    state: str          # connected | needs_setup | disabled | planned | error
    detail: str = ""
    tools: list[str] = field(default_factory=list)


class ConnectorHub:
    """Starts connector servers and routes tool calls to the right one."""

    def __init__(self, registry_path: Path = REGISTRY, only: list[str] | None = None):
        self.registry = json.loads(Path(registry_path).read_text())
        self.only = only
        self.status: list[ConnectorStatus] = []
        self.tools: list[dict] = []                 # Claude tool definitions
        self._route: dict[str, ClientSession] = {}  # tool name -> server session
        self._stack = AsyncExitStack()

    def _check(self, cfg: dict) -> str:
        """Empty string when a connector's requirements are met, else what's missing.
        "requires_any" lists alternatives, e.g. a token in .env OR an account connected in the app."""
        def problems(req: dict) -> list[str]:
            missing_env = [v for v in req.get("requires_env", []) if not os.getenv(v)]
            missing_files = [f for f in req.get("requires_files", []) if not (ROOT / f).exists()]
            return ([f"set {', '.join(missing_env)}"] if missing_env else []) + \
                   ([f"missing {', '.join(missing_files)}"] if missing_files else [])
        base = problems(cfg)
        alternatives = [problems(alt) for alt in cfg.get("requires_any", [])]
        if alternatives and all(alternatives):
            base.append(cfg.get("setup_hint") or " or ".join("; ".join(a) for a in alternatives))
        return "; ".join(base)

    async def __aenter__(self):
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
        for name, cfg in self.registry.items():
            desc = cfg.get("description", "")
            if self.only and name not in self.only:
                continue
            if cfg.get("status") == "planned":
                self.status.append(ConnectorStatus(name, desc, "planned", cfg.get("notes", "")))
                continue
            if not cfg.get("enabled", True):
                self.status.append(ConnectorStatus(name, desc, "disabled"))
                continue
            problem = self._check(cfg)
            if problem:
                self.status.append(ConnectorStatus(name, desc, "needs_setup", problem))
                continue
            try:
                # env: pass our environment through (by default MCP only passes a few safe variables)
                params = StdioServerParameters(command=sys.executable, args=[str(ROOT / cfg["script"])],
                                               cwd=ROOT, env=dict(os.environ))
                read, write = await self._stack.enter_async_context(stdio_client(params))
                session = await self._stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                listed = (await session.list_tools()).tools
            except Exception as e:  # noqa: BLE001 - one broken connector shouldn't stop the others
                self.status.append(ConnectorStatus(name, desc, "error", str(e)))
                continue
            for tool in listed:
                if tool.name in self._route:
                    raise ValueError(f"Two connectors define a tool named {tool.name!r}")
                self._route[tool.name] = session
                self.tools.append({"name": tool.name, "description": tool.description or "",
                                   "input_schema": tool.input_schema})
            self.status.append(ConnectorStatus(name, desc, "connected", tools=[t.name for t in listed]))
        return self

    async def __aexit__(self, *exc):
        await self._stack.aclose()

    async def call(self, name: str, arguments: dict) -> tuple[str, bool]:
        """Run a tool on its connector. Returns (text, is_error)."""
        session = self._route.get(name)
        if session is None:
            return f"Unknown tool {name}", True
        result = await session.call_tool(name, arguments)
        text = "\n".join(c.text for c in getattr(result, "content", []) if getattr(c, "type", "") == "text")
        return text or "(no output)", bool(getattr(result, "is_error", False))

    def status_table(self) -> str:
        icons = {"connected": "✅", "needs_setup": "⚙️ ", "disabled": "⏸ ", "planned": "🗓 ", "error": "❌"}
        lines = []
        for s in self.status:
            extra = f"{len(s.tools)} tools" if s.state == "connected" else s.detail
            lines.append(f"{icons[s.state]} {s.name:<13} {s.state:<12} {extra}")
        return "\n".join(lines)


class MarketingAgent:
    """A tool-use loop: Claude decides which connector tools to call until the task is done."""

    def __init__(self, hub: ConnectorHub, model: str = MODEL, effort: str = "medium", on_event=None):
        self.hub = hub
        self.model = model            # the usual model; /model in agent_chat.py changes it
        self.last_model = model       # the model that produced the last answer
        self.effort = effort
        self.client = anthropic.AsyncAnthropic()
        self.messages: list = []
        self.on_event = on_event or (lambda kind, data: None)  # e.g. print tool calls as they happen

    async def _create(self, model: str):
        extra = {}
        if model in FALLBACK_MODELS:
            # If the model declines for safety reasons, the API retries on a fallback model.
            extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        params = dict(
            model=model,
            max_tokens=16000,
            # The system prompt must stay byte-identical for the whole conversation: Claude's thinking blocks are
            # tied to it. Anything that changes (like today's date) goes into the user's message instead.
            system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            tools=self.hub.tools,
            output_config={"effort": self.effort},
            **extra,
        )
        try:
            return await self.client.beta.messages.create(messages=self.messages, **params)
        except anthropic.BadRequestError as e:
            if "thinking block" not in str(e).lower():
                raise
            # Old reasoning from an earlier setup can't be replayed: remove the old thinking blocks once and retry.
            self.messages = _without_thinking(self.messages)
            return await self.client.beta.messages.create(messages=self.messages, **params)

    async def ask(self, user_text: str, max_steps: int = 25) -> str:
        start = len(self.messages)
        # Today's date travels with the user's message (sent once, never edited), not in the system prompt.
        self.messages.append({"role": "user", "content": [{"type": "text", "text": user_text},
                                                          {"type": "text", "text": f"[{today_context()}]"}]})
        # Every request starts on the usual model. If it declines, step up the chain
        # (Haiku -> Sonnet -> Opus) and stay there until this request is finished.
        chain = escalation_chain(self.model)
        level = 0
        for _ in range(max_steps):
            model = chain[level]
            self.last_model = model
            response = await self._create(model)

            if response.stop_reason == "refusal":
                # The declined reply is not added to the conversation; the next model gets the same step.
                if level + 1 < len(chain):
                    level += 1
                    self.on_event("model_switch", {"from": model, "to": chain[level]})
                    continue
                # Every model declined: drop this request from the conversation so it doesn't affect the next one.
                del self.messages[start:]
                tried = ", ".join(model_name(m) for m in chain)
                return f"The model declined this request (tried {tried}). Try rephrasing it."

            self.messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "pause_turn":
                continue
            tool_calls = [b for b in response.content if b.type == "tool_use"]
            if response.stop_reason == "max_tokens" and not tool_calls:
                return _text(response) + "\n\n[response was cut off]"
            if not tool_calls:
                return _text(response)

            results = []
            for call in tool_calls:
                self.on_event("tool_call", {"name": call.name, "input": call.input})
                try:
                    text, is_error = await self.hub.call(call.name, call.input)
                except Exception as e:  # noqa: BLE001 - report the failure to the model
                    text, is_error = f"Error: {e}", True
                self.on_event("tool_result", {"name": call.name, "text": text, "is_error": is_error})
                results.append({"type": "tool_result", "tool_use_id": call.id, "content": text,
                                **({"is_error": True} if is_error else {})})
            self.messages.append({"role": "user", "content": results})
        return "Stopped: too many steps without finishing."


def _without_thinking(messages: list) -> list:
    """The conversation with every thinking block removed from assistant turns."""
    cleaned = []
    for msg in messages:
        content = msg.get("content")
        if msg.get("role") == "assistant" and isinstance(content, list):
            kept = [b for b in content
                    if (b.get("type") if isinstance(b, dict) else getattr(b, "type", None))
                    not in ("thinking", "redacted_thinking")]
            msg = {**msg, "content": kept or [{"type": "text", "text": "(continued)"}]}
        cleaned.append(msg)
    return cleaned


def _text(response) -> str:
    return "\n".join(b.text for b in response.content if b.type == "text").strip()
