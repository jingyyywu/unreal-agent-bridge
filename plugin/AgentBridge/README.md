# Agent Bridge (Unreal plugin)

Lets AI agents drive your Unreal editor: executes Python sent over a local TCP
channel (127.0.0.1:55557, loopback only -- nothing outside your machine can
connect), and provides a Blueprint-authoring function library
(`AgentBridgeBPLibrary`: create Blueprints, add variables, place nodes, wire
pins, set pin defaults, compile).

## Install (end users, BP-only projects welcome)

1. Copy the `AgentBridge` folder into your project's `Plugins/` folder
   (create it if missing). Prebuilt binaries must match your engine version.
2. Open the project -> Edit -> Plugins -> search "Agent Bridge" -> Enable ->
   restart. The dependency (Python Editor Script Plugin) enables automatically.
3. Verify: Output Log shows `AgentBridge listening on 127.0.0.1:55557`.
4. Agent side: install the companion MCP server (see the project repo) and
   ask your agent to call `unreal_ping` -> "pong".

Optional: generate the local API catalog once (typed reference the agent uses)
-- Output Log, switch `Cmd` to `Python`, run:

    import agent_bridge_scan; agent_bridge_scan.run()

Output lands in `<Project>/Saved/AgentBridge/catalog/`.

## Safety

- Loopback only; one connection = one request; no network exposure.
- The agent-side conventions require dry-runs + confirmation for destructive
  operations and transaction-wrapped (Ctrl+Z-able) batch edits, but the channel
  itself executes whatever Python it is sent: only pair it with an agent you
  trust, and keep your project under source control.

## Building from source (developers)

Requires a C++-enabled project (or `RunUAT BuildPlugin`) and VS 2022. See the
project repo for the development workflow.

Project & docs: https://github.com/jingyyywu/unreal-agent-bridge (MIT)
