"""What a catalog reviewer meets first: tools/list, and one call per tool.

A run over all tools of the hosted endpoint on 2026-12-23 (ops
ARCADE-KATALOG-1223) found tools without a title, two that could not succeed with
a valid key, two that ask for the key as an argument, and a score printed on the
wrong scale.
"""

from unittest.mock import AsyncMock

import pytest

from moltrust_mcp_server.server import mcp

from .conftest import refusal
from .test_server import make_ctx, make_response, mock_client  # noqa: F401

DID = "did:moltrust:d34ed796a4dc4698"

# The route behind the tool answers 402 without an x402 payment, and the tool
# sends none. Its description has to say so before a caller tries.
PAYS_NOTHING = {
    "moltguard_credential_issue",
    "mt_shopping_issue_vc",
    "mt_travel_issue_vc",
    "mt_skill_issue_vc",
}

# Refused without a MolTrust API key.
NEEDS_KEY = {
    "moltrust_register",
    "moltrust_rate",
    "moltrust_claim_deposit",
    "moltrust_deposit_history",
    "mt_fantasy_commit",
    "mt_fantasy_history",
    "mt_create_interaction_proof",
    "mt_endorse_agent",
    "mt_issue_music_credential",
}


def tool(name):
    return mcp._tool_manager._tools[name].fn


@pytest.fixture(scope="module")
async def tools():
    return await mcp.list_tools()


async def test_every_tool_has_a_title_of_its_own(tools):
    assert [t.name for t in tools if not t.title] == []
    assert len({t.title for t in tools}) == len(tools)


async def test_tools_behind_a_payment_say_that_they_send_none(tools):
    for t in tools:
        said = "sends no payment" in t.description
        assert said is (t.name in PAYS_NOTHING), t.name


async def test_tools_that_need_a_key_say_so(tools):
    silent = [t.name for t in tools if t.name in NEEDS_KEY and "X-API-Key" not in t.description]
    assert silent == []


async def test_no_tool_requires_a_key_as_an_argument(tools):
    """An argument ends up in the conversation and in the client's log."""
    asking = [
        (t.name, p)
        for t in tools
        for p in t.inputSchema.get("required", [])
        if "key" in p
    ]
    assert asking == []


async def test_no_tool_is_for_the_operator_only(tools):
    """mt_register_seed took MolTrust's admin key, which no user of the package has."""
    admin = [
        t.name
        for t in tools
        if "admin" in " ".join([t.title or "", t.description, *t.inputSchema["properties"]]).lower()
    ]
    assert admin == []


async def test_music_credential_sends_the_key_of_the_connection(mock_client):  # noqa: F811
    """The route has required a key since it exists; the tool sent none, so every
    call answered 401."""
    mock_client.http.post = AsyncMock(return_value=make_response(200, {"id": "x"}))
    await tool("mt_issue_music_credential")(
        agent_did=DID,
        tool="Suno",
        human_oversight="true",
        rights="CC-BY",
        track_title="t",
        ctx=make_ctx(mock_client, api_key="mt_mine"),
    )
    assert mock_client.http.post.call_args.kwargs["headers"] == {"X-API-Key": "mt_mine"}


async def test_music_credential_without_a_key_names_the_way_to_one(mock_client):  # noqa: F811
    out = await refusal(tool("mt_issue_music_credential")(
        agent_did=DID,
        tool="Suno",
        human_oversight="true",
        rights="CC-BY",
        track_title="t",
        ctx=make_ctx(mock_client, api_key=None),
    ))
    assert "No MolTrust API key" in out
    mock_client.http.post.assert_not_called()


@pytest.mark.parametrize(
    "badge, expected",
    [
        ({"verified": True, "tier": "gold", "trust_score": 85.0}, "Verified: YES"),
        ({"verified": True, "tier": "none", "trust_score": 20.0}, "Verified: NO"),
        ({"verified": False, "tier": "none", "revoked": {"at": "x"}}, "Verified: NO"),
        ({"verified": True, "tier": "none", "withheld": True}, "WITHHELD"),
    ],
)
async def test_check_badge_reads_the_badge_route(mock_client, badge, expected):  # noqa: F811
    """It called /identity/badge/check/{did}, which the API does not have."""
    mock_client.http.get = AsyncMock(return_value=make_response(200, badge))
    out = await tool("mt_check_badge")(did=DID, ctx=make_ctx(mock_client))
    assert mock_client.http.get.call_args.args[0] == f"/identity/badge/{DID}"
    assert expected in out


async def test_verify_prints_the_trust_score_on_its_scale(mock_client):  # noqa: F811
    """The agent card carries the 0-100 trust score; it was printed as 85.0/5."""
    answers = {
        f"/identity/verify/{DID}": make_response(200, {"verified": True}),
        f"/a2a/agent-card/{DID}": make_response(
            200, {"name": "a", "platform": "p", "trust": {"score": 85.0, "totalRatings": 1}}
        ),
    }
    mock_client.http.get = AsyncMock(side_effect=lambda path, **kw: answers[path])
    out = await tool("moltrust_verify")(did=DID, ctx=make_ctx(mock_client))
    assert "85.0/100" in out
    assert "/5" not in out


async def test_interaction_proof_and_endorsement_take_the_key_of_the_connection(
    mock_client,  # noqa: F811
):
    mock_client.http.post = AsyncMock(return_value=make_response(200, {}))
    ctx = make_ctx(mock_client, api_key="mt_mine")
    await tool("mt_create_interaction_proof")(agent_a=DID, agent_b="did:moltrust:b", ctx=ctx)
    assert mock_client.http.post.call_args.kwargs["json"]["api_key"] == "mt_mine"
    endorse = {
        "endorsed_did": DID,
        "skill": "python",
        "evidence_hash": "sha256:" + "a" * 64,
        "evidence_timestamp": "2026-12-23T00:00:00Z",
        "vertical": "skill",
    }
    await tool("mt_endorse_agent")(**endorse, ctx=ctx)
    assert mock_client.http.post.call_args.kwargs["json"]["api_key"] == "mt_mine"
    # A client that still sends the argument keeps working.
    await tool("mt_endorse_agent")(**endorse, endorser_api_key="mt_other", ctx=ctx)
    assert mock_client.http.post.call_args.kwargs["json"]["api_key"] == "mt_other"


async def test_interaction_proof_without_any_key_names_the_way_to_one(mock_client):  # noqa: F811
    out = await refusal(tool("mt_create_interaction_proof")(
        agent_a=DID, agent_b="did:moltrust:b", ctx=make_ctx(mock_client, api_key=None)
    ))
    assert "No MolTrust API key" in out
    mock_client.http.post.assert_not_called()


@pytest.mark.parametrize(
    "dates",
    [
        {"validFrom": "2026-12-23T00:00:00Z", "validUntil": "2027-12-23T00:00:00Z"},
        {"issuanceDate": "2026-12-23T00:00:00Z", "expirationDate": "2027-12-23T00:00:00Z"},
    ],
    ids=["v2", "v1"],
)
async def test_an_issued_credential_shows_its_dates(mock_client, dates):  # noqa: F811
    """The API sends the v2 names; the tools read the v1 names and printed None."""
    cred = {"type": ["VerifiableCredential"], "credentialSubject": {"id": DID}, **dates}
    mock_client.http.post = AsyncMock(return_value=make_response(200, cred))
    ctx = make_ctx(mock_client)
    out = await tool("moltrust_credential")(action="issue", subject_did=DID, ctx=ctx)
    head = out.split("Full credential:")[0]
    assert "Issued:  2026-12-23" in head and "Expires: 2027-12-23" in head

    registered = {"did": DID, "status": "registered", "credential": cred}
    mock_client.http.post = AsyncMock(return_value=make_response(200, registered))
    out = await tool("moltrust_register")(display_name="a", platform="test", ctx=ctx)
    assert "Expires:   2027-12-23" in out
