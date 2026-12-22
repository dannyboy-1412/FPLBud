"""Exact arithmetic for the chat model.

Frontier assistants hand arithmetic to a code tool instead of doing it in their heads. This is
the small, safe version: one expression, numbers and a few functions, no names or attributes.
The result lands in the turn's tool results, so the grounding check accepts a total or a gap
the model computed here.
"""

from __future__ import annotations

import ast
import math
import operator
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from fplcore.chat.registry import BoundTool
from fplcore.chat.types import UNSOURCED_CODE, ToolContext, ToolResult, failure

MAX_EXPRESSION = 300
MAX_POWER = 6
MAX_MAGNITUDE = 1e12
FIGURE_TOLERANCE = 0.05
# Counts and scale factors a sum may use without a source: weeks, squad size, per-90, percent.
STRUCTURAL = frozenset({float(count) for count in range(16)} | {38.0, 90.0, 100.0})

_BINARY: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_FUNCTIONS: dict[str, Callable[..., float]] = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": lambda *items: math.fsum(items),
    "avg": lambda *items: math.fsum(items) / len(items),
    "sqrt": math.sqrt,
}


class CalcError(ValueError):
    pass


def evaluate(expression: str) -> float:
    if len(expression) > MAX_EXPRESSION:
        raise CalcError("expression is too long")
    try:
        tree = ast.parse(_normal(expression), mode="eval")
    except SyntaxError as exc:
        raise CalcError("not a valid expression") from exc
    value = _eval(tree.body)
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise CalcError("result is not a finite number")
    return value


def unsourced(expression: str, figures: set[float]) -> list[float]:
    """Operands no tool result or CONTEXT line gave. Empty when the sum is sourced.

    The grounding check trusts a result from here, so an invented number must not get in. A small
    count may scale a sourced figure (6.1 * 3). It may not be added to one, or stand on its own.
    """
    return _unsourced(ast.parse(_normal(expression), mode="eval").body, figures)


def _unsourced(node: ast.AST, figures: set[float]) -> list[float]:
    if isinstance(node, ast.Constant):
        value = float(node.value) if isinstance(node.value, int | float) else 0.0
        return [] if _seen(value, figures) else [value]
    if isinstance(node, ast.UnaryOp):
        return _unsourced(node.operand, figures)
    if isinstance(node, ast.BinOp):
        left = _unsourced(node.left, figures)
        right = _unsourced(node.right, figures)
        if not isinstance(node.op, ast.Add | ast.Sub):
            if not left and _is_count(node.right):
                return []
            if not right and _is_count(node.left):
                return []
        return left + right
    if isinstance(node, ast.Call):
        args = node.args
        if isinstance(node.func, ast.Name) and node.func.id == "round":
            args = args[:1]  # the second argument is only a number of places
        return [value for arg in args for value in _unsourced(arg, figures)]
    return []


def _is_count(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value in STRUCTURAL


def _seen(value: float, figures: set[float]) -> bool:
    if value in figures:
        return True
    if value == int(value):
        return False
    return any(abs(value - figure) <= FIGURE_TOLERANCE for figure in figures)


def _normal(expression: str) -> str:
    return expression.strip().replace("×", "*").replace("−", "-")


def _eval(node: ast.AST) -> float:
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int | float)
        and not isinstance(node.value, bool)
    ):
        return _bounded(float(node.value))
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        left = _eval(node.left)
        right = _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_POWER:
            raise CalcError("power is too large")
        try:
            return _bounded(_BINARY[type(node.op)](left, right))
        except ZeroDivisionError as exc:
            raise CalcError("division by zero") from exc
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCTIONS
        and not node.keywords
    ):
        args = [_eval(arg) for arg in node.args]
        if not args:
            raise CalcError(f"{node.func.id} needs at least one number")
        try:
            return _bounded(float(_FUNCTIONS[node.func.id](*args)))
        except (TypeError, ValueError) as exc:
            raise CalcError(f"bad arguments to {node.func.id}") from exc
    if isinstance(node, ast.Tuple | ast.List):
        raise CalcError("give one expression, not a list")
    raise CalcError("only numbers, + - * / ** %, brackets and abs round min max sum avg sqrt")


def _bounded(value: float) -> float:
    if abs(value) > MAX_MAGNITUDE:
        raise CalcError("number is too large")
    return value


def tidy(value: float) -> int | float:
    rounded = round(value, 4)
    if rounded == int(rounded):
        return int(rounded)
    return rounded


class CalculateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expression: str = Field(max_length=MAX_EXPRESSION)
    label: str | None = Field(default=None, max_length=60)


def _run(ctx: ToolContext, args: BaseModel, conn: Any) -> ToolResult:
    del conn
    parsed = CalculateArgs.model_validate(args.model_dump())
    try:
        value = evaluate(parsed.expression)
    except CalcError as exc:
        return failure("INVALID_ARGUMENT", str(exc), hint="Example: (6.4 + 5.9 + 7.1) - 4")
    unknown = unsourced(parsed.expression, ctx.figures)
    if unknown:
        listed = ", ".join(f"{number:g}" for number in unknown)
        return failure(
            UNSOURCED_CODE,
            f"Not from a tool result or CONTEXT this turn: {listed}.",
            hint="Look the figures up first, then calculate in a later round.",
        )
    data: dict[str, Any] = {"expression": parsed.expression, "result": tidy(value)}
    if parsed.label:
        data["label"] = parsed.label
    return ToolResult(ok=True, data=data)


calculate = BoundTool(
    name="calculate",
    description=(
        "Exact arithmetic on figures from other tools: totals over a horizon, gaps between players, "
        "points per £m, net gain after a hit. One expression with + - * / ** %, brackets and "
        "abs, round, min, max, sum, avg, sqrt. Use it for any figure you state that no tool returned. "
        "Every figure in it must already be in CONTEXT or an earlier result this turn. "
        "label names the figure, such as 'gain over 3 GWs'."
    ),
    args_model=CalculateArgs,
    handler=_run,
    timeout_s=2.0,
    trusted=True,
    needs_conn=False,
)
