"""Read the condensed chat copies of the specialists — ``chat_briefs/<name>.md``.

A single-call chat surface has no subagents, no state files, no slash commands and no
orchestrator, so the full specialist prompt (agents/*.md) points it at dead ends. Each chat
coach therefore has a short brief in its own file, OUTSIDE agents/ so neither the Claude Code
plugin nor ``load_agents`` ever reads it as part of a subagent. A file holds one
``<Chat_Brief mode="elite">`` and one ``<Chat_Brief mode="rhythm">`` block, or a single
``mode="elite rhythm"`` block when the advice must not branch on mode (safety).

Like ``_assets``, the repo layout wins (dev edits) and the bundled copy is the fallback
(setup.py copies chat_briefs/ into apps/coach/_bundled/). Stdlib only, so a surface can read
briefs without the Agent SDK.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Optional

from apps.coach._assets import REPO_ROOT

MODES = ("elite", "rhythm")

#: The chat coach backed by two specialists. Their briefs are injected together, in this order.
CADENCE = ("plan-architect", "session-coach")

#: The line that opens each brief's safety section. Everything after it, to the end of the
#: brief, is safety text — an evaluator that wants a brief without its safety rules cuts here.
SAFETY_HEADER = "Safety:"

_BUNDLE = Path(__file__).resolve().parent / "_bundled"
_OPEN = re.compile(r'<Chat_Brief mode="([^"]*)">')
_CLOSE = "</Chat_Brief>"


def chat_briefs_dir() -> Path:
    """Directory of chat briefs (chat_briefs/*.md)."""
    for cand in (REPO_ROOT / "chat_briefs", _BUNDLE / "chat_briefs"):
        if cand.is_dir():
            return cand
    return REPO_ROOT / "chat_briefs"


def parse_chat_briefs(text: str) -> Dict[str, str]:
    """``{"elite": str, "rhythm": str}`` from one brief file's text.

    A mode is "" when its block is missing, empty, unclosed, or appears more than once —
    an ambiguous brief is treated as no brief rather than guessed at.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    found: Dict[str, list] = {m: [] for m in MODES}
    opens = list(_OPEN.finditer(text))
    for i, op in enumerate(opens):
        end = text.find(_CLOSE, op.end())
        nxt = opens[i + 1].start() if i + 1 < len(opens) else len(text)
        brief = text[op.end():end].strip() if 0 <= end <= nxt else ""
        for mode in op.group(1).split():
            if mode in found:
                found[mode].append(brief)
    return {mode: (v[0] if len(v) == 1 else "") for mode, v in found.items()}


def load_chat_briefs(briefs_dir: Optional[Path] = None) -> Dict[str, Dict[str, str]]:
    """Map agent name (file stem) -> ``{"elite": str, "rhythm": str}`` for every brief file.

    Never raises: an unreadable file yields "" for both modes, a missing directory ``{}``.
    """
    out: Dict[str, Dict[str, str]] = {}
    try:
        paths = sorted(Path(briefs_dir or chat_briefs_dir()).glob("*.md"))
    except Exception:  # noqa: BLE001
        return out
    for path in paths:
        try:
            out[path.stem] = parse_chat_briefs(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            out[path.stem] = {mode: "" for mode in MODES}
    return out
