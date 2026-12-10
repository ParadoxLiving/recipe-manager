# Agent instructions

## Agent API (shared library)

Bearer-token access for scripts, other services and agents, and health checks, come from the
shared agent API library, not from code written in this repo. Don't write another token
loader, Bearer check or health route here.

- Contract: `E:\Development\Agent-API\repos\agent-api\SPEC.md`. Agent routes live under
  `/api/agent/`: `GET /api/agent/health` (no auth) and `GET /api/agent/status` (Bearer). The
  token comes from `<APP>_AGENT_TOKEN` or `<data dir>/agent-token.txt` (gitignored, never
  logged or committed).
- Python: `paradox_agent_api` (`AgentToken`, adapters `.fastapi`, `.flask`, `.stdlib`, and
  `AgentClient` for calling Nexus or another app). Node: `@paradox/agent-api`. Install and
  usage: `E:\Development\Agent-API\repos\agent-api\README.md`.
- If this repo already has its own token or health code, move it to the library when you
  next touch it, following its row in `E:\Development\Agent-API\repos\agent-api\ADOPTION.md`
  (apps with scoped per-user tokens keep them and only add `/api/agent/health`). Old health
  paths stay as aliases until their callers move.
- A change the library needs goes into the library (its own repo and AGENTS.md), not a local
  copy.
