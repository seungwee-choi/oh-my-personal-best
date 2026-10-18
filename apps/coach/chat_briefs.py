"""Read the condensed chat copies (``<Chat_Brief>``) at the end of agents/*.md.

A single-call chat surface has no subagents, no state files, no slash commands and no
orchestrator, so the full specialist prompt points it at dead ends. Each specialist
therefore carries a short ``## Chat brief`` section as its LAST section, holding one
``<Chat_Brief mode="elite">`` and one ``<Chat_Brief mode="rhythm">`` block (or a single
``mode="elite rhythm"`` block when the advice must not branch on mode, as for safety).

Stdlib only, so a surface can read briefs without the Agent SDK. ``load_agents`` uses
``strip_chat_briefs`` so the subagent prompts stay exactly what they were before the
briefs existed.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Optional

from apps.coach._assets import agents_dir as _agents_dir

MODES = ("elite", "rhythm")

#: The section opener. The section must be the file's last: everything from here on is
#: chat-only and never part of the specialist prompt.
_SECTION = re.compile(r"^---[ \t]*\n+## Chat brief[ \t]*$", re.M)
_OPEN = re.compile(r'<Chat_Brief mode="([^"]*)">')
_CLOSE = "</Chat_Brief>"


def strip_chat_briefs(body: str) -> str:
    """``body`` without its trailing ``## Chat brief`` section (unchanged when there is none)."""
    m = _SECTION.search(body)
    return body if m is None else body[:m.start()].rstrip()


def parse_chat_briefs(text: str) -> Dict[str, str]:
    """``{"elite": str, "rhythm": str}`` from one agent file's text.

    A mode is "" when its block is missing, empty, unclosed, or appears more than once —
    an ambiguous brief is treated as no brief rather than guessed at.
    """
    found: Dict[str, list] = {m: [] for m in MODES}
    m = _SECTION.search(text)
    if m is not None:
        section = text[m.end():]
        opens = list(_OPEN.finditer(section))
        for i, op in enumerate(opens):
            end = section.find(_CLOSE, op.end())
            nxt = opens[i + 1].start() if i + 1 < len(opens) else len(section)
            brief = section[op.end():end].strip() if 0 <= end <= nxt else ""
            for mode in op.group(1).split():
                if mode in found:
                    found[mode].append(brief)
    return {mode: (v[0] if len(v) == 1 else "") for mode, v in found.items()}


def load_chat_briefs(agents_dir: Optional[Path] = None) -> Dict[str, Dict[str, str]]:
    """Map agent name (file stem) -> ``{"elite": str, "rhythm": str}`` for every agents/*.md.

    Never raises: an unreadable file or a missing directory yields "" / ``{}``.
    """
    out: Dict[str, Dict[str, str]] = {}
    try:
        paths = sorted(Path(agents_dir or _agents_dir()).glob("*.md"))
    except Exception:  # noqa: BLE001
        return out
    for path in paths:
        try:
            out[path.stem] = parse_chat_briefs(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            out[path.stem] = {mode: "" for mode in MODES}
    return out
