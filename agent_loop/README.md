# agent_loop

A minimal, hand-written agent loop that drives Unreal through the same
catalog and bridge that Claude Code uses. Purpose: prove the harness is
runtime-agnostic (sprint project A).

## Daily start

```
cd <repo>\agent_loop
.\.venv\Scripts\Activate.ps1
```

The prompt shows `(.venv)` when the environment is active. `deactivate` leaves it.

## One-time setup

From the repository root, `.\setup.ps1` creates this folder's `.venv`,
installs `requirements.txt` and the MCP server package, and fetches the
embedding model. By hand, the equivalent is:

```
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

API key lives in `agent_loop\.env` (gitignored; `.env.example` is the template), one line:
`OPENROUTER_API_KEY=...`. `config.py` loads it with `python-dotenv`.

Check key and network any time: `python smoke.py` -> prints `pong`.

## Files

| File | Who wrote it | Role |
|---|---|---|
| `config.py` | the author | model name, API key loading (the catalog is the project's, located through `bridge/catalog.py`) |
| `llm.py` | an AI assistant, reviewed by the author (read and retold) | `chat(messages, tools)` -> assistant message; the only file that touches the provider SDK |
| `tools.py` | the author | tool registry: three tools, their JSON schemas, `dispatch(name, args)` |
| `loop.py` | the author | the agent loop |
| `run.py` | an AI assistant, reviewed by the author | entry point: `python run.py "task"` |
| `smoke.py` | an AI assistant, reviewed by the author | connectivity check |
| `logs/` | - | one trace file per run |
| `requirements.txt` | - | `pip install -r requirements.txt` |

## Notes

- Always run the loop from `.venv`; the system Python may carry packages
  that conflict with the pinned ones.
