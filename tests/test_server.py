"""Tests for moltrust-mcp-server."""

import json
import re
import pytest
import httpx
from unittest.mock import AsyncMock, MagicMock

from moltrust_mcp_server.server import (
    mcp,
    HolderProof,
    MolTrustClient,
)


@pytest.fixture
def mock_client():
    http = AsyncMock(spec=httpx.AsyncClient)
    return MolTrustClient(
        http=http,
        api_url="https://api.moltrust.ch",
    )


def make_response(status_code: int, json_data: dict) -> httpx.Response:
    return httpx.Response(
        status_code=status_code,
        json=json_data,
        request=httpx.Request("GET", "https://api.moltrust.ch/test"),
    )


def make_ctx(client: MolTrustClient, api_key: "str | None" = "mt_test_key"):
    """Build a per-request ctx. The api_key is resolved request-scoped from the
    X-API-Key header (mirrors the HTTP transport), NOT from the shared client.
    api_key=None simulates a request with no key.

    Query parameters are left empty on purpose: a key in the query string ends
    up in every access log along the way, so the server no longer reads one.
    """
    ctx = MagicMock()
    ctx.request_context.lifespan_context = client
    req = MagicMock()
    req.query_params = {}
    req.headers = {"x-api-key": api_key} if api_key else {}
    ctx.request_context.request = req
    return ctx


class TestMoltrustRegister:
    @pytest.mark.asyncio
    async def test_register_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "did": "did:moltrust:abc123def4567890",
                    "display_name": "test-agent",
                    "status": "registered",
                    "base_anchor": {
                        "tx_hash": "0xabc",
                        "explorer": "https://basescan.org/tx/0xabc",
                    },
                    "credential": {
                        "type": ["VerifiableCredential", "AgentTrustCredential"],
                        "issuer": "did:web:api.moltrust.ch",
                        "expirationDate": "2027-01-01T00:00:00Z",
                    },
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_register"].fn(
            display_name="test-agent",
            platform="openai",
            ctx=ctx,
        )

        assert "did:moltrust:abc123def4567890" in result
        assert "registered" in result.lower()
        mock_client.http.post.assert_called_once()

    @pytest.mark.asyncio
    async def test_register_no_api_key(self, mock_client):
        ctx = make_ctx(mock_client, api_key=None)
        result = await mcp._tool_manager._tools["moltrust_register"].fn(
            display_name="test",
            platform="test",
            ctx=ctx,
        )
        assert "No MolTrust API key" in result

    @pytest.mark.asyncio
    async def test_register_duplicate(self, mock_client):
        mock_client.http.post = AsyncMock(return_value=make_response(409, {}))
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_register"].fn(
            display_name="dup-agent",
            platform="test",
            ctx=ctx,
        )
        assert "Duplicate" in result


class TestMoltrustReputation:
    @pytest.mark.asyncio
    async def test_reputation_with_ratings(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "did": "did:moltrust:abc123def4567890",
                    "score": 4.5,
                    "total_ratings": 12,
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_reputation"].fn(
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "4.5" in result
        assert "12" in result

    @pytest.mark.asyncio
    async def test_reputation_no_ratings(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "did": "did:moltrust:abc123def4567890",
                    "score": 0,
                    "total_ratings": 0,
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_reputation"].fn(
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "No ratings" in result


class TestMoltrustRate:
    @pytest.mark.asyncio
    async def test_rate_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "status": "rated",
                    "from": "did:moltrust:aaaaaaaaaaaaaaaa",
                    "to": "did:moltrust:bbbbbbbbbbbbbbbb",
                    "score": 4,
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_rate"].fn(
            from_did="did:moltrust:aaaaaaaaaaaaaaaa",
            to_did="did:moltrust:bbbbbbbbbbbbbbbb",
            score=4,
            ctx=ctx,
        )
        assert "submitted" in result.lower()
        assert "4" in result

    @pytest.mark.asyncio
    async def test_rate_invalid_score(self, mock_client):
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_rate"].fn(
            from_did="did:moltrust:aaaaaaaaaaaaaaaa",
            to_did="did:moltrust:bbbbbbbbbbbbbbbb",
            score=6,
            ctx=ctx,
        )
        assert "between 1 and 5" in result


class TestMoltrustCredential:
    @pytest.mark.asyncio
    async def test_issue_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "type": ["VerifiableCredential", "AgentTrustCredential"],
                    "issuer": "did:web:api.moltrust.ch",
                    "issuanceDate": "2026-01-01T00:00:00Z",
                    "expirationDate": "2027-01-01T00:00:00Z",
                    "credentialSubject": {
                        "id": "did:moltrust:abc123def4567890",
                        "reputation": {"score": 4.0, "total_ratings": 5},
                    },
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_credential"].fn(
            action="issue",
            subject_did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "issued" in result.lower()
        assert "did:web:api.moltrust.ch" in result

    @pytest.mark.asyncio
    async def test_verify_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "valid": True,
                    "issuer": "did:web:api.moltrust.ch",
                    "subject": "did:moltrust:abc123def4567890",
                    "credential_type": "AgentTrustCredential",
                    "expired": False,
                },
            )
        )

        cred_json = json.dumps({"type": "VerifiableCredential"})
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_credential"].fn(
            action="verify",
            credential=cred_json,
            ctx=ctx,
        )
        assert "Yes" in result
        assert "did:web:api.moltrust.ch" in result

    @pytest.mark.asyncio
    async def test_invalid_action(self, mock_client):
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_credential"].fn(
            action="delete",
            ctx=ctx,
        )
        assert "issue" in result and "verify" in result


class TestMoltrustDepositInfo:
    @pytest.mark.asyncio
    async def test_deposit_info_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "wallet": "0xWALLET",
                    "network": "Base",
                    "token": "USDC",
                    "token_contract": "0xCONTRACT",
                    "rate": "1 USDC = 100 credits",
                    "min_confirmations": 12,
                    "instructions": ["Step 1: Send USDC", "Step 2: Claim"],
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_deposit_info"].fn(
            ctx=ctx,
        )
        assert "0xWALLET" in result
        assert "Base" in result
        assert "USDC" in result
        assert "Step 1" in result

    @pytest.mark.asyncio
    async def test_deposit_info_missing_fields(self, mock_client):
        mock_client.http.get = AsyncMock(return_value=make_response(200, {}))

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_deposit_info"].fn(
            ctx=ctx,
        )
        assert "?" in result

    @pytest.mark.asyncio
    async def test_deposit_info_error(self, mock_client):
        mock_client.http.get = AsyncMock(return_value=make_response(500, {}))

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_deposit_info"].fn(
            ctx=ctx,
        )
        assert "Error 500" in result


class TestMoltrustClaimDeposit:
    @pytest.mark.asyncio
    async def test_claim_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "tx_hash": "0x" + "a1" * 32,
                    "from_address": "0xSENDER",
                    "usdc_amount": "10.0",
                    "credits_granted": 1000,
                    "new_balance": 1100,
                    "rate": "1 USDC = 100 credits",
                    "basescan_url": "https://basescan.org/tx/0x...",
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_claim_deposit"].fn(
            tx_hash="0x" + "a1" * 32,
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "Deposit successful" in result
        assert "1000" in result

    @pytest.mark.asyncio
    async def test_claim_no_api_key(self, mock_client):
        ctx = make_ctx(mock_client, api_key=None)
        result = await mcp._tool_manager._tools["moltrust_claim_deposit"].fn(
            tx_hash="0x" + "a1" * 32,
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "No MolTrust API key" in result

    @pytest.mark.asyncio
    async def test_claim_invalid_tx_hash_no_prefix(self, mock_client):
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_claim_deposit"].fn(
            tx_hash="a1" * 32,
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "0x-prefixed" in result

    @pytest.mark.asyncio
    async def test_claim_invalid_tx_hash_too_short(self, mock_client):
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_claim_deposit"].fn(
            tx_hash="0xabc",
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "0x-prefixed" in result

    @pytest.mark.asyncio
    async def test_claim_duplicate(self, mock_client):
        mock_client.http.post = AsyncMock(return_value=make_response(409, {}))

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_claim_deposit"].fn(
            tx_hash="0x" + "a1" * 32,
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "already been claimed" in result

    @pytest.mark.asyncio
    async def test_claim_forbidden(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                403,
                {
                    "detail": "API key does not own this DID",
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_claim_deposit"].fn(
            tx_hash="0x" + "a1" * 32,
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "Forbidden" in result


class TestMoltrustStats:
    @pytest.mark.asyncio
    async def test_stats_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "total_agents": 42,
                    "credentials_issued": 100,
                    "total_ratings": 250,
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_stats"].fn(
            ctx=ctx,
        )
        assert "42" in result
        assert "100" in result
        assert "Total Agents" in result

    @pytest.mark.asyncio
    async def test_stats_error(self, mock_client):
        mock_client.http.get = AsyncMock(return_value=make_response(503, {}))

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_stats"].fn(
            ctx=ctx,
        )
        assert "Error 503" in result


class TestMoltrustDepositHistory:
    @pytest.mark.asyncio
    async def test_history_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "wallet": "0xWALLET",
                    "network": "Base",
                    "deposits": [
                        {
                            "usdc_amount": "10.0",
                            "credits_granted": 1000,
                            "claimed_at": "2026-01-15T12:00:00Z",
                            "basescan_url": "https://basescan.org/tx/0x...",
                        },
                    ],
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_deposit_history"].fn(
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "10.0" in result
        assert "1000" in result
        assert "0xWALLET" in result

    @pytest.mark.asyncio
    async def test_history_empty(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "deposits": [],
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_deposit_history"].fn(
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "No USDC deposits" in result

    @pytest.mark.asyncio
    async def test_history_no_api_key(self, mock_client):
        ctx = make_ctx(mock_client, api_key=None)
        result = await mcp._tool_manager._tools["moltrust_deposit_history"].fn(
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "No MolTrust API key" in result

    @pytest.mark.asyncio
    async def test_history_forbidden(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                403,
                {
                    "detail": "API key does not own this DID",
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_deposit_history"].fn(
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "Forbidden" in result


class TestMoltguardScore:
    @pytest.mark.asyncio
    async def test_score_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "score": 75,
                    "wallet": "0x1234567890abcdef1234567890abcdef12345678",
                    "breakdown": {"txCount": 20, "walletAge": 15, "usdcBalance": 10},
                    "_meta": {"dataSource": "blockscout"},
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltguard_score"].fn(
            address="0x1234567890abcdef1234567890abcdef12345678",
            ctx=ctx,
        )
        assert "75" in result
        assert "txCount" in result

    @pytest.mark.asyncio
    async def test_score_error(self, mock_client):
        mock_client.http.get = AsyncMock(return_value=make_response(400, {}))
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltguard_score"].fn(
            address="invalid",
            ctx=ctx,
        )
        assert "Error 400" in result


class TestMoltguardSybil:
    @pytest.mark.asyncio
    async def test_sybil_clean(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "sybilScore": 15,
                    "confidence": "high",
                    "wallet": "0xabc",
                    "recommendation": "low_risk",
                    "indicators": {
                        "walletAgeDays": 200,
                        "txCount": 50,
                        "uniqueCounterparties": 30,
                        "hasUsdcBalance": True,
                        "patternMatch": [],
                    },
                    "cluster": {"detected": False},
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltguard_sybil"].fn(
            address="0xabc",
            ctx=ctx,
        )
        assert "15" in result
        assert "low_risk" in result

    @pytest.mark.asyncio
    async def test_sybil_cluster_detected(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "sybilScore": 85,
                    "confidence": "high",
                    "wallet": "0xabc",
                    "recommendation": "high_risk",
                    "indicators": {
                        "walletAgeDays": 2,
                        "txCount": 3,
                        "uniqueCounterparties": 1,
                        "hasUsdcBalance": False,
                        "patternMatch": ["bulk_funded"],
                    },
                    "cluster": {
                        "detected": True,
                        "estimatedSize": 50,
                        "fundingSource": "0xfunder",
                        "fundingAmountEth": "0.01",
                        "siblingWallets": 49,
                    },
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltguard_sybil"].fn(
            address="0xabc",
            ctx=ctx,
        )
        assert "Cluster DETECTED" in result
        assert "50" in result


class TestMoltguardMarket:
    @pytest.mark.asyncio
    async def test_market_check(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "anomalyScore": 42,
                    "marketId": "market123",
                    "marketQuestion": "Will X happen?",
                    "assessment": "moderate_concern",
                    "signals": {
                        "volumeSpike": True,
                        "volumeChange24h": 150000,
                        "priceVolumeDiv": False,
                    },
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltguard_market"].fn(
            market_id="market123",
            ctx=ctx,
        )
        assert "42" in result
        assert "Will X happen?" in result


class TestMoltguardFeed:
    @pytest.mark.asyncio
    async def test_feed_with_anomalies(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "totalScanned": 20,
                    "markets": [
                        {
                            "anomalyScore": 65,
                            "marketId": "m1",
                            "marketQuestion": "Test market?",
                        },
                    ],
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltguard_feed"].fn(ctx=ctx)
        assert "20" in result
        assert "65" in result

    @pytest.mark.asyncio
    async def test_feed_no_anomalies(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "totalScanned": 20,
                    "markets": [],
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltguard_feed"].fn(ctx=ctx)
        assert "No anomalies" in result


class TestMoltguardCredentials:
    @pytest.mark.asyncio
    async def test_credential_issue(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "type": ["VerifiableCredential", "AgentTrustCredential"],
                    "credentialSubject": {"id": "0xabc"},
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltguard_credential_issue"].fn(
            address="0xabc",
            ctx=ctx,
        )
        assert "AgentTrustCredential" in result

    @pytest.mark.asyncio
    async def test_credential_verify_valid(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "valid": True,
                    "payload": {"type": "AgentTrustCredential"},
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltguard_credential_verify"].fn(
            jws="eyJhbGciOiJFZERTQSJ9.payload.sig",
            ctx=ctx,
        )
        assert "VALID" in result

    @pytest.mark.asyncio
    async def test_credential_verify_invalid(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "valid": False,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltguard_credential_verify"].fn(
            jws="bad.jws.token",
            ctx=ctx,
        )
        assert "INVALID" in result


class TestMtShopping:
    @pytest.mark.asyncio
    async def test_shopping_info(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "service": "MT Shopping",
                    "version": "1.0.0",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_shopping_info"].fn(ctx=ctx)
        assert "MT Shopping" in result

    @pytest.mark.asyncio
    async def test_shopping_verify(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "result": "approved",
                    "receiptId": "rcpt_123",
                    "guardScore": 85,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_shopping_verify"].fn(
            credential_jws="eyJ.test.jws",
            transaction_amount=99.99,
            transaction_currency="USDC",
            merchant_id="merchant_1",
            item_description="Widget",
            ctx=ctx,
        )
        assert "approved" in result
        assert "85" in result

    @pytest.mark.asyncio
    async def test_shopping_issue_vc(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "jws": "eyJhbGciOiJFZERTQSJ9." + "a" * 200,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_shopping_issue_vc"].fn(
            agent_did="did:moltrust:agent1",
            human_did="did:moltrust:human1",
            spend_limit=500.0,
            currency="USDC",
            categories="electronics,books",
            ctx=ctx,
        )
        assert "issued" in result.lower()
        assert "500" in result


class TestMtTravel:
    @pytest.mark.asyncio
    async def test_travel_info(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "service": "MT Travel",
                    "segments": ["hotel", "flight"],
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_travel_info"].fn(ctx=ctx)
        assert "MT Travel" in result

    @pytest.mark.asyncio
    async def test_travel_verify(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "result": "approved",
                    "guardScore": 90,
                    "receiptId": "rcpt_travel_1",
                    "tripId": "trip_abc",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_travel_verify"].fn(
            agent_did="did:base:0xagent",
            vc_json='{"type":"TravelAgentCredential"}',
            merchant="hilton.com",
            segment="hotel",
            amount=350.0,
            currency="USDC",
            ctx=ctx,
        )
        assert "approved" in result
        assert "trip_abc" in result

    @pytest.mark.asyncio
    async def test_travel_issue_vc(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "jws": "eyJhbGciOiJFZERTQSJ9." + "b" * 200,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_travel_issue_vc"].fn(
            agent_did="did:base:0xagent",
            principal_did="did:base:acme",
            segments="hotel,flight",
            spend_limit=2000.0,
            currency="USDC",
            ctx=ctx,
        )
        assert "TravelAgentCredential issued" in result
        assert "2000" in result


class TestMtSkill:
    @pytest.mark.asyncio
    async def test_skill_audit_pass(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "skillName": "web-search",
                    "skillVersion": "1.0.0",
                    "skillHash": "sha256:abc123",
                    "repositoryUrl": "https://github.com/example/skill",
                    "passed": True,
                    "audit": {"score": 95, "findings": []},
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_skill_audit"].fn(
            github_url="https://github.com/example/skill",
            ctx=ctx,
        )
        assert "95" in result
        assert "PASS" in result

    @pytest.mark.asyncio
    async def test_skill_audit_fail(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "skillName": "bad-skill",
                    "skillVersion": "0.1.0",
                    "skillHash": "sha256:bad123",
                    "repositoryUrl": "https://github.com/evil/skill",
                    "passed": False,
                    "audit": {
                        "score": 30,
                        "findings": [
                            {
                                "severity": "critical",
                                "category": "prompt_injection",
                                "description": "Contains injection",
                                "deduction": 40,
                            },
                            {
                                "severity": "critical",
                                "category": "exfiltration",
                                "description": "Data leak pattern",
                                "deduction": 30,
                            },
                        ],
                    },
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_skill_audit"].fn(
            github_url="https://github.com/evil/skill",
            ctx=ctx,
        )
        assert "FAIL" in result
        assert "prompt_injection" in result

    @pytest.mark.asyncio
    async def test_skill_verify_found(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "verified": True,
                    "credential": {
                        "issuanceDate": "2026-03-06",
                        "expirationDate": "2026-06-04",
                        "credentialSubject": {
                            "id": "did:base:0xauthor",
                            "skillName": "web-search",
                            "skillVersion": "1.0.0",
                            "audit": {"score": 95},
                            "anchorTx": "0xabc",
                        },
                    },
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_skill_verify"].fn(
            skill_hash="sha256:abc123",
            ctx=ctx,
        )
        assert "VERIFIED" in result
        assert "web-search" in result

    @pytest.mark.asyncio
    async def test_skill_verify_not_found(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "verified": False,
                    "message": "No credential found for this hash",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_skill_verify"].fn(
            skill_hash="sha256:unknown",
            ctx=ctx,
        )
        assert "NOT VERIFIED" in result

    @pytest.mark.asyncio
    async def test_skill_issue_vc_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "expirationDate": "2026-06-04",
                    "credentialSubject": {
                        "id": "did:base:0xauthor",
                        "skillName": "web-search",
                        "skillVersion": "1.0.0",
                        "skillHash": "sha256:abc123",
                        "audit": {"score": 95},
                        "anchorTx": "0xabc",
                    },
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_skill_issue_vc"].fn(
            author_did="did:base:0xauthor",
            repository_url="https://github.com/example/skill",
            ctx=ctx,
        )
        assert "VerifiedSkillCredential issued" in result
        assert "web-search" in result


class TestMoltrustErc8004:
    @pytest.mark.asyncio
    async def test_card_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "type": "https://eips.ethereum.org/EIPS/eip-8004#registration-v1",
                    "name": "TestAgent",
                    "description": "AI agent on MolTrust.",
                    "active": True,
                    "services": [
                        {"name": "DID", "endpoint": "did:moltrust:abc123def4567890"},
                        {
                            "name": "web",
                            "endpoint": "https://api.moltrust.ch/identity/resolve/did:moltrust:abc123def4567890",
                        },
                    ],
                    "registrations": [
                        {
                            "agentId": 42,
                            "agentRegistry": "eip155:8453:0x8004A169FB4a3325136EB29fA0ceB6D2e539a432",
                        },
                    ],
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_erc8004"].fn(
            action="card",
            did="did:moltrust:abc123def4567890",
            ctx=ctx,
        )
        assert "TestAgent" in result
        assert "agentId 42" in result
        assert "DID" in result

    @pytest.mark.asyncio
    async def test_card_not_found(self, mock_client):
        mock_client.http.get = AsyncMock(return_value=make_response(404, {}))
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_erc8004"].fn(
            action="card",
            did="did:moltrust:0000000000000000",
            ctx=ctx,
        )
        assert "not found" in result.lower()

    @pytest.mark.asyncio
    async def test_card_missing_did(self, mock_client):
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_erc8004"].fn(
            action="card",
            ctx=ctx,
        )
        assert "did is required" in result.lower()

    @pytest.mark.asyncio
    async def test_resolve_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "agent_id": 21023,
                    "chain": "base",
                    "chain_id": 8453,
                    "owner": "0x380238347e58435f40B4da1F1A045A271D5838F5",
                    "agent_wallet": "0x380238347e58435f40B4da1F1A045A271D5838F5",
                    "agent_uri": "https://api.moltrust.ch/agents/did:web:api.moltrust.ch/erc8004",
                    "moltrust_did": "did:moltrust:abc123def4567890",
                    "moltrust_profile": "https://api.moltrust.ch/identity/resolve/did:moltrust:abc123def4567890",
                    "onchain_reputation": {
                        "agent_id": 21023,
                        "count": 0,
                        "summary_value": 0,
                        "decimals": 0,
                        "clients": 0,
                    },
                },
            )
        )

        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_erc8004"].fn(
            action="resolve",
            agent_id=21023,
            ctx=ctx,
        )
        assert "21023" in result
        assert "base" in result
        assert "did:moltrust:abc123def4567890" in result
        assert "No feedback" in result

    @pytest.mark.asyncio
    async def test_resolve_not_found(self, mock_client):
        mock_client.http.get = AsyncMock(return_value=make_response(404, {}))
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_erc8004"].fn(
            action="resolve",
            agent_id=99999,
            ctx=ctx,
        )
        assert "not found" in result.lower()

    @pytest.mark.asyncio
    async def test_resolve_invalid_id(self, mock_client):
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_erc8004"].fn(
            action="resolve",
            agent_id=0,
            ctx=ctx,
        )
        assert "agent_id" in result.lower()

    @pytest.mark.asyncio
    async def test_invalid_action(self, mock_client):
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["moltrust_erc8004"].fn(
            action="foo",
            ctx=ctx,
        )
        assert "card" in result and "resolve" in result


class TestMtPrediction:
    @pytest.mark.asyncio
    async def test_prediction_link_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "address": "0x1234567890abcdef1234567890abcdef12345678",
                    "platform": "polymarket",
                    "predictionScore": 72,
                    "totalBets": 48,
                    "totalVolume": 25430.50,
                    "netPnl": 3210.75,
                    "synced": True,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_prediction_link"].fn(
            address="0x1234567890abcdef1234567890abcdef12345678",
            ctx=ctx,
        )
        assert "Wallet linked" in result
        assert "72/100" in result
        assert "Total Bets: 48" in result
        assert "25,430.50" in result
        assert "Synced: Yes" in result

    @pytest.mark.asyncio
    async def test_prediction_link_invalid_address(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                400,
                {
                    "error": "Invalid wallet address",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_prediction_link"].fn(
            address="not-an-address",
            ctx=ctx,
        )
        assert "Error 400" in result

    @pytest.mark.asyncio
    async def test_prediction_link_sync_failed(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "address": "0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
                    "platform": "polymarket",
                    "predictionScore": 0,
                    "totalBets": 0,
                    "synced": False,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_prediction_link"].fn(
            address="0xdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
            ctx=ctx,
        )
        assert "0/100" in result
        assert "No (no Polymarket data found)" in result

    @pytest.mark.asyncio
    async def test_prediction_wallet_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "address": "0x1234567890abcdef1234567890abcdef12345678",
                    "platform": "polymarket",
                    "predictionScore": 85,
                    "scoreBreakdown": {
                        "roi": 75,
                        "volume": 80,
                        "sampleSize": 95,
                        "recency": 100,
                    },
                    "totalBets": 50,
                    "totalVolume": 102500.00,
                    "netPnl": 18200.50,
                    "linked_did": "did:moltrust:abc123def4567890",
                    "lastSynced": "2026-03-06T12:00:00Z",
                    "recentEvents": [
                        {
                            "marketId": "0x" + "12" * 32,
                            "position": "YES",
                            "amountIn": 500.0,
                        },
                        {
                            "marketId": "0x" + "34" * 32,
                            "position": "NO",
                            "amountIn": 250.0,
                        },
                    ],
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_prediction_wallet"].fn(
            address="0x1234567890abcdef1234567890abcdef12345678",
            ctx=ctx,
        )
        assert "85/100" in result
        assert "ROI=75" in result
        assert "Total Bets: 50" in result
        assert "did:moltrust:abc123def4567890" in result
        assert "0x" + "12" * 32 + " | YES $500.00" in result

    @pytest.mark.asyncio
    async def test_prediction_wallet_not_found(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                404,
                {
                    "error": "Wallet not found",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_prediction_wallet"].fn(
            address="0x0000000000000000000000000000000000000000",
            ctx=ctx,
        )
        assert "Error 404" in result

    @pytest.mark.asyncio
    async def test_prediction_leaderboard_entries(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "entries": [
                        {
                            "rank": 1,
                            "address": "0xaaaa1111bbbb2222cccc3333dddd4444eeee5555",
                            "predictionScore": 95,
                            "totalVolume": 500000,
                            "netPnl": 80000,
                        },
                        {
                            "rank": 2,
                            "address": "0xbbbb2222cccc3333dddd4444eeee5555ffff6666",
                            "predictionScore": 88,
                            "totalVolume": 250000,
                            "netPnl": 42000,
                        },
                    ],
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_prediction_leaderboard"].fn(ctx=ctx)
        assert "#1" in result
        assert "#2" in result
        assert "Score:95" in result
        assert "top 2" in result

    @pytest.mark.asyncio
    async def test_prediction_leaderboard_empty(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "entries": [],
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_prediction_leaderboard"].fn(ctx=ctx)
        assert "No entries" in result

    @pytest.mark.asyncio
    async def test_prediction_leaderboard_limit(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "entries": [
                        {
                            "rank": 1,
                            "address": "0xaaaa1111bbbb2222cccc3333dddd4444eeee5555",
                            "predictionScore": 90,
                            "totalVolume": 300000,
                            "netPnl": 50000,
                        },
                    ],
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_prediction_leaderboard"].fn(
            limit=5,
            ctx=ctx,
        )
        assert "top 1" in result
        mock_client.http.get.assert_called_once()
        call_kwargs = mock_client.http.get.call_args
        assert call_kwargs[1]["params"]["limit"] == "5"

    @pytest.mark.asyncio
    async def test_prediction_link_with_did(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "address": "0xabcdef1234567890abcdef1234567890abcdef12",
                    "platform": "polymarket",
                    "predictionScore": 65,
                    "totalBets": 30,
                    "linked_did": "did:moltrust:a1b2c3d4e5f60718",
                    "synced": True,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_prediction_link"].fn(
            address="0xabcdef1234567890abcdef1234567890abcdef12",
            did="did:moltrust:a1b2c3d4e5f60718",
            wallet_signature="0x" + "1f" * 65,
            proof=HolderProof(nonce="5e" * 32, signatureB64url="c2ln"),
            ctx=ctx,
        )
        assert "did:moltrust:a1b2c3d4e5f60718" in result
        assert "65/100" in result
        call_kwargs = mock_client.http.post.call_args
        assert call_kwargs[1]["json"]["did"] == "did:moltrust:a1b2c3d4e5f60718"

    @pytest.mark.asyncio
    async def test_prediction_wallet_error(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                500,
                {
                    "error": "Internal server error",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_prediction_wallet"].fn(
            address="0x1234567890abcdef1234567890abcdef12345678",
            ctx=ctx,
        )
        assert "Error 500" in result


class TestMtSalesguard:
    @pytest.mark.asyncio
    async def test_salesguard_verify_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "product_id": "AIRMAX-90-WHITE-43",
                    "verified": True,
                    "risk_level": "LOW",
                    "brand": {
                        "name": "TestBrand",
                        "did": "did:web:api.moltrust.ch:brands:abc",
                        "domain": "testbrand.com",
                    },
                    "credential_hash": "sha256:abc123",
                    "base_anchor": "0xdef456",
                    "registered_at": "2026-03-12T00:00:00Z",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_salesguard_verify"].fn(
            product_id="AIRMAX-90-WHITE-43",
            ctx=ctx,
        )
        assert "Verified: True" in result
        assert "TestBrand" in result
        assert "LOW" in result
        assert "sha256:abc123" in result

    @pytest.mark.asyncio
    async def test_salesguard_verify_unknown_product(self, mock_client):
        """The answer of the route since moltguard#159, line by line.

        No record means that nobody registered the ID. The tool prints that and
        no risk level (ops FIX-SALESGUARD-TEXT-1223).
        """
        message = (
            "No provenance record found for this product ID. This does not say "
            "whether the product is genuine."
        )
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "product_id": "UNKNOWN-999",
                    "verified": False,
                    "status": "unknown",
                    "risk_level": None,
                    "message": message,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_salesguard_verify"].fn(
            product_id="UNKNOWN-999",
            ctx=ctx,
        )
        assert result.splitlines() == [
            "Product: UNKNOWN-999",
            "Verified: False",
            "Status: unknown",
            message,
        ]

    @pytest.mark.asyncio
    async def test_salesguard_verify_adds_no_risk_level(self, mock_client):
        """Without a level in the answer the tool makes none up."""
        mock_client.http.get = AsyncMock(
            return_value=make_response(200, {"product_id": "X", "verified": False})
        )
        result = await mcp._tool_manager._tools["mt_salesguard_verify"].fn(
            product_id="X", ctx=make_ctx(mock_client)
        )
        assert "risk" not in result.lower()

    @pytest.mark.asyncio
    async def test_salesguard_verify_unproven_brand(self, mock_client):
        """Control: a record of an unproven brand keeps its risk level."""
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "product_id": "SKU-1",
                    "verified": False,
                    "risk_level": "MEDIUM",
                    "message": "A provenance record exists.",
                },
            )
        )
        result = await mcp._tool_manager._tools["mt_salesguard_verify"].fn(
            product_id="SKU-1", ctx=make_ctx(mock_client)
        )
        assert "Risk Level: MEDIUM" in result
        assert "Status:" not in result

    @pytest.mark.asyncio
    async def test_salesguard_reseller_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "reseller_did": "did:web:sneakerstore.com",
                    "authorized": True,
                    "brand": {
                        "name": "TestBrand",
                        "did": "did:web:api.moltrust.ch:brands:abc",
                    },
                    "reseller_name": "SneakerStore EU",
                    "authorized_skus": ["AIRMAX-90-WHITE-43"],
                    "expires_at": "2027-01-01T00:00:00Z",
                    "expired": False,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_salesguard_reseller"].fn(
            reseller_did="did:web:sneakerstore.com",
            ctx=ctx,
        )
        assert "Authorized: True" in result
        assert "TestBrand" in result
        assert "AIRMAX-90-WHITE-43" in result

    @pytest.mark.asyncio
    async def test_salesguard_reseller_not_found(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "reseller_did": "did:web:unknown.com",
                    "authorized": False,
                    "message": "No authorization record found for this reseller.",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_salesguard_reseller"].fn(
            reseller_did="did:web:unknown.com",
            ctx=ctx,
        )
        assert "Authorized: False" in result
        assert "No authorization record" in result

    @pytest.mark.asyncio
    async def test_salesguard_register_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                201,
                {
                    "did": "did:web:api.moltrust.ch:brands:new-uuid",
                    "api_key": "sg_abc123def456",
                    "name": "NewBrand",
                    "domain": "newbrand.com",
                    "created_at": "2026-03-12T00:00:00Z",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_salesguard_register"].fn(
            name="NewBrand",
            domain="newbrand.com",
            ctx=ctx,
        )
        assert "Brand Registered" in result
        assert "did:web:api.moltrust.ch:brands:new-uuid" in result
        assert "sg_abc123def456" in result

    @pytest.mark.asyncio
    async def test_salesguard_register_error(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                400,
                {
                    "error": "missing_field",
                    "message": "name is required",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_salesguard_register"].fn(
            name="",
            domain="test.com",
            ctx=ctx,
        )
        assert "Bad request" in result


class TestMtFantasy:
    """Tests for MT Fantasy Sports tools."""

    @pytest.mark.asyncio
    async def test_fantasy_commit_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                201,
                {
                    "commitment_hash": "e6a4b34d31a30cd993bf87a3543530cfd030e012b71e7f1fa979e7c74311f0a0",
                    "timestamp_iso": "2026-03-16T13:36:39Z",
                    "tx_hash": "0xabc123",
                    "chain": "base",
                    "agent_did": "did:moltrust:a1b2c3d4e5f67890",
                    "contest_id": "dk-nfl-sun-main-2026w14",
                    "lineup_hash": "62249ad0d59e341283467c750b48937a297ea7d2a52c2b87bbc9920b18a3f8e9",
                    "status": "committed",
                    "verify_url": "https://api.moltrust.ch/sports/fantasy/lineups/verify/e6a4b34d",
                    "credential": {
                        "type": ["VerifiableCredential", "FantasyLineupCredential"],
                        "issuer": "did:web:api.moltrust.ch",
                        "credentialSubject": {
                            "id": "did:moltrust:a1b2c3d4e5f67890",
                            "lineupHash": "62249ad0",
                            "commitmentHash": "e6a4b34d",
                        },
                    },
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_fantasy_commit"].fn(
            agent_did="did:moltrust:a1b2c3d4e5f67890",
            contest_id="dk-nfl-sun-main-2026w14",
            platform="draftkings",
            sport="nfl",
            contest_start_iso="2026-11-29T13:00:00Z",
            lineup_json='{"QB": "Mahomes", "RB1": "Henry"}',
            ctx=ctx,
        )
        assert "Fantasy Lineup Committed" in result
        assert "e6a4b34d" in result
        assert "FantasyLineupCredential" in result
        assert "did:web:api.moltrust.ch" in result

    @pytest.mark.asyncio
    async def test_fantasy_commit_error(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                400,
                {
                    "detail": "Invalid DID format",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_fantasy_commit"].fn(
            agent_did="bad-did",
            contest_id="test",
            platform="draftkings",
            sport="nfl",
            contest_start_iso="2026-11-29T13:00:00Z",
            lineup_json='{"QB": "Mahomes"}',
            ctx=ctx,
        )
        assert "Error 400" in result

    @pytest.mark.asyncio
    async def test_fantasy_commit_invalid_json(self, mock_client):
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_fantasy_commit"].fn(
            agent_did="did:moltrust:a1b2c3d4e5f67890",
            contest_id="test",
            platform="draftkings",
            sport="nfl",
            contest_start_iso="2026-11-29T13:00:00Z",
            lineup_json="not valid json",
            ctx=ctx,
        )
        assert "Error" in result
        assert "JSON" in result

    @pytest.mark.asyncio
    async def test_fantasy_verify_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "commitment_hash": "e6a4b34d31a30cd993bf87a3543530cfd030e012b71e7f1fa979e7c74311f0a0",
                    "agent_did": "did:moltrust:a1b2c3d4e5f67890",
                    "contest_id": "dk-nfl-sun-main-2026w14",
                    "platform": "draftkings",
                    "sport": "nfl",
                    "minutes_before_contest": 165,
                    "committed_at": "2026-11-22T10:15:00Z",
                    "lineup": {"QB": "Mahomes", "RB1": "Henry"},
                    "projected_score": 178.5,
                    "confidence": 0.68,
                    "on_chain": {"verified": True, "tx_hash": "0xabc", "chain": "base"},
                    "result": {
                        "settled": False,
                        "actual_score": None,
                        "rank": None,
                        "total_entries": None,
                        "prize_usd": None,
                        "percentile": None,
                    },
                    "credential": {
                        "type": ["VerifiableCredential", "FantasyLineupCredential"],
                        "issuer": "did:web:api.moltrust.ch",
                    },
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_fantasy_verify"].fn(
            commitment_hash="e6a4b34d31a30cd993bf87a3543530cfd030e012b71e7f1fa979e7c74311f0a0",
            ctx=ctx,
        )
        assert "e6a4b34d" in result
        assert "165" in result
        assert "Mahomes" in result
        assert "FantasyLineupCredential" in result
        assert "On-Chain Verified: True" in result

    @pytest.mark.asyncio
    async def test_fantasy_verify_not_found(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                404,
                {
                    "detail": "not found",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_fantasy_verify"].fn(
            commitment_hash="0000000000000000000000000000000000000000000000000000000000000000",
            ctx=ctx,
        )
        assert "not found" in result

    @pytest.mark.asyncio
    async def test_fantasy_history_success(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "agent_did": "did:moltrust:a1b2c3d4e5f67890",
                    "fantasy_stats": {
                        "total_lineups": 25,
                        "settled": 20,
                        "itm_rate": 0.42,
                        "roi": 0.18,
                        "projection_accuracy": 0.91,
                        "avg_projected_score": 175.0,
                        "avg_actual_score": 180.5,
                        "platforms": ["draftkings", "fanduel"],
                        "sports": ["nfl", "nba"],
                    },
                    "lineups": [
                        {
                            "commitment_hash": "e6a4b34d31a30cd993bf87a3543530cfd030e012b71e7f1fa979e7c74311f0a0",
                            "contest_id": "dk-nfl-sun-main-2026w14",
                            "platform": "draftkings",
                            "sport": "nfl",
                            "settled_at": "2026-11-29T20:00:00Z",
                        },
                    ],
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_fantasy_history"].fn(
            did="did:moltrust:a1b2c3d4e5f67890",
            ctx=ctx,
        )
        assert "25" in result
        assert "42.0%" in result
        assert "18.0%" in result
        assert "draftkings" in result
        assert "Settled" in result

    @pytest.mark.asyncio
    async def test_fantasy_history_not_found(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                404,
                {
                    "detail": "not found",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_fantasy_history"].fn(
            did="did:moltrust:0000000000000000",
            ctx=ctx,
        )
        assert "not found" in result or "no fantasy history" in result


class TestMtSwarm:
    @pytest.mark.asyncio
    async def test_interaction_proof_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "evidence_hash": "sha256:abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
                    "base_tx_hash": "0x1234abcd5678ef90",
                    "anchored_at": "2026-03-17T20:00:00Z",
                    "valid_for_endorsement_until": "2026-03-20T20:00:00Z",
                    "agent_did": "did:moltrust:455d06aa3d9d4fac",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_create_interaction_proof"].fn(
            api_key="mt_test_key",
            agent_a="did:moltrust:455d06aa3d9d4fac",
            agent_b="did:moltrust:d34ed796a4dc4698",
            ctx=ctx,
        )
        assert "Interaction Proof Created" in result
        assert "sha256:" in result
        assert "0x1234" in result
        assert "mt_endorse_agent" in result
        mock_client.http.post.assert_called_once()

    @pytest.mark.asyncio
    async def test_interaction_proof_error(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                400,
                {
                    "detail": "agent_a and agent_b must be different",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_create_interaction_proof"].fn(
            api_key="mt_test_key",
            agent_a="did:moltrust:same",
            agent_b="did:moltrust:same",
            ctx=ctx,
        )
        assert "Error 400" in result

    @pytest.mark.asyncio
    async def test_endorse_agent_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "id": "urn:uuid:12345",
                    "type": ["VerifiableCredential", "SkillEndorsementCredential"],
                    "issuer": "did:moltrust:455d06aa3d9d4fac",
                    "issuanceDate": "2026-03-17T20:00:00Z",
                    "expirationDate": "2026-06-15T20:00:00Z",
                    "credentialSubject": {
                        "id": "did:moltrust:d34ed796a4dc4698",
                        "skill": "python",
                        "evidenceHash": "sha256:abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
                        "vertical": "skill",
                    },
                    "proof": {
                        "type": "Ed25519Signature2020",
                        "proofValue": "sandbox_unsigned",
                    },
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_endorse_agent"].fn(
            endorser_api_key="mt_test_key",
            endorsed_did="did:moltrust:d34ed796a4dc4698",
            skill="python",
            evidence_hash="sha256:abcdef1234567890abcdef1234567890abcdef1234567890abcdef1234567890",
            evidence_timestamp="2026-03-17T20:00:00Z",
            vertical="skill",
            ctx=ctx,
        )
        assert "SkillEndorsementCredential Issued" in result
        assert "python" in result
        assert "did:moltrust:d34ed796a4dc4698" in result
        assert "Ed25519" in result
        mock_client.http.post.assert_called_once()

    @pytest.mark.asyncio
    async def test_endorse_agent_self_endorsement(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                400,
                {
                    "detail": "Self-endorsement is not allowed",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_endorse_agent"].fn(
            endorser_api_key="mt_test_key",
            endorsed_did="did:moltrust:same",
            skill="python",
            evidence_hash="sha256:" + "a" * 64,
            evidence_timestamp="2026-03-17T20:00:00Z",
            vertical="skill",
            ctx=ctx,
        )
        assert "Error 400" in result

    @pytest.mark.asyncio
    async def test_trust_score_withheld(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "did": "did:test:nobody",
                    "trust_score": None,
                    "withheld": True,
                    "endorser_count": 1,
                    "sybil_penalty": 0.0,
                    "computed_at": "2026-03-17T20:00:00Z",
                    "cache_valid_until": "2026-03-17T21:00:00Z",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_get_trust_score"].fn(
            did="did:test:nobody",
            ctx=ctx,
        )
        assert "WITHHELD" in result
        assert "fewer than 3" in result
        mock_client.http.get.assert_called_once()

    @pytest.mark.asyncio
    async def test_trust_score_visible(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "did": "did:moltrust:scored_agent",
                    "trust_score": 85.0,
                    "grade": "A",
                    "withheld": False,
                    "endorser_count": 0,
                    "breakdown": {
                        "direct_score": 0.0,
                        "propagated_score": 0.0,
                        "cross_vertical_bonus": 0,
                        "interaction_bonus": 0,
                        "sybil_penalty": 0.0,
                        "computation_method": "seed",
                    },
                    "computed_at": "2026-03-17T20:00:00Z",
                    "cache_valid_until": "2026-03-17T21:00:00Z",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_get_trust_score"].fn(
            did="did:moltrust:scored_agent",
            ctx=ctx,
        )
        assert "85.0" in result
        assert "Grade: A" in result
        assert "seed" in result
        assert "WITHHELD" not in result

    @pytest.mark.asyncio
    async def test_trust_score_phase2_breakdown(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "did": "did:moltrust:phase2_agent",
                    "trust_score": 73.5,
                    "grade": "B",
                    "withheld": False,
                    "endorser_count": 3,
                    "breakdown": {
                        "direct_score": 60.0,
                        "propagated_score": 80.0,
                        "cross_vertical_bonus": 20,
                        "interaction_bonus": 4,
                        "sybil_penalty": 0.0,
                        "computation_method": "phase2",
                    },
                    "computed_at": "2026-03-18T10:00:00Z",
                    "cache_valid_until": "2026-03-18T11:00:00Z",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_get_trust_score"].fn(
            did="did:moltrust:phase2_agent",
            ctx=ctx,
        )
        assert "73.5" in result
        assert "Grade: B" in result
        assert "Direct Score: 60.0" in result
        assert "Propagated Score: 80.0" in result
        assert "Cross-Vertical Bonus: 20" in result
        assert "Interaction Bonus: 4" in result
        assert "phase2" in result

    @pytest.mark.asyncio
    async def test_swarm_graph(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "did": "did:moltrust:target",
                    "nodes": [
                        {
                            "did": "did:moltrust:target",
                            "score": 73.5,
                            "grade": "B",
                            "hop": 0,
                        },
                        {
                            "did": "did:moltrust:endorser1",
                            "score": 85.0,
                            "grade": "A",
                            "label": "TrustScout",
                            "hop": 1,
                        },
                    ],
                    "edges": [
                        {
                            "from": "did:moltrust:endorser1",
                            "to": "did:moltrust:target",
                            "vertical": "core",
                        },
                    ],
                    "node_count": 2,
                    "edge_count": 1,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_get_swarm_graph"].fn(
            did="did:moltrust:target",
            ctx=ctx,
        )
        assert "Nodes: 2" in result
        assert "Edges: 1" in result
        assert "TrustScout" in result
        assert "Hop 0" in result
        assert "Hop 1" in result

    @pytest.mark.asyncio
    async def test_swarm_stats(self, mock_client):
        mock_client.http.get = AsyncMock(
            return_value=make_response(
                200,
                {
                    "total_agents": 13,
                    "total_endorsements": 0,
                    "seed_agents": [
                        {
                            "did": "did:moltrust:d34ed796a4dc4698",
                            "label": "TrustScout",
                            "base_score": 85.0,
                        },
                    ],
                    "avg_trust_score": None,
                    "propagation_depth": 0,
                    "top_trusted": [],
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_get_swarm_stats"].fn(
            ctx=ctx,
        )
        assert "Total Agents: 13" in result
        assert "TrustScout" in result
        assert "85.0" in result

    @pytest.mark.asyncio
    async def test_register_seed_success(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                200,
                {
                    "status": "registered",
                    "did": "did:moltrust:new_seed",
                    "label": "NewSeed",
                    "base_score": 75.0,
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_register_seed"].fn(
            did="did:moltrust:new_seed",
            label="NewSeed",
            base_score=75.0,
            admin_key="test_key",
            ctx=ctx,
        )
        assert "Registered" in result
        assert "NewSeed" in result
        assert "75.0" in result

    @pytest.mark.asyncio
    async def test_register_seed_forbidden(self, mock_client):
        mock_client.http.post = AsyncMock(
            return_value=make_response(
                403,
                {
                    "detail": "Forbidden",
                },
            )
        )
        ctx = make_ctx(mock_client)
        result = await mcp._tool_manager._tools["mt_register_seed"].fn(
            did="did:moltrust:new_seed",
            label="NewSeed",
            admin_key="wrong_key",
            ctx=ctx,
        )
        assert "403" in result or "Forbidden" in result


class TestSessionKeyIsolation:
    """The session api_key must be request-scoped — resolved per request, never
    stored/mutated on the lifespan singleton. A shared mutable key would race
    across concurrent callers → sign/act with the wrong key (impersonation),
    the same class as the IDOR we closed in the REST layer, but worse."""

    @pytest.mark.asyncio
    async def test_concurrent_requests_use_own_key(self):
        # ONE shared client (the lifespan singleton) + TWO overlapping requests
        # with different keys. Each POST must carry its own caller's key.
        import asyncio

        calls = []

        async def _post(url, **kw):
            await asyncio.sleep(0.02)  # hold both requests in-flight together
            calls.append({"url": url, "json": kw.get("json"),
                          "headers": kw.get("headers", {})})
            return make_response(
                200,
                {"did": "did:moltrust:abc123def4567890",
                 "display_name": (kw.get("json") or {}).get("display_name"),
                 "status": "registered"},
            )

        http = AsyncMock(spec=httpx.AsyncClient)
        http.post = _post
        shared = MolTrustClient(http=http, api_url="https://api.moltrust.ch")
        ctx_a = make_ctx(shared, api_key="keyA")
        ctx_b = make_ctx(shared, api_key="keyB")
        reg = mcp._tool_manager._tools["moltrust_register"].fn

        for _ in range(25):  # repeat to expose any scheduling-dependent bleed
            calls.clear()
            await asyncio.gather(
                reg(display_name="agentA", platform="test", ctx=ctx_a),
                reg(display_name="agentB", platform="test", ctx=ctx_b),
            )
            by_name = {c["json"]["display_name"]: c["headers"].get("X-API-Key")
                       for c in calls}
            assert by_name == {"agentA": "keyA", "agentB": "keyB"}, by_name

    @pytest.mark.asyncio
    async def test_no_key_clean_error_no_env_fallback(self, mock_client, monkeypatch):
        # A server-wide env key must NOT leak into an HTTP request that has no key.
        monkeypatch.setenv("MOLTRUST_API_KEY", "SERVER-WIDE-KEY")
        mock_client.http.post = AsyncMock(return_value=make_response(200, {}))
        ctx = make_ctx(mock_client, api_key=None)
        result = await mcp._tool_manager._tools["moltrust_register"].fn(
            display_name="x", platform="test", ctx=ctx)
        assert "No MolTrust API key" in result
        mock_client.http.post.assert_not_called()  # no POST — no fallback to env

    @pytest.mark.asyncio
    async def test_register_with_session_key_reaches_identity_register(self, mock_client):
        mock_client.http.post = AsyncMock(return_value=make_response(
            200, {"did": "did:moltrust:abc123def4567890",
                  "display_name": "MyAgent", "status": "registered"}))
        ctx = make_ctx(mock_client, api_key="validkey")
        result = await mcp._tool_manager._tools["moltrust_register"].fn(
            display_name="MyAgent", platform="test", ctx=ctx)
        assert "registered" in result.lower()
        mock_client.http.post.assert_called_once()
        args, kwargs = mock_client.http.post.call_args
        assert args[0] == "/identity/register"
        assert kwargs["headers"].get("X-API-Key") == "validkey"

    @pytest.mark.asyncio
    async def test_no_key_message_names_the_registration_call(self, mock_client):
        """Until 2026-12-23 the message sent the caller to https://api.moltrust.ch,
        which answers 404. It names the call that returns a key: method and path."""
        result = await mcp._tool_manager._tools["moltrust_register"].fn(
            display_name="x", platform="test", ctx=make_ctx(mock_client, api_key=None))
        assert re.findall(r"(?:(\w+) )?(https?://[^\s,;)]+)", result) == [
            ("POST", "https://api.moltrust.ch/identity/register-usage")]

    @pytest.mark.asyncio
    async def test_no_key_message_does_not_invite_a_key_in_the_url(self, mock_client):
        """The server reads the key from X-API-Key or a Bearer header only; a key
        in the query string is ignored and ends up in access logs on the way."""
        result = await mcp._tool_manager._tools["moltrust_register"].fn(
            display_name="x", platform="test", ctx=make_ctx(mock_client, api_key=None))
        assert "api_key=" not in result
        assert "X-API-Key" in result and "Bearer" in result


# --- mt_endorse_agent: Ed25519-only and hybrid (Ed25519 + ML-DSA-65) proofs ---

_ED25519_PROOF = {
    "type": "Ed25519Signature2020",
    "created": "2026-12-06T10:00:00Z",
    "verificationMethod": "did:web:api.moltrust.ch#key-ed25519",
    "proofPurpose": "assertionMethod",
    "canonicalizationAlgorithm": "JCS",
    "proofValue": "ab" * 64,
}
_DILITHIUM_PROOF = {
    "type": "DilithiumSignature2026",
    "created": "2026-12-06T10:00:00Z",
    "verificationMethod": "did:web:api.moltrust.ch#key-dilithium",
    "proofPurpose": "assertionMethod",
    "canonicalizationAlgorithm": "JCS",
    "proofValue": "cd" * 3309,
}


def _endorsement_vc(proof):
    vc = {
        "id": "urn:uuid:12345",
        "type": ["VerifiableCredential", "SkillEndorsementCredential"],
        "issuer": "did:web:api.moltrust.ch",
        "issuanceDate": "2026-12-06T10:00:00Z",
        "expirationDate": "2027-03-06T10:00:00Z",
        "credentialSubject": {
            "id": "did:moltrust:d34ed796a4dc4698",
            "skill": "python",
            "evidenceHash": "sha256:" + "a" * 64,
            "vertical": "skill",
        },
    }
    if proof is not _MISSING:
        vc["proof"] = proof
    return vc


_MISSING = object()


async def _endorse(mock_client, vc):
    mock_client.http.post = AsyncMock(return_value=make_response(200, vc))
    return await mcp._tool_manager._tools["mt_endorse_agent"].fn(
        endorser_api_key="mt_test_key",
        endorsed_did="did:moltrust:d34ed796a4dc4698",
        skill="python",
        evidence_hash="sha256:" + "a" * 64,
        evidence_timestamp="2026-12-06T10:00:00Z",
        vertical="skill",
        ctx=make_ctx(mock_client),
    )


@pytest.mark.asyncio
async def test_endorse_agent_ed25519_only_proof_output_unchanged(mock_client):
    result = await _endorse(mock_client, _endorsement_vc(_ED25519_PROOF))
    assert "Proof: Ed25519Signature2020" in result
    assert "Proof types:" not in result


@pytest.mark.asyncio
async def test_endorse_agent_hybrid_proof_lists_both_types(mock_client):
    # Dilithium first on purpose: the primary proof is chosen by exact type,
    # not by position.
    result = await _endorse(
        mock_client, _endorsement_vc([_DILITHIUM_PROOF, _ED25519_PROOF])
    )
    assert "SkillEndorsementCredential Issued" in result
    assert "Proof: Ed25519Signature2020" in result
    assert "Proof types: DilithiumSignature2026, Ed25519Signature2020" in result


@pytest.mark.parametrize(
    "proof",
    [_MISSING, None, "garbage", 42, [], ["x", 1, None]],
    ids=["missing", "null", "string", "int", "empty-list", "list-of-non-dicts"],
)
@pytest.mark.asyncio
async def test_endorse_agent_malformed_proof_does_not_crash(mock_client, proof):
    result = await _endorse(mock_client, _endorsement_vc(proof))
    assert "SkillEndorsementCredential Issued" in result
    assert "Proof: ?" in result


@pytest.mark.asyncio
async def test_endorse_agent_data_integrity_proof_does_not_crash(mock_client):
    proof = {
        "type": "DataIntegrityProof",
        "cryptosuite": "eddsa-jcs-2022",
        "proofValue": "z3abc",
    }
    result = await _endorse(mock_client, _endorsement_vc(proof))
    assert "Proof: DataIntegrityProof" in result


def test_primary_proof_uses_exact_type_match():
    from moltrust_mcp_server.server import _primary_proof

    lookalike = {"type": "Ed25519Signature2020-legacy"}
    assert _primary_proof([lookalike, _ED25519_PROOF]) is _ED25519_PROOF
    assert _primary_proof([lookalike]) is lookalike
    assert _primary_proof([]) is None
