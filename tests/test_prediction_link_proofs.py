"""Invariant: `mt_prediction_link` sends a DID only together with both proofs.

Since 2026-12-16 POST /guard/prediction/wallet-link binds a wallet to a DID only
if the wallet signs a text that names the DID and the DID's key signs the same
challenge nonce. The tool kept sending the DID alone, so every call with a DID
answered 401 `wallet_signature_required`.

`Route` below refuses what the route refuses (moltguard `src/routes/prediction.ts`
and `src/services/wallet-proof.ts` at 2026-12-24). When the route changes, change
it here.
"""

import json
import re
from unittest.mock import MagicMock

import httpx
import pytest

from moltrust_mcp_server.server import MolTrustClient, mcp

from .conftest import refusal

ADDRESS = "0x" + "aB" * 20
DID = "did:moltrust:a1b2c3d4e5f60718"
NONCE = "5e" * 32
WALLET_SIGNATURE = "0x" + "1f" * 65
PROOF = {"nonce": NONCE, "signatureB64url": "c2lnbmF0dXJl"}
SIGNED_TEXT = (
    "MolTrust prediction wallet v1\n"
    "action: link\n"
    f"address: {ADDRESS.lower()}\n"
    f"did: {DID}\n"
    f"nonce: {NONCE}"
)


class Route:
    """The two MoltGuard routes the tool talks to, and what reached them."""

    def __init__(self, challenge_status: int = 200):
        self.challenge_status = challenge_status
        self.challenges: list = []
        self.posts: list = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/guard/vc/challenge":
            self.challenges.append(dict(request.url.params))
            if self.challenge_status != 200:
                return httpx.Response(self.challenge_status, json={"error": "down"})
            return httpx.Response(
                200, json={"nonce": NONCE, "expires_at": "2026-12-24T09:46:06.141Z"}
            )
        assert request.url.path == "/guard/prediction/wallet-link"
        body = json.loads(request.content)
        self.posts.append(body)
        if body.get("did"):
            proof = body.get("proof") or {}
            signature = body.get("walletSignature")
            if not isinstance(signature, str) or not isinstance(proof.get("nonce"), str):
                return httpx.Response(401, json={"error": "wallet_signature_required"})
            if not re.fullmatch(r"0x[0-9a-fA-F]{130}", signature):
                return httpx.Response(401, json={"error": "invalid_wallet_signature"})
            if not isinstance(proof.get("signatureB64url"), str):
                return httpx.Response(401, json={"error": "holder_proof_required"})
        return httpx.Response(
            200,
            json={
                "address": body["address"],
                "platform": body["platform"],
                "linked_did": body.get("did"),
                "predictionScore": 72,
                "totalBets": 47,
                "synced": True,
            },
        )


async def call(route: Route, **args) -> str:
    """Call the tool the way a client does: through the input schema."""
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(route), base_url="https://api.moltrust.ch"
    ) as http:
        ctx = MagicMock()
        ctx.request_context.lifespan_context = MolTrustClient(
            http=http, api_url="https://api.moltrust.ch"
        )
        ctx.request_context.request = MagicMock(query_params={}, headers={})
        tool = mcp._tool_manager._tools["mt_prediction_link"]
        return await tool.run({"address": ADDRESS, **args}, context=ctx)


@pytest.mark.asyncio
async def test_a_did_with_both_proofs_is_linked():
    route = Route()
    text = await call(route, did=DID, wallet_signature=WALLET_SIGNATURE, proof=PROOF)
    assert route.posts == [
        {
            "address": ADDRESS,
            "platform": "polymarket",
            "did": DID,
            "walletSignature": WALLET_SIGNATURE,
            "proof": PROOF,
        }
    ]
    assert f"Linked DID: {DID}" in text
    assert route.challenges == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "proofs",
    [{}, {"wallet_signature": WALLET_SIGNATURE}, {"proof": PROOF}],
    ids=["none", "wallet only", "holder only"],
)
async def test_a_did_without_both_proofs_gets_what_to_sign(proofs):
    route = Route()
    text = await call(route, did=DID, **proofs)
    assert route.posts == []  # nothing is sent that the route refuses
    assert route.challenges == [{"did": DID}]
    assert json.dumps(SIGNED_TEXT) in text
    assert NONCE in text and "2026-12-24T09:46:06.141Z" in text
    assert "wallet_signature" in text and "signatureB64url" in text
    assert "Wallet linked" not in text


@pytest.mark.asyncio
async def test_a_failed_challenge_is_reported():
    route = Route(challenge_status=503)
    text = await refusal(call(route, did=DID))
    assert "Error 503" in text and route.posts == []


@pytest.mark.asyncio
async def test_without_a_did_nothing_changes():
    route = Route()
    text = await call(route)
    assert route.posts == [{"address": ADDRESS, "platform": "polymarket"}]
    assert "Wallet linked" in text and route.challenges == []


@pytest.mark.asyncio
async def test_the_description_says_what_a_did_needs():
    tool = {t.name: t for t in await mcp.list_tools()}["mt_prediction_link"]
    assert {"wallet_signature", "proof"} <= set(tool.inputSchema["properties"])
    assert tool.inputSchema["required"] == ["address"]
    assert "wallet_signature" in tool.description and "proof" in tool.description
