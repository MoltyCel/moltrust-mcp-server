"""Every tool calls a route the public API documents.

`mt_issue_badge` posted to /identity/badge/issue, which the API does not have
(405), and `mt_register_seed` to /swarm/seed, which only the operator can use and
which the API leaves out of its OpenAPI document (ops
FIX-MCP-TOTE-WERKZEUGE-1223). Neither could work for anyone who installed the
package.

api_routes.json is recorded from the live document, so a tool for a new route
needs a new recording:

    curl -s https://api.moltrust.ch/openapi.json | python3 tests/test_routes_exist.py
"""

import ast
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).parent
SERVER = HERE.parent / "src" / "moltrust_mcp_server" / "server.py"
ROUTES = HERE / "api_routes.json"
METHODS = {"get", "post", "put", "patch", "delete"}

# MoltGuard is a service of its own behind this prefix. The OpenAPI document of
# the API names only some of its routes, so they are not checked here.
GUARD = "{GUARD_PREFIX}"


def shape(path):
    """/a/{did} and /a/{agent_did} are the same route."""
    return re.sub(r"\{[^}]*\}", "{}", path)


def called_routes(source):
    """(method, path, line) of every client.http.<method>(...) in the source.

    A path that is not written out in the call comes back as None, so that it
    fails the test and is not skipped.
    """
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        owner = node.func.value
        if node.func.attr not in METHODS or getattr(owner, "attr", None) != "http":
            continue
        arg = node.args[0] if node.args else None
        path = None
        if isinstance(arg, ast.Constant):
            path = arg.value
        elif isinstance(arg, ast.JoinedStr):
            path = "".join(
                p.value if isinstance(p, ast.Constant) else "{" + ast.unparse(p.value) + "}"
                for p in arg.values
            )
        yield node.func.attr.upper(), path, node.lineno


def missing(source):
    known = {(m, shape(p)) for m, p in json.loads(ROUTES.read_text())["routes"]}
    return [
        (method, path, line)
        for method, path, line in called_routes(source)
        if path is None
        or (not path.startswith(GUARD) and (method, shape(path)) not in known)
    ]


def test_every_tool_calls_a_documented_route():
    assert missing(SERVER.read_text()) == []


def test_the_reader_finds_the_calls():
    """A reader that finds nothing would pass the test above."""
    calls = list(called_routes(SERVER.read_text()))
    assert len(calls) >= 40
    assert any(path and path.startswith(GUARD) for _, path, _ in calls)


def test_dead_routes_and_a_computed_path_are_reported():
    source = (
        'client.http.post("/identity/badge/issue", json={})\n'
        'client.http.post("/swarm/seed", json={})\n'
        "client.http.get(path)\n"
        'client.http.get(f"/identity/badge/{did}")\n'
    )
    assert [line for _, _, line in missing(source)] == [1, 2, 3]


def record(doc):
    routes = sorted([m.upper(), p] for p, ops in doc["paths"].items() for m in ops if m in METHODS)
    lines = ",\n".join("    " + json.dumps(r) for r in routes)
    source = json.dumps("https://api.moltrust.ch/openapi.json")
    ROUTES.write_text(f'{{\n  "source": {source},\n  "routes": [\n{lines}\n  ]\n}}\n')


if __name__ == "__main__":
    record(json.load(sys.stdin))
