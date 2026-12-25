"""moltguard_credential_verify names the reason MoltGuard gave.

It said "signature verification failed" for every refused credential, an expired
one and one of a revoked DID included (ops FIX-MCP-PAKET-VERIFY-GRUND-1224).

The answers are the ones of `src/routes/credential.ts` in moltguard at 2026-12-25.
"""

import json
from unittest.mock import AsyncMock

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from moltrust_mcp_server.server import mcp

from .test_server import make_ctx, make_response, mock_client  # noqa: F401

DID = "did:moltrust:aaaabbbbccccdddd"
REVOKED = {"did": DID, "at": "2026-12-01T00:00:00.000Z", "reason": "key_compromise"}


@pytest.fixture
def verify(mock_client):  # noqa: F811
    async def ask(status: int, answer: dict) -> str:
        mock_client.http.post = AsyncMock(return_value=make_response(status, answer))
        tool = mcp._tool_manager._tools["moltguard_credential_verify"].fn
        return await tool(jws="a.b.c", ctx=make_ctx(mock_client))

    return ask


async def test_an_expired_credential(verify):
    out = await verify(
        200, {"valid": False, "reason": "expired", "payload": {"sub": DID, "exp": 1}}
    )
    assert out.startswith("INVALID") and "reason: expired" in out, out
    assert "signature" not in out


async def test_a_revoked_subject_with_did_time_and_reason(verify):
    out = await verify(
        200,
        {
            "valid": False,
            "reason": "subject_revoked",
            "subject_revoked": REVOKED,
            "payload": {"sub": DID},
        },
    )
    assert out.startswith("INVALID") and "reason: subject_revoked" in out, out
    assert json.loads(out.split("\nsubject_revoked: ", 1)[1]) == REVOKED
    assert "signature" not in out


async def test_a_wrong_signature(verify):
    """MoltGuard sends no `reason` here."""
    out = await verify(200, {"valid": False, "payload": None})
    assert out == "INVALID — signature verification failed."


async def test_a_reason_this_version_does_not_know_is_passed_on(verify):
    out = await verify(200, {"valid": False, "reason": "issuer_suspended", "payload": {}})
    assert out.startswith("INVALID") and "reason: issuer_suspended" in out, out
    assert "signature" not in out


async def test_no_verdict_when_the_revocation_status_cannot_be_read(verify):
    with pytest.raises(ToolError) as refused:
        await verify(503, {"valid": None, "error": "revocation_status_unavailable"})
    out = str(refused.value)
    assert "NO VERDICT" in out and "revocation_status_unavailable" in out, out
    assert "Next step: " in out and "VALID" not in out, out


async def test_a_valid_credential_returns_its_payload(verify):
    out = await verify(200, {"valid": True, "subject_revoked": None, "payload": {"sub": DID}})
    head, payload = out.split("\n\n", 1)
    assert head == "VALID credential" and json.loads(payload) == {"sub": DID}
