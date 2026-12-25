"""Next-step hints in the tool texts and outputs (ops ADOPT-6-NUDGE).

Two hints, each with a trigger test and a silence test:

- verify and trust score repeat the API's watch hint (`X-MolTrust-Hint: watch`)
  and say nothing when the header is absent;
- the MoltGuard read tools send a configured API key (one of the identities
  MoltGuard's free tier accepts), send no key header when none is configured,
  and turn a 402 with a `freeTier` block into the calls left and the way to
  prove an identity.
"""

import httpx
import pytest
from unittest.mock import AsyncMock, MagicMock

from moltrust_mcp_server.server import (
    WATCH_DOCS_URL,
    MolTrustClient,
    mcp,
)

from .conftest import refusal

DID = "did:moltrust:a1b2c3d4e5f60718"
WALLET = "0x1234567890abcdef1234567890abcdef12345678"


@pytest.fixture
def mock_client():
    http = AsyncMock(spec=httpx.AsyncClient)
    return MolTrustClient(http=http, api_url="https://api.moltrust.ch")


def response(status_code, json_data, headers=None):
    return httpx.Response(
        status_code=status_code,
        json=json_data,
        headers=headers or {},
        request=httpx.Request("GET", "https://api.moltrust.ch/test"),
    )


def ctx_for(client, api_key="mt_test_key"):
    ctx = MagicMock()
    ctx.request_context.lifespan_context = client
    req = MagicMock()
    req.query_params = {}
    req.headers = {"x-api-key": api_key} if api_key else {}
    ctx.request_context.request = req
    return ctx


def tool(name):
    return mcp._tool_manager._tools[name]


VERIFIED = {"did": DID, "verified": True, "withheld": False}
SCORE = {
    "did": DID,
    "trust_score": 61.0,
    "grade": "B",
    "withheld": False,
    "endorser_count": 4,
    "breakdown": {"computation_method": "phase2"},
}


class TestToolTexts:
    def test_verify_and_score_name_the_subscription(self):
        for name in ("moltrust_verify", "mt_get_trust_score"):
            text = tool(name).description
            assert "/caep/subscriptions" in text, name
            assert WATCH_DOCS_URL in text, name

    def test_moltguard_read_tools_name_the_free_tier(self):
        for name in (
            "moltguard_score",
            "moltguard_detail",
            "moltguard_sybil",
            "moltguard_market",
        ):
            assert "10 calls per identity" in tool(name).description, name


class TestWatchHint:
    @pytest.mark.asyncio
    async def test_verify_repeats_the_hint(self, mock_client):
        mock_client.http.get = AsyncMock(
            side_effect=[
                response(200, VERIFIED, {"X-MolTrust-Hint": "watch"}),
                response(404, {}),
            ]
        )
        out = await tool("moltrust_verify").fn(did=DID, ctx=ctx_for(mock_client))
        assert "Verified: Yes" in out
        assert "/caep/subscriptions" in out

    @pytest.mark.asyncio
    async def test_verify_is_silent_without_the_header(self, mock_client):
        mock_client.http.get = AsyncMock(
            side_effect=[response(200, VERIFIED), response(404, {})]
        )
        out = await tool("moltrust_verify").fn(did=DID, ctx=ctx_for(mock_client))
        assert "Verified: Yes" in out
        assert "caep" not in out
        assert "Hint" not in out

    @pytest.mark.asyncio
    async def test_score_repeats_the_hint(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=response(200, SCORE, {"X-MolTrust-Hint": "watch"})
        )
        out = await tool("mt_get_trust_score").fn(did=DID, ctx=ctx_for(mock_client))
        assert "Score: 61.0" in out
        assert "/caep/subscriptions" in out

    @pytest.mark.asyncio
    async def test_score_is_silent_without_the_header(self, mock_client):
        mock_client.http.get = AsyncMock(return_value=response(200, SCORE))
        out = await tool("mt_get_trust_score").fn(did=DID, ctx=ctx_for(mock_client))
        assert "Score: 61.0" in out
        assert "Hint" not in out

    @pytest.mark.asyncio
    async def test_an_unrelated_hint_value_is_ignored(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=response(200, SCORE, {"X-MolTrust-Hint": "watchlist"})
        )
        out = await tool("mt_get_trust_score").fn(did=DID, ctx=ctx_for(mock_client))
        assert "Hint" not in out


FREE_402 = {
    "error": "payment_required",
    "freeTier": {
        "remaining_free": 0,
        "reset_at": "2027-01-01T00:00:00.000Z",
        "attestation_url": "https://api.moltrust.ch/skill/trust-score/{did}",
        "status": "anonymous",
        "monthly_free_calls": 10,
        "how": "Each identity gets 10 free calls per calendar month (UTC).",
    },
}


class TestFreeTier:
    @pytest.mark.asyncio
    async def test_a_configured_key_is_sent(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=response(200, {"score": 50, "wallet": WALLET})
        )
        await tool("moltguard_score").fn(address=WALLET, ctx=ctx_for(mock_client))
        _, kwargs = mock_client.http.get.call_args
        assert kwargs["headers"] == {"X-API-Key": "mt_test_key"}

    @pytest.mark.asyncio
    async def test_no_key_no_header(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=response(200, {"score": 50, "wallet": WALLET})
        )
        await tool("moltguard_score").fn(
            address=WALLET, ctx=ctx_for(mock_client, api_key=None)
        )
        _, kwargs = mock_client.http.get.call_args
        assert kwargs["headers"] == {}

    @pytest.mark.asyncio
    async def test_402_names_the_free_tier(self, mock_client):
        mock_client.http.get = AsyncMock(return_value=response(402, FREE_402))
        out = await refusal(tool("moltguard_sybil").fn(address=WALLET, ctx=ctx_for(mock_client)))
        assert "Free calls left this month: 0" in out
        assert "10 free calls" in out
        assert "Attestation (free)" in out

    @pytest.mark.asyncio
    async def test_402_without_block_stays_raw(self, mock_client):
        mock_client.http.get = AsyncMock(return_value=response(402, {"x": 1}))
        out = await refusal(tool("moltguard_market").fn(
            market_id="123", ctx=ctx_for(mock_client)
        ))
        assert out.startswith("Error 402")

    @pytest.mark.asyncio
    async def test_other_errors_unchanged(self, mock_client):
        mock_client.http.get = AsyncMock(return_value=response(400, {}))
        out = await refusal(tool("moltguard_detail").fn(address=WALLET, ctx=ctx_for(mock_client)))
        assert out.startswith("Error 400")
