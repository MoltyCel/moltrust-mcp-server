"""Invariant: `mt_prediction_link` sends a DID only together with both proofs.

Since 2026-12-16 POST /guard/prediction/wallet-link binds a wallet to a DID only
if the wallet signs a text that names the DID and the DID's key signs the same
challenge nonce. The tool kept sending the DID alone, so every call with a DID
answered 401 `wallet_signature_required`.

Since 2026-12-25 the DID's key signs a text that names the route and the service.
The tool still asked for a signature over the nonce alone, so an agent that did
what it was told got 401 `nonce_only_signature` (ops FIX-MCP-NONCE-TEXT-1225).

`Route` below refuses what the route refuses (moltguard `src/routes/prediction.ts`,
`src/services/wallet-proof.ts` and `src/lib/holder-proof.ts` at 2026-12-25). When
the route changes, change it here. HOLDER_FORMAT is compared with the running
route in every CI run and once a day (.github/workflows/holder-proof-text.yml).
"""

import base64
import json
import re
from unittest.mock import MagicMock

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from moltrust_mcp_server.server import MolTrustClient, mcp

from .conftest import refusal

ADDRESS = "0x" + "aB" * 20
DID = "did:moltrust:a1b2c3d4e5f60718"
NONCE = "5e" * 32
WALLET_SIGNATURE = "0x" + "1f" * 65
KEY = Ed25519PrivateKey.generate()
CHALLENGE_URL = "https://api.moltrust.ch/guard/vc/challenge"
AUDIENCE = "api.moltrust.ch"
# The field `format` of GET /guard/vc/challenge.
HOLDER_FORMAT = (
    "MolTrust holder binding v1\n"
    "purpose: <purpose>\n"
    "audience: <audience>\n"
    "did: <did>\n"
    "nonce: <nonce>"
)
SIGNED_TEXT = (
    "MolTrust prediction wallet v1\n"
    "action: link\n"
    f"address: {ADDRESS.lower()}\n"
    f"did: {DID}\n"
    f"nonce: {NONCE}"
)


def holder_text(path: str, did: str, nonce: str) -> str:
    """What the key of the DID signs for a MoltGuard route: its path without /guard."""
    return (
        HOLDER_FORMAT.replace("<purpose>", path.removeprefix("/guard"))
        .replace("<audience>", AUDIENCE)
        .replace("<did>", did)
        .replace("<nonce>", nonce)
    )


def signed(message: bytes) -> dict:
    signature = base64.urlsafe_b64encode(KEY.sign(message)).decode().rstrip("=")
    return {"nonce": NONCE, "signatureB64url": signature}


def signs(proof: dict, message: bytes) -> bool:
    raw = proof["signatureB64url"]
    try:
        signature = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        KEY.public_key().verify(signature, message)
    except (InvalidSignature, ValueError):
        return False
    return True


PROOF = signed(holder_text("/guard/prediction/wallet-link", DID, NONCE).encode())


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
                return httpx.Response(401, json={"error": "proof_required"})
            if signs(proof, bytes.fromhex(proof["nonce"])):
                return httpx.Response(401, json={"error": "nonce_only_signature"})
            text = holder_text(request.url.path, body["did"], proof["nonce"])
            if not signs(proof, text.encode()):
                return httpx.Response(401, json={"error": "invalid_signature"})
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


@pytest.mark.asyncio
async def test_an_agent_that_signs_what_the_tool_says_is_linked():
    route = Route()
    told = await call(route, did=DID)
    texts = [json.loads(line) for line in told.splitlines() if line.startswith('"')]
    assert texts[0] == SIGNED_TEXT
    # Until the fix the tool showed no second text and named the nonce instead.
    message = texts[1].encode() if len(texts) > 1 else bytes.fromhex(NONCE)
    answer = await call(
        route, did=DID, wallet_signature=WALLET_SIGNATURE, proof=signed(message)
    )
    assert f"Linked DID: {DID}" in answer, answer


@pytest.mark.asyncio
async def test_the_field_descriptions_name_the_text():
    tool = {t.name: t for t in await mcp.list_tools()}["mt_prediction_link"]
    text = holder_text("/guard/prediction/wallet-link", "<did>", "<nonce>")
    fields = tool.inputSchema["$defs"]["HolderProof"]["properties"]
    assert text.replace("\n", "\\n") in fields["signatureB64url"]["description"]
    argument = tool.inputSchema["properties"]["proof"]["description"]
    assert "/prediction/wallet-link" in argument and AUDIENCE in argument


def test_the_running_route_asks_for_the_same_text():
    """The tests above hold the tool against HOLDER_FORMAT, this one holds
    HOLDER_FORMAT against the service."""
    try:
        resp = httpx.get(CHALLENGE_URL, timeout=20)
    except httpx.TransportError as e:
        pytest.skip(f"api.moltrust.ch not reachable: {type(e).__name__}")
    if resp.status_code == 429 or resp.status_code >= 500:
        pytest.skip(f"api.moltrust.ch answered {resp.status_code}")
    challenge = resp.json()
    assert challenge["format"] == HOLDER_FORMAT
    assert f"the audience is {AUDIENCE}" in challenge["message"]
