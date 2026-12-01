"""The MCP interface: App Aftercare for AI assistants (CORE-32 … CORE-43).

An MCP server inside BackEnd, served at /api/mcp over Streamable HTTP, stateless. Tools
call the same module functions the REST routes call, as the token's user, so tenancy
works exactly as it does for REST: one ContextVar, one user file per call.

    auth.py      assistant token → principal (the SDK's bearer auth calls it)
    context.py   @user_tool: the one decorator every tool, prompt and resource wears
    runtime.py   builds the server at startup, dispatches /api/mcp to it
    *_tools.py   the tools, grouped by story

main.py imports runtime (and with it the SDK) unconditionally, for its dispatcher. No
handler module is loaded and no server is built unless AFTERCARE_MCP_ENABLED is on at
startup; while it is off, the dispatcher answers /api/mcp with a 404.
"""
