"""Small utilities: calculator, clock and long-term memory."""

from __future__ import annotations

import ast
import json
import math
import operator
import time
from datetime import datetime

from .. import config
from . import Ctx, Tool, ToolResult, obj

MEMORY = config.DATA / "memory.json"

_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos,
}
_FUNCS = {k: getattr(math, k) for k in dir(math) if not k.startswith("_")}
_FUNCS.update({"abs": abs, "round": round, "min": min, "max": max, "sum": sum})


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        a, b = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(b) > 10000:
            raise ValueError("exponent too large")
        return _OPS[type(node.op)](a, b)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Name) and node.id in _FUNCS and not callable(_FUNCS[node.id]):
        return _FUNCS[node.id]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        return _FUNCS[node.func.id](*[_eval(a) for a in node.args])
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval(e) for e in node.elts]
    raise ValueError(f"unsupported expression: {ast.dump(node)[:60]}")


async def calculator(args: dict, ctx: Ctx) -> ToolResult:
    expr = (args.get("expression") or "").replace("^", "**").replace("×", "*").replace("÷", "/")
    try:
        val = _eval(ast.parse(expr, mode="eval"))
    except Exception as e:  # noqa: BLE001
        return ToolResult(f"Could not evaluate '{expr}': {e}. For complex math use run_python.", error=True)
    if isinstance(val, float) and val.is_integer() and abs(val) < 1e15:
        val = int(val)
    return ToolResult(f"{expr} = {val}", display={"kind": "calc", "expression": expr, "value": str(val)})


async def get_datetime(args: dict, ctx: Ctx) -> ToolResult:
    now = datetime.now().astimezone()
    return ToolResult(now.strftime("%A, %d %B %Y, %H:%M:%S %Z (UTC%z)"))


def load_memories() -> list[dict]:
    try:
        return json.loads(MEMORY.read_text(encoding="utf-8"))
    except Exception:
        return []


def save_memories(items: list[dict]):
    MEMORY.write_text(json.dumps(items, indent=1), encoding="utf-8")


async def save_memory(args: dict, ctx: Ctx) -> ToolResult:
    fact = (args.get("fact") or "").strip()
    if not fact:
        return ToolResult("Nothing to remember.", error=True)
    if ctx.chat.get("temporary"):
        return ToolResult("This is a temporary chat, so nothing is saved to memory.", error=True)
    items = load_memories()
    if any(m["text"].lower() == fact.lower() for m in items):
        return ToolResult("Already remembered.")
    items.append({"id": int(time.time() * 1000), "text": fact[:500], "created": time.time()})
    save_memories(items[-200:])
    return ToolResult(f"Saved to memory: {fact}", display={"kind": "memory", "text": fact})


async def forget_memory(args: dict, ctx: Ctx) -> ToolResult:
    q = (args.get("fact") or "").strip().lower()
    items = load_memories()
    keep = [m for m in items if q not in m["text"].lower()]
    save_memories(keep)
    return ToolResult(f"Forgot {len(items) - len(keep)} memory item(s).")


TOOLS = [
    Tool("calculator", "Evaluate a math expression exactly (arithmetic, powers, sqrt, sin, log, pi, e…). Use instead of mental math.",
         obj({"expression": {"type": "string", "description": "e.g. '(17.5*3)/4 + sqrt(2)'"}}, ["expression"]), calculator, "Calculating", "calc"),
    Tool("get_datetime", "Get the current local date and time.", obj({}), get_datetime, "Checking the time", "clock"),
    Tool("save_memory", "Remember a lasting fact about the user or their preferences for future conversations (name, projects, likes, how they want answers). Only save things worth keeping.",
         obj({"fact": {"type": "string"}}, ["fact"]), save_memory, "Remembering", "memory"),
    Tool("forget_memory", "Forget remembered facts that contain the given text.",
         obj({"fact": {"type": "string"}}, ["fact"]), forget_memory, "Forgetting", "memory"),
]
