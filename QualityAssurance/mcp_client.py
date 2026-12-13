"""A minimal MCP client for the running app's /api/mcp endpoint (CORE-35).

Standard library only, so the suite needs nothing beyond requirements.txt. The server is
stateless Streamable HTTP with JSON responses, so every call is one POST of a JSON-RPC
request and one JSON reply; there is no session to open first.

    client = McpClient(token)
    client.call("get_overview")                  # a tool's return value
    client.call_error("generate_drafts", ...)    # a tool's error text
    client.status("tools/list")                  # just the HTTP status (401 checks)
"""
from __future__ import annotations

import itertools
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import config

MCP_URL = f"{config.API_URL}/api/mcp"
ACCEPT = "application/json, text/event-stream"
_ids = itertools.count(1)

#: The start of the app's answer when a token goes over AFTERCARE_MCP_RATE_LIMIT
#: (BackEnd mcp_server/context.py MCP_LIMITED; 120 a minute per token by default).
MCP_LIMITED = "Too many requests from this assistant"
#: How long raw_call waits before trying a limited call again, and how many times.
LIMITED_WAIT_S = 20
LIMITED_RETRIES = 3


class McpError(AssertionError):
    """A JSON-RPC error, or an HTTP status other than 200."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - urllib API
        return None


_no_redirect = urllib.request.build_opener(_NoRedirect)


def http(method: str, url: str, *, data: bytes | None = None, headers: dict | None = None,
         follow_redirects: bool = True, timeout: float | None = None) -> tuple[int, dict, bytes]:
    """(status, headers, body) for one request. Never raises on an HTTP error status."""
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    opener = urllib.request.urlopen if follow_redirects else _no_redirect.open
    try:
        with opener(request, timeout=timeout or config.LLM_TIMEOUT / 1000) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers or {}), error.read()


def post_form(url: str, fields: dict) -> tuple[int, dict]:
    status, _, body = http("POST", url, data=urllib.parse.urlencode(fields).encode(),
                           headers={"Content-Type": "application/x-www-form-urlencoded"})
    return status, json.loads(body or b"{}")


def post_json(url: str, payload: dict) -> tuple[int, dict]:
    status, _, body = http("POST", url, data=json.dumps(payload).encode(),
                           headers={"Content-Type": "application/json"})
    return status, json.loads(body or b"{}")


def mcp_status(token: str | None = None) -> int:
    """The HTTP status of a bare tools/list: 404 (MCP off), 401 (no/bad token) or 200."""
    headers = {"Content-Type": "application/json", "Accept": ACCEPT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps({"jsonrpc": "2.0", "id": 0, "method": "tools/list"}).encode()
    status, _, _ = http("POST", MCP_URL, data=body, headers=headers, timeout=30)
    return status


def text_of(result: dict) -> str:
    return " ".join(block.get("text", "") for block in result.get("content", []))


def payload(result: dict) -> Any:
    structured = result.get("structuredContent")
    if structured is not None:
        return structured["result"] if set(structured) == {"result"} else structured
    text = text_of(result)
    try:
        return json.loads(text)
    except ValueError:
        return text


class McpClient:
    def __init__(self, token: str, url: str = MCP_URL):
        self.token = token
        self.url = url

    def rpc(self, method: str, params: dict | None = None) -> dict:
        body = json.dumps({"jsonrpc": "2.0", "id": next(_ids), "method": method,
                           "params": params or {}}).encode()
        status, headers, raw = http("POST", self.url, data=body, headers={
            "Content-Type": "application/json", "Accept": ACCEPT,
            "Authorization": f"Bearer {self.token}",
        })
        if status != 200:
            raise McpError(f"{method}: HTTP {status} {raw[:300]!r} "
                           f"(WWW-Authenticate: {headers.get('WWW-Authenticate')})")
        reply = json.loads(raw)
        if "error" in reply:
            raise McpError(f"{method}: {reply['error']}")
        return reply["result"]

    # ---- tools ---------------------------------------------------------------

    def raw_call(self, tool: str, **arguments) -> dict:
        """One tool call. If the app's per-token limit refuses it, wait and send it again.

        A full run makes a few hundred calls with one token, so the later tests can
        reach the limit. A limited call did nothing, so sending it again is safe.
        """
        for _ in range(LIMITED_RETRIES):
            result = self.rpc("tools/call", {"name": tool, "arguments": arguments})
            if not (result.get("isError") and MCP_LIMITED in text_of(result)):
                return result
            time.sleep(LIMITED_WAIT_S)
        return self.rpc("tools/call", {"name": tool, "arguments": arguments})

    def call(self, tool: str, **arguments) -> Any:
        result = self.raw_call(tool, **arguments)
        if result.get("isError"):
            raise McpError(f"{tool} failed: {text_of(result)}")
        return payload(result)

    def call_error(self, tool: str, **arguments) -> str:
        result = self.raw_call(tool, **arguments)
        if not result.get("isError"):
            raise McpError(f"{tool} was expected to fail but returned {payload(result)!r}")
        return text_of(result)

    def tool_names(self) -> set[str]:
        return {tool["name"] for tool in self.rpc("tools/list")["tools"]}

    # ---- prompts and resources ---------------------------------------------------

    def prompt_names(self) -> set[str]:
        return {prompt["name"] for prompt in self.rpc("prompts/list")["prompts"]}

    def get_prompt(self, name: str, **arguments) -> str:
        result = self.rpc("prompts/get", {"name": name, "arguments": arguments})
        return " ".join(message["content"]["text"] for message in result["messages"])

    def read_resource(self, uri: str) -> str:
        return self.rpc("resources/read", {"uri": uri})["contents"][0].get("text", "")
