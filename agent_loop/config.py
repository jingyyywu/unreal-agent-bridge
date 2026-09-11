import os
from dotenv import load_dotenv
load_dotenv()
API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
if not API_KEY:
    raise SystemExit("OPENROUTER_API_KEY is not set: copy agent_loop/.env.example to agent_loop/.env and put your "
                     "OpenRouter key in it (the MCP path does not need one)")
MODEL = "openai/gpt-4.1-mini"
# The capability catalog is the current project's (<Project>/Saved/AgentBridge/catalog);
# bridge/catalog.py asks the editor where that is. AGENTBRIDGE_CATALOG overrides it.