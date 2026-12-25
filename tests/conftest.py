import pytest
from mcp.server.fastmcp.exceptions import ToolError


async def refusal(call) -> str:
    """The text of a call the tool has to refuse. A returned text fails the test."""
    with pytest.raises(ToolError) as caught:
        await call
    return str(caught.value)


@pytest.fixture(autouse=True)
def _no_auto_register(monkeypatch):
    """No test may register a real DID; tests of the registration opt back in."""
    monkeypatch.setenv("MOLTRUST_NO_AUTO_REGISTER", "1")
