import pytest
from mcp.server.mcpserver.exceptions import ToolError

from moltrust_mcp_server.server import mcp


class _Tool:
    """A registered tool whose `fn` returns the text of the answer. The fields
    next to the text are tested in test_structured_answers.py."""

    def __init__(self, tool):
        self._tool = tool
        self.description = tool.description
        self.run = tool.run

    async def fn(self, **kwargs) -> str:
        answer = await self._tool.fn(**kwargs)
        return answer if isinstance(answer, str) else answer.content[0].text


class _Tools:
    def __getitem__(self, name: str) -> _Tool:
        return _Tool(mcp._tool_manager._tools[name])


TOOLS = _Tools()


async def refusal(call) -> str:
    """The text of a call the tool has to refuse. A returned text fails the test."""
    with pytest.raises(ToolError) as caught:
        await call
    return str(caught.value)


@pytest.fixture(autouse=True)
def _no_auto_register(monkeypatch):
    """No test may register a real DID; tests of the registration opt back in."""
    monkeypatch.setenv("MOLTRUST_NO_AUTO_REGISTER", "1")
