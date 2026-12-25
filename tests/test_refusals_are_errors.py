"""A refused call reaches the client as an error, never as a result.

Until 2026-12-25 the tools returned `Error 401: ...` as ordinary text. MCP marks
a failed call with `isError`, and that was false, so a client that reads the mark
and not the prose took the refusal for the answer (ops FIX-MCP-ISERROR-1223).
FastMCP sets the mark only when the tool raises.

Every tool is called through a real MCP client session, once per status the API
can refuse with. A new tool has to be added to CALLS: the first test fails until
it is.
"""

import ast
import inspect
import json

import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from moltrust_mcp_server import server
from moltrust_mcp_server.server import mcp

DID = "did:moltrust:a1b2c3d4e5f60718"
OTHER = "did:moltrust:157224190be24072"
WALLET = "0x" + "ab" * 20
STATUSES = [400, 401, 402, 403, 404, 409, 422, 429, 500, 503]
REASON = "the reason only the API knows"

# tool -> one argument set per route the tool can call
CALLS: "dict[str, list[dict]]" = {
    "moltrust_register": [{"display_name": "a", "platform": "test"}],
    "moltrust_verify": [{"did": DID}],
    "moltrust_reputation": [{"did": DID}],
    "moltrust_rate": [{"from_did": DID, "to_did": OTHER, "score": 5}],
    "moltrust_credential": [
        {"action": "issue", "subject_did": DID},
        {"action": "verify", "credential": "{}"},
    ],
    "moltrust_credits": [
        {"action": "balance", "did": DID},
        {"action": "pricing"},
        {"action": "transfer", "did": DID, "to_did": OTHER, "amount": 1},
        {"action": "transactions", "did": DID},
    ],
    "moltrust_deposit_info": [{}],
    "moltrust_claim_deposit": [{"tx_hash": "0x" + "a" * 64, "did": DID}],
    "moltrust_stats": [{}],
    "moltrust_deposit_history": [{"did": DID}],
    "moltrust_erc8004": [
        {"action": "card", "did": DID},
        {"action": "resolve", "agent_id": 21023},
        {"action": "well-known"},
    ],
    "moltguard_score": [{"address": WALLET}],
    "moltguard_detail": [{"address": WALLET}],
    "moltguard_sybil": [{"address": WALLET}],
    "moltguard_market": [{"market_id": "1"}],
    "moltguard_feed": [{}],
    "moltguard_credential_issue": [{"address": WALLET}],
    "moltguard_credential_verify": [{"jws": "a.b.c"}],
    "mt_shopping_info": [{}],
    "mt_shopping_verify": [
        {
            "credential_jws": "a.b.c",
            "transaction_amount": 1.0,
            "transaction_currency": "USDC",
            "merchant_id": "m",
            "item_description": "i",
        }
    ],
    "mt_shopping_issue_vc": [
        {
            "agent_did": DID,
            "human_did": OTHER,
            "spend_limit": 1.0,
            "currency": "USDC",
            "categories": "books",
        }
    ],
    "mt_travel_info": [{}],
    "mt_travel_verify": [
        {
            "agent_did": DID,
            "vc_json": "{}",
            "merchant": "m",
            "segment": "hotel",
            "amount": 1.0,
            "currency": "USDC",
        }
    ],
    "mt_travel_issue_vc": [
        {
            "agent_did": DID,
            "principal_did": OTHER,
            "segments": "hotel",
            "spend_limit": 1.0,
            "currency": "USDC",
        }
    ],
    "mt_skill_audit": [{"github_url": "https://example.com/SKILL.md"}],
    "mt_skill_verify": [{"skill_hash": "sha256:" + "a" * 64}],
    "mt_skill_issue_vc": [
        {"author_did": DID, "repository_url": "https://example.com/SKILL.md"}
    ],
    "mt_prediction_link": [{"address": WALLET}, {"address": WALLET, "did": DID}],
    "mt_prediction_wallet": [{"address": WALLET}],
    "mt_prediction_leaderboard": [{}],
    "mt_salesguard_verify": [{"product_id": "p"}],
    "mt_salesguard_reseller": [{"reseller_did": OTHER}],
    "mt_salesguard_register": [{"name": "n", "domain": "example.com"}],
    "mt_fantasy_commit": [
        {
            "agent_did": DID,
            "contest_id": "c",
            "platform": "custom",
            "sport": "nfl",
            "contest_start_iso": "2099-01-01T00:00:00Z",
            "lineup_json": "{}",
        }
    ],
    "mt_fantasy_verify": [{"commitment_hash": "a" * 64}],
    "mt_fantasy_history": [{"did": DID}],
    "mt_create_interaction_proof": [{"agent_a": DID, "agent_b": OTHER}],
    "mt_endorse_agent": [
        {
            "endorsed_did": OTHER,
            "skill": "python",
            "evidence_hash": "sha256:" + "a" * 64,
            "evidence_timestamp": "2026-12-25T00:00:00Z",
            "vertical": "skill",
        }
    ],
    "mt_get_trust_score": [{"did": DID}],
    "mt_get_swarm_graph": [{"did": DID}],
    "mt_get_swarm_stats": [{}],
    "mt_get_badge": [{"did": DID}],
    "mt_check_badge": [{"did": DID}],
    "mt_issue_music_credential": [
        {
            "agent_did": DID,
            "tool": "t",
            "human_oversight": "true",
            "rights": "CC-BY",
            "track_title": "t",
        }
    ],
    "mt_verify_music_credential": [{"credential_id": "1"}],
    "mt_get_track_provenance": [{"credential_id": "1"}],
}


@pytest.fixture
def api(monkeypatch):
    """Answers every request with `api.status` and `api.body`; nothing leaves."""

    class Api:
        status = 200
        body: dict = {}
        headers: dict = {}
        seen: list = []

    state = Api()
    state.seen = []

    async def answer(self, request):
        state.seen.append((request.method, request.url.path))
        return httpx.Response(
            state.status, json=state.body, headers=state.headers, request=request
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", answer)
    monkeypatch.setenv("MOLTRUST_API_KEY", "mt_test_key")
    return state


async def ask(session, name, args):
    result = await session.call_tool(name, args)
    return result.isError, "\n".join(c.text for c in result.content)


async def ask_once(name, args):
    async with create_connected_server_and_client_session(mcp) as session:
        return await ask(session, name, args)


async def test_every_tool_is_called_here():
    assert {t.name for t in await mcp.list_tools()} == set(CALLS)


@pytest.mark.parametrize(
    "name, args",
    [(name, args) for name, sets in CALLS.items() for args in sets],
    ids=[
        "-".join([name, *([args["action"]] if "action" in args else [])]) + f"-{i}"
        for name, sets in CALLS.items()
        for i, args in enumerate(sets)
    ],
)
async def test_a_refused_call_is_an_error_with_a_next_step(api, name, args):
    wrong = []
    async with create_connected_server_and_client_session(mcp) as session:
        for status in STATUSES:
            api.status, api.body = status, {"detail": REASON}
            api.seen.clear()
            is_error, text = await ask(session, name, args)
            assert api.seen, f"{name} did not call the API"
            if not is_error:
                wrong.append(f"{status}: isError is false")
            for part in (str(status), REASON, "Next step: "):
                if part not in text:
                    wrong.append(f"{status}: {part!r} missing in {text!r}")
    assert wrong == []


@pytest.mark.parametrize(
    "name",
    ["mt_skill_audit", "mt_skill_issue_vc", "mt_prediction_link", "mt_prediction_wallet"],
)
async def test_an_error_inside_a_200_is_an_error_too(api, name):
    api.body = {"error": "not_done", "message": "not_done"}
    is_error, text = await ask_once(name, CALLS[name][0])
    assert is_error, text
    assert "not_done" in text


async def test_a_403_says_where_a_valid_key_comes_from(api):
    # The API answers 403 to a key it does not know, also where no DID is named.
    api.status, api.body = 403, {"detail": "Invalid API key"}
    is_error, text = await ask_once(
        "moltrust_register", CALLS["moltrust_register"][0]
    )
    assert is_error and "valid MolTrust API key" in text, text
    assert "/identity/register-usage" in text and "DID" in text


NEEDS_A_KEY = [
    ("moltrust_register", 0),
    ("moltrust_rate", 0),
    ("moltrust_credential", 0),
    ("moltrust_credits", 2),
    ("moltrust_credits", 3),
    ("moltrust_claim_deposit", 0),
    ("moltrust_deposit_history", 0),
    ("mt_create_interaction_proof", 0),
    ("mt_endorse_agent", 0),
    ("mt_issue_music_credential", 0),
]


@pytest.mark.parametrize("name, index", NEEDS_A_KEY)
async def test_a_missing_key_is_an_error_that_names_the_way_to_one(
    api, monkeypatch, name, index
):
    monkeypatch.delenv("MOLTRUST_API_KEY")
    is_error, text = await ask_once(name, CALLS[name][index])
    assert is_error, text
    assert "/identity/register-usage" in text
    assert api.seen == []


@pytest.mark.parametrize(
    "name, args, says",
    [
        ("moltrust_rate", {"from_did": DID, "to_did": OTHER, "score": 9}, "1 and 5"),
        ("moltrust_credential", {"action": "issue"}, "subject_did"),
        ("moltrust_credential", {"action": "verify"}, "credential"),
        ("moltrust_credential", {"action": "verify", "credential": "{"}, "JSON"),
        ("moltrust_credential", {"action": "x"}, "issue"),
        ("moltrust_credits", {"action": "balance"}, "did"),
        ("moltrust_credits", {"action": "transfer"}, "did"),
        ("moltrust_credits", {"action": "transfer", "did": DID}, "to_did"),
        (
            "moltrust_credits",
            {"action": "transfer", "did": DID, "to_did": OTHER},
            "amount",
        ),
        ("moltrust_credits", {"action": "transactions"}, "did"),
        ("moltrust_credits", {"action": "x"}, "balance"),
        ("moltrust_claim_deposit", {"tx_hash": "0x1", "did": DID}, "0x-prefixed"),
        ("moltrust_erc8004", {"action": "card"}, "did"),
        ("moltrust_erc8004", {"action": "resolve"}, "agent_id"),
        ("moltrust_erc8004", {"action": "x"}, "well-known"),
        (
            "mt_fantasy_commit",
            {**CALLS["mt_fantasy_commit"][0], "lineup_json": "{"},
            "JSON",
        ),
    ],
)
async def test_an_unusable_argument_is_an_error_that_names_it(api, name, args, says):
    is_error, text = await ask_once(name, args)
    assert is_error, text
    assert says in text
    assert api.seen == []


async def test_a_malformed_did_is_an_error_in_every_tool_that_takes_one(api):
    wrong = []
    async with create_connected_server_and_client_session(mcp) as session:
        for name, sets in CALLS.items():
            for args in sets:
                if "did" not in args:
                    continue
                is_error, text = await ask(session, name, {**args, "did": "admin"})
                if not is_error or "not a DID" not in text:
                    wrong.append((name, text))
    assert wrong == []
    assert api.seen == []


async def test_the_wait_the_api_names_is_passed_on(api):
    api.status, api.body, api.headers = 429, {"detail": REASON}, {"Retry-After": "37"}
    _, text = await ask_once("moltrust_stats", {})
    assert "37 seconds" in text


@pytest.mark.parametrize(
    "reason",
    [
        "Registration limit exceeded: max 2 per API key per hour",
        "Registration limit for this network reached (max 2 new agents per IPv4 /24 "
        "or IPv6 /64 per 24h).",
    ],
)
async def test_a_registration_limit_is_the_one_the_api_names(api, reason):
    """The tool named a limit of its own (5) and advised to retry after a minute,
    while the limits run for an hour or a day."""
    api.status, api.body = 429, {"detail": reason}
    is_error, text = await ask_once(
        "moltrust_register", CALLS["moltrust_register"][0]
    )
    assert is_error and reason in text, text
    assert "Max 5" not in text and "a minute" not in text, text


async def test_a_failed_write_is_not_repeated_blindly(api):
    """A 5xx says nothing about whether the credits already moved."""
    api.status, api.body = 500, {"detail": REASON}
    _, write = await ask_once("moltrust_credits", CALLS["moltrust_credits"][2])
    _, read = await ask_once("moltrust_credits", CALLS["moltrust_credits"][0])
    assert "may have taken effect" in write
    assert "may have taken effect" not in read


# The other half: a finding against the subject is an answer. A guard that marked
# these as errors would hide the very result the caller asked for.
@pytest.mark.parametrize(
    "name, index, body, says",
    [
        ("moltrust_verify", 0, {"verified": False}, "Verified: No"),
        ("moltrust_verify", 0, {"verified": False, "withheld": True}, "WITHHELD"),
        ("moltrust_reputation", 0, {"score": 0, "total_ratings": 0}, "No ratings yet"),
        (
            "moltrust_credential",
            1,
            {"valid": False, "error": "No proof found"},
            "Valid: No",
        ),
        ("moltrust_credits", 3, {"transactions": []}, "No transactions found"),
        ("moltrust_deposit_history", 0, {"deposits": []}, "No USDC deposits found"),
        ("moltguard_credential_verify", 0, {"valid": False}, "INVALID"),
        ("mt_skill_verify", 0, {"verified": False}, "NOT VERIFIED"),
        ("mt_salesguard_verify", 0, {"verified": False}, "Verified: False"),
        ("mt_salesguard_reseller", 0, {"authorized": False}, "Authorized: False"),
        ("mt_get_trust_score", 0, {"withheld": True}, "WITHHELD"),
        ("mt_get_badge", 0, {"verified": False}, "Not Verified"),
        ("mt_check_badge", 0, {"verified": False}, "Verified: NO"),
    ],
)
async def test_a_negative_finding_stays_a_result(api, name, index, body, says):
    api.body = json.loads(json.dumps(body))
    is_error, text = await ask_once(name, CALLS[name][index])
    assert not is_error, text
    assert says in text


async def test_a_finding_the_api_sends_with_a_404_stays_a_result(api):
    """GET /guard/skill/verify/{hash} answers 404 for a hash without a credential."""
    api.status = 404
    api.body = {"verified": False, "message": "No VerifiedSkillCredential found"}
    is_error, text = await ask_once("mt_skill_verify", CALLS["mt_skill_verify"][0])
    assert not is_error, text
    assert text == "NOT VERIFIED: No VerifiedSkillCredential found"


async def test_a_refused_signature_leads_back_to_the_nonce(api):
    """A 401 of this route is about the two signatures, not about an API key."""
    api.status, api.body = 401, {"error": "invalid_wallet_signature"}
    proof = {"nonce": "5e" * 32, "signatureB64url": "c2ln"}
    signed = {"wallet_signature": "0x" + "1f" * 65, "proof": proof}
    is_error, text = await ask_once(
        "mt_prediction_link", {**CALLS["mt_prediction_link"][1], **signed}
    )
    assert is_error and "fresh nonce" in text and "register-usage" not in text


async def test_a_route_that_is_switched_off_is_not_to_be_retried(api):
    api.status, api.body = 503, {"error": "temporarily_disabled", "message": "off"}
    is_error, text = await ask_once("mt_shopping_verify", CALLS["mt_shopping_verify"][0])
    assert is_error and "do not retry now" in text


def test_no_branch_for_a_refused_status_returns_text():
    """The calls above send one plain body, so a branch that looks for a certain
    body is not reached by them: a 503 of the credential route came back as a
    result that way. So the source is read as well. Inside an `if` on a status
    code that is not a plain test for success, nothing is returned."""
    success = {"resp.status_code == 200", "card_resp.status_code == 200"}
    wrong = [
        f"{fn.name}, line {ret.lineno}: {ast.unparse(branch.test)}"
        for fn in ast.walk(ast.parse(inspect.getsource(server)))
        if isinstance(fn, ast.AsyncFunctionDef)
        for branch in ast.walk(fn)
        if isinstance(branch, ast.If)
        and "status_code" in ast.unparse(branch.test)
        and ast.unparse(branch.test) not in success
        for statement in branch.body
        for ret in ast.walk(statement)
        if isinstance(ret, ast.Return)
    ]
    assert wrong == []
