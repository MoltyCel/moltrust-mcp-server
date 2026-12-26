"""Every reading tool answers with fields next to its text (ops MCP-V2-1225).

The client checks each answer against the schema in tools/list, so a field with
the wrong type fails the call here as it would at a user. read_answers.json holds
what the routes send, live or from their code.
"""

import json
import pathlib

import httpx
import pytest
from mcp import Client

from moltrust_mcp_server.server import mcp

RECORDED = json.loads(
    (pathlib.Path(__file__).parent / "read_answers.json").read_text(encoding="utf-8")
)
CASES = RECORDED["live"] + RECORDED["code"]
DID = "did:moltrust:d34ed796a4dc4698"
WALLET = "0x" + "ab" * 20


@pytest.fixture
def routes(monkeypatch):
    """Path -> body. Another path is a 404; nothing leaves."""
    answers: dict = {}
    sent: list = []

    async def answer(self, request):
        sent.append(json.loads(request.content or b"null"))
        body = answers.get(request.url.path)
        status = 404 if body is None else 200
        return httpx.Response(status, json=body or {}, request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", answer)
    monkeypatch.setenv("MOLTRUST_API_KEY", "mt_test_key")
    answers["sent"] = sent
    return answers


async def ask(name, args, mode="auto"):
    async with Client(mcp, mode=mode) as client:
        result = await client.call_tool(name, args)
    return result, "\n".join(c.text for c in result.content)


async def reading_tools():
    return {t.name: t for t in await mcp.list_tools() if t.annotations.read_only_hint}


async def test_every_reading_tool_names_its_fields():
    tools = await reading_tools()
    assert set(tools) == {c["tool"] for c in CASES}
    for name, tool in tools.items():
        fields = tool.output_schema["properties"]
        assert set(fields) - {"result"}, name
        # A null the API sends must not turn an answer into an error.
        assert [f for f, s in fields.items() if "null" not in s["type"]] == [], name
        assert "required" not in tool.output_schema, name


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("case", CASES, ids=[c["tool"] for c in CASES])
async def test_the_fields_are_what_the_api_sent(routes, case, mode):
    routes.update(case["routes"])
    result, text = await ask(case["tool"], case["args"], mode)
    assert not result.is_error, text
    assert text
    fields = result.structured_content
    assert fields
    listed = (await reading_tools())[case["tool"]].output_schema["properties"]
    assert set(fields) <= set(listed)
    if case["tool"] in ("moltguard_feed", "mt_check_badge"):
        return  # not the plain fields of the answer, tested below
    sent: dict = {}
    for body in case["routes"].values():
        sent = {**body, **sent}
    assert {k: sent[k] for k in fields if k in sent} == {
        k: v for k, v in fields.items() if k in sent
    }


async def test_a_lookup_does_not_carry_every_credential(routes):
    """The route sends up to 50 credentials with their Merkle proofs."""
    routes.update(CASES[0]["routes"])
    result, _ = await ask("moltrust_verify", {"did": DID})
    assert "credentials" not in result.structured_content
    assert result.structured_content["verified"] is True
    assert result.structured_content["trust"]["score"] == 85.0


async def test_the_feed_lists_a_market_without_a_question(routes):
    market = {"marketId": "7", "marketQuestion": None, "anomalyScore": 70, "riskTier": "high"}
    routes["/guard/api/market/feed"] = {
        "totalScanned": 1,
        "markets": [{**market, "signals": {}, "_meta": {}}],
    }
    result, text = await ask("moltguard_feed", {})
    assert not result.is_error, text
    assert "[70] 7" in text
    assert result.structured_content == {"totalScanned": 1, "markets": [market]}


@pytest.mark.parametrize(
    "badge, verified",
    [
        ({"verified": True, "tier": "gold", "withheld": False}, True),
        # `verified` of the route says registered, which is no badge.
        ({"verified": True, "tier": "none", "withheld": False}, False),
        ({"verified": True, "tier": "none", "withheld": True}, None),
    ],
)
async def test_check_badge_answers_its_own_question(routes, badge, verified):
    routes[f"/identity/badge/{DID}"] = {"did": DID, **badge}
    result, _ = await ask("mt_check_badge", {"did": DID})
    assert result.structured_content["verified"] is verified


# Four answers the tools could not show or showed wrongly, found while the fields
# were read off the code of the routes.


async def test_a_reseller_of_two_brands(routes):
    """The single fields are null then; the tool read `brand` and failed."""

    def of(brand, authorized):
        return {
            "authorized": authorized,
            "brand": {"name": brand, "did": f"did:web:{brand}"},
            "reseller_name": "R",
            "authorized_skus": [f"{brand}-1"],
            "expires_at": "2027-01-01T00:00:00Z",
            "expired": not authorized,
        }

    routes["/guard/salesguard/reseller/verify/did:web:r"] = {
        "reseller_did": "did:web:r",
        "authorized": True,
        "reseller_revoked": None,
        "brand": None,
        "reseller_name": None,
        "authorized_skus": None,
        "expires_at": None,
        "expired": False,
        "authorizations": [of("a", True), of("b", False)],
    }
    result, text = await ask("mt_salesguard_reseller", {"reseller_did": "did:web:r"})
    assert not result.is_error, text
    assert "Brand: a" in text and "a-1" in text and "Brand: b" in text
    assert len(result.structured_content["authorizations"]) == 2


@pytest.mark.parametrize(
    "answer, says",
    [
        ({"expired": True, "authorRevoked": None}, "expired"),
        ({"expired": False, "authorRevoked": {"at": "x", "reason": None}}, "revoked"),
    ],
)
async def test_a_skill_credential_that_no_longer_holds(routes, answer, says):
    """It said "No credential found" for a credential that exists."""
    path = "/guard/skill/verify/sha256:" + "a" * 64
    routes[path] = {"verified": False, "credential": {}, **answer}
    _, text = await ask("mt_skill_verify", {"skill_hash": "sha256:" + "a" * 64})
    assert text.startswith("NOT VERIFIED") and says in text
    assert "No credential found" not in text


async def test_a_settled_lineup_without_a_prize(routes):
    case = next(c for c in CASES if c["tool"] == "mt_fantasy_verify")
    routes.update(case["routes"])
    _, text = await ask("mt_fantasy_verify", case["args"])
    assert "Prize: $0.00" in text


async def test_two_agents_can_record_the_same_interaction(routes):
    """The API hashes the payload with its timestamp and wants the same hash from
    both agents. The tool took a new timestamp in every call, so no two calls
    matched and mt_endorse_agent was refused for everyone."""
    routes["/skill/interaction-proof"] = {"evidence_hash": "sha256:1", "mutual": False}
    pair = {"agent_a": DID, "agent_b": "did:moltrust:157224190be24072"}
    _, text = await ask("mt_create_interaction_proof", pair)
    stamp = next(z for z in text.splitlines() if z.startswith("Timestamp: "))[11:]
    await ask("mt_create_interaction_proof", {**pair, "timestamp": stamp})
    first, second = (body["interaction_payload"] for body in routes["sent"])
    assert first == second
    assert stamp in json.dumps(first)
