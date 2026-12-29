"""Safe calculator tool (course branch 09). Parses arithmetic with Python's `ast` and evaluates only an
allowlist of node types, so `__import__('os')` or attribute tricks are impossible. Never uses eval()."""

from __future__ import annotations

import ast
import math
import operator
import re
from collections.abc import Callable
from typing import Any

from docthread.core.errors import ValidationFailed

MAX_EXPR_LEN = 200
MAX_EXPONENT = 100
MAX_NODES = 120
MAX_ABS = 1e300

_BINOPS: dict[type[ast.operator], Callable[[Any, Any], Any]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY: dict[type[ast.unaryop], Callable[[Any], Any]] = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS: dict[str, Callable[..., Any]] = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sqrt": math.sqrt,
}


class CalculatorError(ValidationFailed):
    code = "calculator_error"


def _check(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CalculatorError("only numbers are allowed")
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        raise CalculatorError("result is not a finite number")
    if abs(value) > MAX_ABS:
        raise CalculatorError("number too large")
    return value


def _eval(node: ast.AST) -> Any:
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant):
        return _check(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > MAX_EXPONENT:
            raise CalculatorError(f"exponent larger than {MAX_EXPONENT}")
        if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
            raise CalculatorError("division by zero")
        return _check(_BINOPS[type(node.op)](left, right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _check(_UNARY[type(node.op)](_eval(node.operand)))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCS
        and not node.keywords
        and 0 < len(node.args) <= 10
    ):
        args = [_eval(a) for a in node.args]
        if node.func.id == "sqrt" and args[0] < 0:
            raise CalculatorError("square root of a negative number")
        if node.func.id == "round" and len(args) == 2:
            args[1] = int(args[1])
        return _check(_FUNCS[node.func.id](*args))
    raise CalculatorError(f"not allowed in a calculation: {type(node).__name__}")


def safe_eval(expression: str) -> int | float:
    """Evaluate arithmetic safely. Raises CalculatorError for anything else."""
    expr = expression.strip().replace("^", "**").replace("×", "*").replace("÷", "/")
    if not expr:
        raise CalculatorError("empty expression")
    if len(expr) > MAX_EXPR_LEN:
        raise CalculatorError(f"expression longer than {MAX_EXPR_LEN} characters")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise CalculatorError("not a valid arithmetic expression") from exc
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise CalculatorError("expression too complex")
    result = _eval(tree)
    if isinstance(result, float) and result.is_integer() and abs(result) < 1e15:
        return int(result)
    return round(result, 10) if isinstance(result, float) else result


_EXPR = re.compile(r"(?:sqrt|abs|round|min|max|[\d.()+\-*/%^×÷,\s])+")


def extract_expression(question: str) -> str | None:
    """Pull the arithmetic part out of e.g. 'what is (12 + 3) * 4?'."""
    q = question.lower().replace("what is", " ").replace("calculate", " ").replace("compute", " ")
    # "18% of 2450" -> "(18/100)*2450"
    q = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\s*(\d+(?:\.\d+)?)", r"(\1/100)*\2", q)
    best = max((m.group(0).strip(" ,") for m in _EXPR.finditer(q)), key=len, default="")
    return best if re.search(r"\d", best) else None


def format_number(value: int | float) -> str:
    return f"{value:,}" if isinstance(value, int) else f"{value:,.6g}" if abs(value) >= 1e6 else f"{value:g}"
