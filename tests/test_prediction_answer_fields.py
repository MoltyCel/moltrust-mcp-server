"""Invariant: a prediction tool prints only what the route answers.

MoltGuard dropped `wins`, `losses` and the win-rate part of the score on
2026-11-11, because nothing on the server knows how a market ended. The tools
kept reading them with a default of 0 and told every caller "Record: 0W / 0L".

The answers below carry every field that moltguard `src/routes/prediction.ts`
returns at 46368974 (2026-12-23), with invented values. `Answer` records each
key a tool asks for; a key the answer does not have fails the test, whether or
not the tool has a default for it. When the route changes, change the answers.
"""

import re
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from moltrust_mcp_server.server import MolTrustClient, mcp

ADDRESS = "0x" + "ab" * 20
DID = "did:moltrust:a1b2c3d4e5f60718"
BREAKDOWN = {"roi": 36, "volume": 82, "sampleSize": 94, "recency": 100}
TOTALS = {"predictionScore": 72, "totalBets": 47, "totalVolume": 12450.5}

WALLET = {
    "address": ADDRESS,
    "platform": "polymarket",
    "linked_did": DID,
    **TOTALS,
    "netPnl": 1120.25,
    "scoreBreakdown": BREAKDOWN,
    "lastSynced": "2026-10-24T04:00:24.014Z",
    "recentEvents": [
        {
            "marketId": "0x" + "12" * 32,
            "position": "BUY",
            "amountIn": 4.5,
            "timestamp": "2026-10-20T10:00:00.000Z",
        }
    ],
}
LINK = {
    "address": ADDRESS,
    "platform": "polymarket",
    "linked_did": DID,
    **TOTALS,
    "netPnl": 1120.25,
    "scoreBreakdown": BREAKDOWN,
    "synced": True,
}
LEADERBOARD = {
    "entries": [
        {
            "rank": 1,
            "address": ADDRESS,
            "did": DID,
            **TOTALS,
            "netPnl": 1120.25,
            "scoreBreakdown": BREAKDOWN,
        }
    ],
    "total": 1,
}
# Every tool asks for `error` first; the 200 answers do not carry it.
ALWAYS_ASKED = {"error"}

CASES = [
    ("mt_prediction_link", LINK, {"address": ADDRESS}),
    ("mt_prediction_wallet", WALLET, {"address": ADDRESS}),
    ("mt_prediction_leaderboard", LEADERBOARD, {}),
]


class Answer(dict):
    """A dict that notes each key it was asked for and does not have."""

    def __init__(self, data: dict, missing: set):
        super().__init__({k: _wrap(v, missing) for k, v in data.items()})
        self.missing = missing

    def _note(self, key):
        if not dict.__contains__(self, key):
            self.missing.add(key)

    def get(self, key, default=None):
        self._note(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self._note(key)
        return super().__getitem__(key)


def _wrap(value, missing):
    if isinstance(value, dict):
        return Answer(value, missing)
    if isinstance(value, list):
        return [_wrap(v, missing) for v in value]
    return value


async def _call(tool: str, answer: dict, args: dict) -> "tuple[str, set]":
    missing: set = set()
    response = MagicMock(status_code=200)
    response.json.return_value = Answer(answer, missing)
    http = AsyncMock(spec=httpx.AsyncClient)
    http.get = AsyncMock(return_value=response)
    http.post = AsyncMock(return_value=response)
    ctx = MagicMock()
    ctx.request_context.lifespan_context = MolTrustClient(
        http=http, api_url="https://api.moltrust.ch"
    )
    ctx.request_context.request = MagicMock(query_params={}, headers={})
    text = await mcp._tool_manager._tools[tool].fn(ctx=ctx, **args)
    return text, missing - ALWAYS_ASKED


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,answer,args", CASES, ids=[c[0] for c in CASES])
async def test_every_field_a_tool_reads_is_in_the_answer(tool, answer, args):
    _, missing = await _call(tool, answer, args)
    assert missing == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,answer,args", CASES, ids=[c[0] for c in CASES])
async def test_no_win_loss_record_in_the_output(tool, answer, args):
    text, _ = await _call(tool, answer, args)
    assert not re.search(r"\d+W\s*/\s*\d+L|Record:|WinRate", text), text
    assert "72" in text  # the score is there, so the tool did print the answer


@pytest.mark.parametrize("tool", [c[0] for c in CASES])
def test_no_win_rate_in_the_description(tool):
    description = mcp._tool_manager._tools[tool].description
    assert not re.search(r"win[ /-]?(rate|loss)", description, re.I), description


@pytest.mark.asyncio
async def test_a_stored_win_rate_is_not_printed():
    """Wallets last synced before 2026-11-11 still carry the old component."""
    old = {**WALLET, "scoreBreakdown": {**BREAKDOWN, "winRate": 40}}
    text, _ = await _call("mt_prediction_wallet", old, {"address": ADDRESS})
    assert "WinRate" not in text and "ROI=36" in text


@pytest.mark.asyncio
async def test_an_event_without_market_id_is_printed():
    event = {"marketId": "", "position": None, "amountIn": None, "timestamp": None}
    text, _ = await _call(
        "mt_prediction_wallet",
        {**WALLET, "recentEvents": [event]},
        {"address": ADDRESS},
    )
    assert "  ? | ?" in text


def test_the_recorder_notes_a_missing_key():
    missing: set = set()
    answer = Answer({"a": [{"b": 1}]}, missing)
    assert answer["a"][0].get("b") == 1 and missing == set()
    answer["a"][0].get("wins", 0)
    assert missing == {"wins"}
