"""moltrust_verify says when the trust score is withheld (ops FIX-MCP-SCORE-NULL-1223).

Since 2026-12-23 `/a2a/agent-card/{did}` answers a withheld score with
`score: null` and `withheld: true`, where it used to say 0.0. The tool put that
null into the score line. On 2026-12-24 the hosted endpoint answered for
did:moltrust:157224190be24072:

    Score:    None/5 (0 ratings)

The second half of this file is the guard: no other tool may put a number in the
place of a missing score.
"""

import ast
import pathlib
import re
from unittest.mock import AsyncMock

import pytest

import moltrust_mcp_server.server as server

from .conftest import TOOLS
from .test_server import make_ctx, make_response, mock_client  # noqa: F401

DID = "did:moltrust:157224190be24072"


async def verify(client, trust: dict) -> str:
    """The tool's answer for a registered agent whose card carries `trust`."""
    answers = {
        f"/identity/verify/{DID}": make_response(
            200, {"did": DID, "verified": True, "withheld": False}
        ),
        f"/a2a/agent-card/{DID}": make_response(
            200, {"name": "moltrust-vet", "platform": "clawhub", "trust": trust}
        ),
    }
    client.http.get = AsyncMock(side_effect=lambda path, **kw: answers[path])
    tool = TOOLS["moltrust_verify"].fn
    return await tool(did=DID, ctx=make_ctx(client))


def score_line(out: str) -> str:
    lines = [line for line in out.splitlines() if line.startswith("Score:")]
    assert len(lines) == 1, out
    return lines[0]


async def test_a_withheld_score_is_shown_as_withheld(mock_client):  # noqa: F811
    out = await verify(mock_client, {"score": None, "withheld": True, "totalRatings": 0})
    line = score_line(out)
    assert "WITHHELD" in line
    assert not re.search(r"\d", line), line
    assert "None" not in out
    assert "fewer than 3 independent endorsers" in out


async def test_a_withheld_score_leaves_the_rest_of_the_card(mock_client):  # noqa: F811
    """Only the score is withheld. The agent is registered and verified."""
    out = await verify(
        mock_client,
        {"score": None, "withheld": True, "totalRatings": 2, "baseAnchor": "0xe4"},
    )
    assert "Verified: Yes" in out
    assert "Name:     moltrust-vet" in out
    assert "Ratings:  2" in out
    assert "On-chain: Yes" in out


@pytest.mark.parametrize("trust", [{}, {"totalRatings": 0}, {"score": None}])
async def test_a_card_without_a_score_gets_no_number(mock_client, trust):  # noqa: F811
    out = await verify(mock_client, trust)
    line = score_line(out)
    assert not re.search(r"\d", line), line
    assert "None" not in out


@pytest.mark.parametrize("score", [0.0, 0, 42.5, 85.0])
async def test_a_score_is_printed_as_it_is(mock_client, score):  # noqa: F811
    """The counter-check: a score of 0 is a finding and stays a number."""
    out = await verify(
        mock_client, {"score": score, "withheld": False, "totalRatings": 1}
    )
    assert score_line(out) == f"Score:    {score}/100 (1 ratings)"
    assert "WITHHELD" not in out


# ---------------------------------------------------------------------------
# Guard
# ---------------------------------------------------------------------------

TRUST_SCORE_KEYS = {"score", "trust_score"}

# These two read the average of the ratings. It is 0 for an agent nobody has
# rated, and the API never withholds it.
RATING_AVERAGE = {"moltrust_reputation", "moltrust_credential"}


def number_for_a_missing_score(source: str) -> "list[tuple[str, int]]":
    """Every `.get("score", <number>)` and `.get("score") or <number>`."""

    def reads_score(node: ast.AST) -> bool:
        return (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and bool(node.args)
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value in TRUST_SCORE_KEYS
        )

    def is_number(node: ast.AST) -> bool:
        return isinstance(node, ast.Constant) and type(node.value) in (int, float)

    found = []
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if reads_score(node) and len(node.args) > 1 and is_number(node.args[1]):
                found.append((function.name, node.lineno))
            if (
                isinstance(node, ast.BoolOp)
                and isinstance(node.op, ast.Or)
                and any(reads_score(v) for v in node.values[:-1])
                and is_number(node.values[-1])
            ):
                found.append((function.name, node.lineno))
    return found


def test_no_tool_puts_a_number_in_place_of_a_missing_score():
    package = pathlib.Path(server.__file__).parent
    found = [
        f"{path.name}:{line} in {name}"
        for path in sorted(package.glob("*.py"))
        for name, line in number_for_a_missing_score(path.read_text(encoding="utf-8"))
        if name not in RATING_AVERAGE
    ]
    assert found == []


@pytest.mark.parametrize(
    "line",
    [
        "f\"Score: {trust.get('score', 0)}/100\"",
        'data.get("trust_score", 0.0)',
        'data.get("trust_score") or 0',
    ],
)
def test_the_guard_finds_a_number_for_a_missing_score(line):
    assert number_for_a_missing_score(f"def tool(trust, data):\n    return {line}\n") == [
        ("tool", 2)
    ]


@pytest.mark.parametrize(
    "line",
    [
        'data.get("score")',
        'data.get("trust_score", "N/A")',
        'data.get("total_ratings", 0)',
    ],
)
def test_the_guard_leaves_other_reads_alone(line):
    assert number_for_a_missing_score(f"def tool(data):\n    return {line}\n") == []
