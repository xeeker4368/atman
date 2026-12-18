"""Reading a Moltbook verification challenge (Job M). **One job: challenge text in, answer out.**

Design of record: ``docs/MOLTBOOK_POST_DESIGN.md`` P12; decision #62. Moltbook may hold a new post
hidden until a garbled word problem with two numbers and one operation is answered, as a bare
number with two decimals ("15.00"). Its ``skill.md`` describes the format; **no real challenge
has been seen**, so every fixture is invented from that description.

* **A separate local-model call** on ``integrity.classifier_model`` (the chat model unless pinned,
  so no model swap), at temperature 0, with **no tools, no history and no system context from the
  chat**: the system message is :data:`moltbook_texts.SOLVER_INSTRUCTIONS` and the only user
  message is the challenge text.
* **The model reads, code computes.** The reply must be exactly ``{"a", "op", "b"}``: finite
  numbers, ``op`` one of ``+ - * /``. A divide by zero is refused. The arithmetic is done with
  ``Decimal`` and formatted to two decimals.
* **Two readings must agree** (:data:`READINGS`), or nothing is submitted. At temperature 0 the
  two calls are nearly identical, so agreement guards against a nondeterministic or malformed
  reading, not a consistent misreading (P12).
* **The challenge text is untrusted** and goes nowhere else: it is never stored, logged, traced
  or returned. A :class:`Solution`'s ``reason`` is this module's own words, never the model's
  reply or an exception's text (an Ollama error can quote the reply).
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from program import config
from program.engine import ollama
from program.tools import moltbook_texts as texts

logger = logging.getLogger(__name__)

#: How many readings must agree before an answer is submitted. Lyle's ruling: at least two.
READINGS = 2
#: The operations a challenge may use (skill.md).
OPERATIONS = frozenset({"+", "-", "*", "/"})
#: Output tokens for one reading: a JSON object of three short fields.
NUM_PREDICT = 64
#: A number outside this is not a reading of a word problem; refused rather than submitted.
MAX_ABS = Decimal("1e12")
_CENT = Decimal("0.01")


class Unreadable(ValueError):
    """A reading that cannot be used. Its message is this module's own words."""


@dataclass(frozen=True)
class Reading:
    a: Decimal
    op: str
    b: Decimal


@dataclass(frozen=True)
class Solution:
    """``answer`` is the string to submit ("15.00"), or ``None``: then nothing is submitted and
    ``reason`` says why, in this module's own words."""

    answer: str | None
    reason: str = ""


def _number(value: Any, name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Unreadable(f"{name} is not a number")
    if isinstance(value, float) and not math.isfinite(value):
        raise Unreadable(f"{name} is not finite")
    number = Decimal(str(value))
    if abs(number) > MAX_ABS:
        raise Unreadable(f"{name} is implausibly large")
    return number


def _strip_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text[3:-3].strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()
    return text


def parse_reading(reply: str) -> Reading:
    """Strictly validate one model reply: exactly ``{"a", "op", "b"}`` and nothing else."""
    try:
        data = json.loads(_strip_fence(reply or ""))
    except ValueError:
        raise Unreadable("the reply was not a JSON object") from None
    if not isinstance(data, dict) or set(data) != {"a", "op", "b"}:
        raise Unreadable("the reply did not have exactly the keys a, op and b")
    op = data["op"]
    if not isinstance(op, str) or op.strip() not in OPERATIONS:
        raise Unreadable("the operation was not one of + - * /")
    return Reading(_number(data["a"], "a"), op.strip(), _number(data["b"], "b"))


def compute(reading: Reading) -> str:
    """The answer, computed in code, as a string with two decimals."""
    a, op, b = reading.a, reading.op, reading.b
    if op == "/" and b == 0:
        raise Unreadable("the reading divides by zero")
    try:
        if op == "+":
            value = a + b
        elif op == "-":
            value = a - b
        elif op == "*":
            value = a * b
        else:
            value = a / b
        result = value.quantize(_CENT, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ArithmeticError):
        raise Unreadable("the arithmetic could not be done") from None
    if result == 0:
        result = abs(result)  # never "-0.00"
    return f"{result:.2f}"


def _read_once(challenge_text: str) -> Reading:
    """One isolated reading. No tools, no history: two messages and nothing else."""
    messages = [{"role": "system", "content": texts.SOLVER_INSTRUCTIONS},
                {"role": "user", "content": challenge_text}]
    try:
        reply = ollama.chat_text(
            messages, model=config.classifier_model(),
            options={"temperature": 0, "num_predict": NUM_PREDICT, "think": False},
            timeout=config.moltbook_solver_timeout_seconds())
    except ollama.OllamaError as exc:
        # The exception's text can quote the model's reply; only its kind is kept.
        raise Unreadable(f"the local model could not be used ({type(exc).__name__})") from None
    return parse_reading(reply)


def solve(challenge_text: str) -> Solution:
    """Read the challenge :data:`READINGS` times; answer only when every reading agrees."""
    if not isinstance(challenge_text, str) or not challenge_text.strip():
        return Solution(None, "the challenge was empty")
    readings: list[Reading] = []
    try:
        for _ in range(READINGS):
            readings.append(_read_once(challenge_text))
        if any(r != readings[0] for r in readings[1:]):
            raise Unreadable("the readings disagreed")
        answer = compute(readings[0])
    except Unreadable as exc:
        logger.info("moltbook verification: not answered (%s)", exc)
        return Solution(None, str(exc))
    logger.info("moltbook verification: %d readings agreed", READINGS)
    return Solution(answer)
