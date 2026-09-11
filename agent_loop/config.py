import os
from dotenv import load_dotenv
load_dotenv()
API_KEY = os.environ["OPENROUTER_API_KEY"]
MODEL = "openai/gpt-4.1-mini"
# The capability catalog is the current project's (<Project>/Saved/AgentBridge/catalog);
# bridge/catalog.py asks the editor where that is. AGENTBRIDGE_CATALOG overrides it.