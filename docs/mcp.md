# Using Locol from your AI assistant (MCP)

Locol Content AI can be used from an AI assistant such as Claude through the
[Model Context Protocol](https://modelcontextprotocol.io) (MCP). The assistant can catch
you up on your campaigns, help with your surveys, plan a series and draft posts, working
as you, with the access you give it.

**Nothing is ever posted for you**, by the app or by an assistant. Every skill ends at a
finished draft for you to copy to your channel.

The MCP interface is off unless `LOCOL_MCP_ENABLED` is set. Docker Compose turns it on;
in Kubernetes the operator does ([deploy-k8s.md](./deploy-k8s.md)).

## 1. Connecting an assistant

1. In the web app, open **⚙️ Settings and Tools → 🔌 Connect an AI assistant**.
2. Give the token a name ("Claude on my laptop"), choose what it may do, and pick when it
   expires:
   - **Read**: see your surveys, campaigns, ideas, drafts and voices.
   - **Edit**: save survey answers, ideas, drafts and voices.
   - **Generate (uses AI credit)**: story ideas, post ideas, drafts and voice analysis.
3. Press **Create token**. The token is shown **once**. Copy it straight into your
   assistant's configuration, using the snippet the page gives you.
4. The MCP URL is your API address followed by `/api/mcp`, for example
   `http://localhost:8000/api/mcp` on a Compose install.

The page lists your tokens with when each was last used. **Revoke** stops a token at once.
A user may hold up to 10 live tokens (`LOCOL_MCP_MAX_TOKENS_PER_USER`).

### How tokens are kept

- Tokens look like `lca_…`. Only a SHA-256 of each is stored, in the shared database
  ([assistant_tokens.py](../BackEnd/src/assistant_tokens.py)).
- They are accepted at `/api/mcp` only, never by the REST API the web app uses.
- Only a logged-in browser session can create or revoke them, so an assistant can't give
  itself more access.
- A held account ([plugins.md §8](./plugins.md#8-holds-and-redeem-links)) can't use its
  tokens.

## What this doesn't do

- It never posts, schedules or sends content anywhere.
- It doesn't expose LLM keys, channel or prompt-template editing, or account settings.
  Those stay in **⚙️ Config Manager**.
- A stolen token works until it expires or is revoked. Treat it like a password.
