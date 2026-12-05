"""Lets the company portal (a separate app of ours) ask Claude through THIS app, so the Claude accounts, the automatic switch and the usage
dashboard stay in one place and the portal never holds a Claude token.

Safety: text in, text out. Claude gets NO tools (no files, shell, web), a throw-away working folder and a blank API key, so the active
shared account is used and billing can never switch. The caller proves itself with a long shared secret (PORTAL_SERVICE_KEY).
"""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Any

from claude_agent_sdk import ClaudeAgentOptions

from ..claude.claude_code_service import ClaudeCodeService

MAX_SYSTEM = 20_000
MAX_PROMPT = 60_000
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)
_BLOCKED = ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "WebFetch", "WebSearch", "NotebookEdit", "Task", "TodoWrite"]


def parse_json(text: str) -> Any | None:
    """The first JSON object in an answer (Claude sometimes wraps it in a code fence or adds a sentence)."""
    t = _FENCE.sub("", text.strip())
    try:
        return json.loads(t)
    except ValueError:
        pass
    a, b = t.find("{"), t.rfind("}")
    if a != -1 and b > a:
        try:
            return json.loads(t[a : b + 1])
        except ValueError:
            return None
    return None


def build_options(system: str, model: str | None) -> ClaudeAgentOptions:
    scratch = Path(tempfile.gettempdir()) / "pr-assistant-portal"
    scratch.mkdir(exist_ok=True)
    return ClaudeAgentOptions(
        model=model or None, cwd=str(scratch), permission_mode="dontAsk", strict_mcp_config=True, setting_sources=[],
        system_prompt=system, tools=[], allowed_tools=[], disallowed_tools=_BLOCKED, max_turns=3,
        env={"ANTHROPIC_API_KEY": "", "ANTHROPIC_AUTH_TOKEN": ""},
    )


async def ask(claude: ClaudeCodeService, system: str, prompt: str, schema: dict | None, timeout: int = 150) -> dict[str, Any]:
    if schema is not None:
        system = f"{system}\n\nAnswer with ONE JSON object only (no other text, no code fence) that follows this JSON schema:\n{json.dumps(schema)}"
    text = await claude.run_custom(prompt, build_options(system, None), timeout=timeout)
    return {"text": text, "data": parse_json(text) if schema is not None else None}
