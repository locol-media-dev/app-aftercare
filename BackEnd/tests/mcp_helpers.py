"""Driving the real MCP catalogue over HTTP in tests (CORE-36 … CORE-42).

`mcp` fixture (in conftest.py): MCP on, the app's lifespan run so the server is built
with every handler module, one registered user and a token with all three scopes.

    def test_x(mcp):
        result = mcp.call("get_overview")            # the tool's return value
        error = mcp.call_error("generate_drafts", project_id="p")   # its error text
"""

import itertools
import json

ACCEPT = "application/json, text/event-stream"
_ids = itertools.count(1)


class McpClient:
    def __init__(self, http, user_id, token):
        self.http = http
        self.user_id = user_id
        self.token = token

    def rpc(self, method, params=None, token=None):
        headers = {"Accept": ACCEPT, "Content-Type": "application/json",
                   "Authorization": f"Bearer {token or self.token}"}
        body = {"jsonrpc": "2.0", "id": next(_ids), "method": method, "params": params or {}}
        response = self.http.post("/api/mcp", json=body, headers=headers)
        assert response.status_code == 200, response.text
        return response.json()

    def raw_call(self, tool, **arguments):
        return self.rpc("tools/call", {"name": tool, "arguments": arguments})["result"]

    def call(self, tool, **arguments):
        result = self.raw_call(tool, **arguments)
        assert not result.get("isError"), text_of(result)
        return payload(result)

    def call_error(self, tool, **arguments) -> str:
        result = self.raw_call(tool, **arguments)
        assert result.get("isError"), f"{tool} succeeded: {result}"
        return text_of(result)

    def read_resource(self, uri):
        contents = self.rpc("resources/read", {"uri": uri})["result"]["contents"]
        return contents[0].get("text")

    def tool_names(self, token=None):
        return {t["name"] for t in self.rpc("tools/list", token=token)["result"]["tools"]}


def text_of(result):
    return " ".join(block.get("text", "") for block in result.get("content", []))


def payload(result):
    structured = result.get("structuredContent")
    if structured is not None:
        if set(structured) == {"result"}:
            return structured["result"]
        return structured
    text = text_of(result)
    try:
        return json.loads(text)
    except ValueError:
        return text
