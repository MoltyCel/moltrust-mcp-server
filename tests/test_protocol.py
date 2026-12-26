"""What a client meets on the wire: both protocol versions, the error codes, and a
reason in every refusal (ops MCP-V2-1225, FIX-MCP-METHODENFEHLER-1225)."""

import json

import httpx
import pytest
from mcp import Client

from moltrust_mcp_server.server import PACKAGE_VERSION, mcp

from .test_refusals_are_errors import CALLS

MODERN = "2026-07-28"
LEGACY = "2025-11-25"


@pytest.fixture
async def rpc():
    """Sends one JSON-RPC message to the HTTP app the way the hosted endpoint runs."""
    app = mcp.streamable_http_app(stateless_http=True)
    transport = httpx.ASGITransport(app=app)

    async def send(method: str, params: dict, **headers) -> dict:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as http:
            answer = await http.post(
                "/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                headers={"Accept": "application/json, text/event-stream", **headers},
            )
        data = [z[5:] for z in answer.text.splitlines() if z.startswith("data:")]
        return json.loads(data[-1] if data else answer.text)

    async with app.router.lifespan_context(app):
        yield send


async def test_a_new_client_speaks_the_new_version():
    async with Client(mcp) as client:
        assert client.protocol_version == MODERN
        assert len((await client.list_tools()).tools) == len(CALLS)


async def test_an_old_client_gets_the_version_it_knows(rpc):
    async with Client(mcp, mode="legacy") as client:
        assert client.protocol_version == LEGACY
        assert len((await client.list_tools()).tools) == len(CALLS)
    hello = {"capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}
    for version in ("2025-06-18", LEGACY):
        answer = await rpc("initialize", {"protocolVersion": version, **hello})
        assert answer["result"]["protocolVersion"] == version
        assert answer["result"]["serverInfo"]["version"] == PACKAGE_VERSION


async def test_discover_names_the_new_version(rpc):
    meta = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientInfo": {"name": "t", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    headers = {"MCP-Protocol-Version": MODERN, "Mcp-Method": "server/discover"}
    answer = await rpc("server/discover", {"_meta": meta}, **headers)
    assert MODERN in json.dumps(answer["result"]), answer


async def test_an_unknown_method_is_not_found(rpc):
    """The old library answered -32602, so a client could not tell the two apart."""
    assert (await rpc("grid/unknown_method", {}))["error"]["code"] == -32601


async def test_wrong_parameters_stay_invalid_params(rpc):
    assert (await rpc("tools/call", {"arguments": {}}))["error"]["code"] == -32602


@pytest.fixture
def silence(monkeypatch):
    async def fail(self, request):
        raise httpx.ConnectError("All connection attempts failed", request=request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)
    monkeypatch.setenv("MOLTRUST_API_KEY", "mt_test_key")


async def test_an_api_that_does_not_answer_is_named_as_the_reason(silence):
    """The library passes on the text of a ToolError only. Without one the caller
    would read "Error executing tool" and nothing else."""
    wrong = []
    async with Client(mcp) as client:
        for name, sets in CALLS.items():
            for args in sets:
                result = await client.call_tool(name, args)
                text = result.content[0].text
                if not (result.is_error and "did not answer" in text and "Next step: " in text):
                    wrong.append((name, text))
    assert wrong == []


async def test_a_write_without_an_answer_is_not_repeated_blindly(silence):
    async with Client(mcp) as client:
        write = await client.call_tool("moltrust_credits", CALLS["moltrust_credits"][2])
        read = await client.call_tool("moltrust_credits", CALLS["moltrust_credits"][0])
    assert "may have taken effect" in write.content[0].text
    assert "may have taken effect" not in read.content[0].text


async def test_an_argument_that_fits_no_url_is_named(silence):
    async with Client(mcp) as client:
        result = await client.call_tool("moltguard_score", {"address": "0x\n"})
    text = result.content[0].text
    assert result.is_error and "cannot be part of a URL" in text, text
