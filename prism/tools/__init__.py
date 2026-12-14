"""Tools the language model can call."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable


@dataclass
class ToolResult:
    text: str  # what the model reads
    media: list = field(default_factory=list)  # gallery items / files to show the user
    display: dict = field(default_factory=dict)  # extra structured data for the UI card
    error: bool = False
    look: list = field(default_factory=list)  # image files the model itself should see (when it has vision)


@dataclass
class Ctx:
    chat: dict
    mode: str
    workspace: Path
    sandbox: Path
    settings: dict
    emit: Callable[[dict], None]
    cancel: asyncio.Event
    approve: Callable[[str, dict], Awaitable[bool]]
    part_id: str = ""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    run: Callable[[dict, Ctx], Awaitable[ToolResult]]
    label: str = ""
    icon: str = "tool"

    def schema(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}


def obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


def build_tools(mode: str, ctx_settings: dict, enabled: dict | None = None, goal: bool = False) -> list[Tool]:
    from . import code, media, misc, testing, web

    enabled = enabled or {}
    groups = {
        "web": web.TOOLS,
        "media": media.tools(),
        "python": [code.RUN_PYTHON],
        "utility": misc.TOOLS,
    }
    if mode == "code":
        groups["files"] = code.FILE_TOOLS
        groups["shell"] = [code.RUN_COMMAND, testing.RUN_TESTS]
        groups["browser"] = [testing.CHECK_PAGE]
    out: list[Tool] = []
    for group, tools in groups.items():
        if enabled.get(group, True) is False:
            continue
        out.extend(tools)
    if goal:  # /goal: the agent says when it's done
        out.append(testing.FINISH_GOAL)
    return out


TOOL_GROUPS = [
    {"id": "web", "label": "Web search & browsing", "modes": ["chat", "code"]},
    {"id": "media", "label": "Image & video generation", "modes": ["chat", "code"]},
    {"id": "python", "label": "Python sandbox", "modes": ["chat", "code"]},
    {"id": "utility", "label": "Calculator, clock & memory", "modes": ["chat", "code"]},
    {"id": "files", "label": "Read & edit project files", "modes": ["code"]},
    {"id": "shell", "label": "Run terminal commands and tests", "modes": ["code"]},
    {"id": "browser", "label": "Test pages in a browser", "modes": ["code"]},
]
