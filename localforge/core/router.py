"""Prompt routing: decide between an immediate answer and a thinking pass.

Rule of thumb requested by the user:
  * short / simple prompts  -> answer instantly, tight token budget, no reasoning
  * long / multi-part asks   -> thinking mode, bounded reasoning budget

The decision is intentionally cheap: no extra model call, just length and
structural signals, with explicit user overrides taking priority.

Beyond scoring, the router controls the model's reasoning switch on every
request (FAST / AUTO fast path = thinking explicitly disabled, THINK = enabled
and capped) and rewrites the user text for templates with inline markers.
Templates that support inline thinking toggles (Qwen3 and friends) read a
``/think`` or ``/no_think`` marker in the user turn, so:

  * thinking mode -> turn prefixed with ``/think``    -> model reasons first
  * direct answer -> turn prefixed with ``/no_think`` -> model answers straight

Both prefixes are configurable and can be switched off entirely.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# Words that imply multi-step reasoning even in a short prompt.
COMPLEX_HINTS = (
    "why", "explain", "design", "architect", "prove", "derive", "compare",
    "analyze", "analyse", "debug", "refactor", "trade-off", "tradeoff",
    "step by step", "plan", "implement", "optimize", "benchmark", "critique",
    "evaluate", "root cause", "algorithm", "complexity", "strategy",
)
CODE_HINTS = ("```", "def ", "class ", "import ", "select ", "traceback",
              "stack trace", "regex", "sql ", "function(", "async def")

# Short commands that ask the agent to touch the machine. These stay on the
# fast path (no thinking pass) but get a tool-sized token budget so a native
# tool call is not truncated mid-JSON.
COMPUTER_PATTERNS = re.compile(
    r"(?:"
    r"\b(?:open|launch|start|run|execute)\s+(?:a\s+|an\s+|the\s+)?"
    r"(?:\w+\s+){0,3}(?:app|application|program|file|folder|directory|command|"
    r"script|terminal|powershell|cmd|notepad|explorer|settings|browser|chrome|"
    r"edge|word|excel)\b"
    r"|\b(?:click|double-click|right-click|type|press|scroll|drag|focus|"
    r"minimize|maximize|close|kill|terminate)\b"
    r"|\b(?:take|capture|grab)\s+(?:a\s+)?screenshot\b"
    r"|\b(?:read|write|create|delete|remove|rename|move|copy|paste|save|edit)"
    r"\s+(?:a\s+|an\s+|the\s+)?(?:\w+\s+){0,2}"
    r"(?:file|folder|directory|path|text|clipboard|content)\b"
    r"|\b(?:install|uninstall|download|upload|update)\b"
    r"|\b(?:restart|shutdown|reboot|lock|sleep|hibernate)\s+(?:the\s+)?"
    r"(?:computer|pc|machine|system|windows)\b"
    r"|\b(?:set|change|adjust)\s+(?:the\s+)?(?:volume|brightness|wallpaper|"
    r"resolution|power|network|wifi|proxy)\b"
    r"|\b(?:list|show|find|inspect)\s+(?:the\s+)?(?:windows|processes|"
    r"services|files|folders|drives)\b"
    r"|\b(?:powershell|ipconfig|tasklist|systeminfo|netstat|regedit|"
    r"registry|task scheduler)\b"
    r")",
    re.IGNORECASE,
)

THINK_DIRECTIVE = ("/think", "/thinking", "/deep", "/reason")
FAST_DIRECTIVE = ("/fast", "/quick", "/nothink", "/no_think")

REASONING_MODELS = ("qwen3", "deepseek-r1", "deepseek-r1-distill", "reasoning",
                    "thinking", "magistral", "phi-4-reasoning")

# Families whose chat template understands an inline /think or /no_think
# marker inside the user turn. This is a Qwen3 feature - Qwen2.5 and other
# templates have no such marker and would only see the text as noise.
INLINE_THINK_FAMILIES = ("qwen3", "qwen-3")

# Families whose chat template has a native enable_thinking kwarg and should
# not get the portable "step by step" system nudge on top of it.
TEMPLATE_THINK_FAMILIES = (
    "qwen3", "qwen-3", "gemma-4", "gemma4", "gemma-3n", "gemma3n",
)


@dataclass
class Decision:
    mode: str                       # "fast" | "think"
    reason: str
    forced: bool = False
    explicit: bool = False          # the user typed a /think or /fast directive
    chars: int = 0
    score: int = 0
    max_tokens: int = 0
    body: str = ""                  # the user's text, without any directive
    prompt: str = ""                # what is actually sent to the model
    directive: str = ""             # "/think" / "/no_think" / ""
    payload: dict = field(default_factory=dict)
    note: str = ""
    action: bool = False            # the prompt asks to touch the machine
    agent: bool = False             # tools are available for this turn
    full_budget: bool = False       # attachments/large payloads need full room

    @property
    def label(self) -> str:
        base = "FAST" if self.mode == "fast" else "THINK"
        return f"{base}·ACT" if self.agent else base


def _sentences(text: str) -> int:
    return max(1, len(re.findall(r"[.!?]+(?:\s|$)", text)) or 1)


def _strip_directives(text: str) -> tuple[str, str | None, str]:
    stripped = text.lstrip()
    low = stripped.lower()
    for token in sorted(THINK_DIRECTIVE, key=len, reverse=True):
        if low == token or (low.startswith(token) and low[len(token)].isspace()):
            return stripped[len(token):].lstrip(), "think", stripped[:len(token)]
    for token in sorted(FAST_DIRECTIVE, key=len, reverse=True):
        if low == token or (low.startswith(token) and low[len(token)].isspace()):
            return stripped[len(token):].lstrip(), "fast", stripped[:len(token)]
    return text, None, ""


def classify(text: str, mode: str = "auto", fast_chars: int = 140,
             think_chars: int = 260, *, tools_available: bool = False,
             fast_agent: bool = True) -> Decision:
    """Score a prompt and pick fast vs thinking.

    When tools are available, a short computer-use command stays on the fast
    path but is marked ``agent`` so the caller raises the token budget. If fast
    acting is switched off, the same command is promoted to the thinking path
    instead of losing tool access.
    """
    body, forced_mode, typed_directive = _strip_directives(text)
    body = body.strip()
    chars = len(body)
    words = len(body.split())
    sentences = _sentences(body)
    low = body.lower()
    wants_action = bool(COMPUTER_PATTERNS.search(low))
    agent = False

    score = 0
    if chars > fast_chars:
        score += 2
    if chars > think_chars:
        score += 2
    if words > 60:
        score += 1
    if sentences > 2:
        score += 1
    if low.count("?") > 1:
        score += 1
    if any(h in low for h in CODE_HINTS):
        score += 2
    if any(h in low for h in COMPLEX_HINTS):
        score += 2
    if any(m in low for m in ("and then", "after that", "followed by", "as well as")):
        score += 1
    if body.count("\n") > 3:
        score += 1

    choice = mode.lower()
    forced = False
    explicit = False
    if forced_mode:
        choice = forced_mode
        forced = True
        explicit = True
        reason = "explicit /" + forced_mode + " directive"
    elif choice in ("fast", "think"):
        forced = True
        reason = f"forced by router setting ({choice})"
    elif chars <= fast_chars and sentences <= 2 and score <= 1:
        choice = "fast"
        reason = f"short prompt ({chars} chars, 1-2 sentences)"
    elif score >= 3 or chars > think_chars:
        choice = "think"
        reason = f"complex prompt (score {score}, {chars} chars)"
    else:
        choice = "fast"
        reason = f"moderate prompt but low complexity (score {score})"

    if tools_available and wants_action:
        if choice == "fast" and not fast_agent:
            choice = "think"
            reason = "computer-use intent needs tools; fast acting is off"
        agent = True
        reason += " · computer-use intent"

    return Decision(
        mode=choice, reason=reason, forced=forced, explicit=explicit,
        chars=chars, score=score, body=body or text.strip(),
        prompt=body or text.strip(),
        directive=typed_directive,
        action=wants_action,
        agent=agent,
    )


def is_reasoning_model(model_name: str) -> bool:
    low = (model_name or "").lower()
    return any(tag in low for tag in REASONING_MODELS)


def supports_inline_think(model_name: str) -> bool:
    """True when the model's template reads an inline /think marker."""
    low = (model_name or "").lower()
    return any(fam in low for fam in INLINE_THINK_FAMILIES)


def supports_template_thinking(model_name: str) -> bool:
    """True for families with a native enable_thinking chat-template kwarg."""
    low = (model_name or "").lower()
    return any(fam in low for fam in TEMPLATE_THINK_FAMILIES)


def build_payload(decision: Decision, model_name: str, base_max_tokens: int,
                  fast_cap: int = 320, think_directive: str = "/think",
                  fast_directive: str = "/no_think",
                  agent_max_tokens: int = 1024,
                  think_max_tokens: int = 1536,
                  think_budget_tokens: int | None = 512) -> Decision:
    """Attach request extras, token budgets and inline directives.

    Every non-THINK turn explicitly disables template reasoning (the request
    carries ``enable_thinking: false``, ``reasoning_budget_tokens: 0`` and, for
    Qwen3, ``/no_think``). THINK turns enable template reasoning and send the
    configured per-request reasoning budget (``think_budget_tokens``; negative
    means unlimited, 0 turns reasoning off), so reasoning cannot swallow the
    whole output budget and leave the reply empty.
    """
    name = (model_name or "").lower()
    inline = supports_inline_think(name)
    template = supports_template_thinking(name)
    body = decision.body or decision.prompt
    mode_marker = {"_localforge_mode": "think" if decision.mode == "think" else "fast"}

    if decision.mode == "think":
        decision.max_tokens = max(base_max_tokens, think_max_tokens, 1024)
        decision.payload = {
            "chat_template_kwargs": {"enable_thinking": True},
            **mode_marker,
        }
        try:
            budget = int(think_budget_tokens) if think_budget_tokens is not None else 512
        except (TypeError, ValueError):
            budget = 512
        if budget >= 0:
            decision.payload["reasoning_budget_tokens"] = budget
        if template:
            decision.note = "thinking enabled (template switch)"
        elif is_reasoning_model(name):
            decision.note = "reasoning model: thinks by default"
        else:
            # Plain instruct model: the template ignores the switch; a short
            # system nudge is the portable way to ask for a working-out first.
            decision.note = "system nudge: work it out step by step"

        # Keep the /think marker only for Qwen3-style templates, or when the
        # user typed a directive explicitly. Other families use their native
        # template switch instead of seeing the marker as prompt noise.
        if decision.explicit:
            decision.directive = decision.directive or think_directive
            decision.note += " (directive kept as typed)"
        elif inline and think_directive:
            decision.directive = think_directive
            decision.note += f" + {think_directive}"
        else:
            decision.directive = ""
    else:
        if decision.agent:
            # A fast computer-use turn still needs room for a native tool call
            # plus the follow-up answer; the chat-only fast cap is too small.
            cap = max(fast_cap, agent_max_tokens)
        else:
            cap = fast_cap
        if decision.full_budget:
            # Attachments need the full answer window, but still stay on the
            # direct path unless the user actually asked for THINK.
            decision.max_tokens = max(base_max_tokens, max(cap, 1024))
        else:
            decision.max_tokens = min(base_max_tokens, cap)
        decision.payload = {
            "chat_template_kwargs": {"enable_thinking": False},
            "reasoning_budget_tokens": 0,
            **mode_marker,
        }
        if template:
            decision.note = "thinking disabled (template switch)"
        elif is_reasoning_model(name):
            decision.note = "reasoning suppressed"
        else:
            decision.note = "direct answer"
        if decision.agent:
            decision.note += " + computer-use tool budget"
        if decision.full_budget:
            decision.note += " + attachment response budget"

        # Short prompt -> suppress reasoning so the answer comes back at once.
        if not decision.explicit and inline and fast_directive:
            decision.directive = fast_directive
            decision.note += f" + {fast_directive}"
        else:
            decision.directive = ""

    decision.prompt = (
        f"{decision.directive}\n{body}" if decision.directive else body
    )
    return decision


def system_hint(decision: Decision, model_name: str) -> str:
    """Extra system line for models with no native thinking switch."""
    if decision.mode != "think":
        return ""
    if is_reasoning_model(model_name) or supports_template_thinking(model_name):
        return ""
    return ("Work through the problem step by step before answering, "
            "then give the final answer in a compact form.")
