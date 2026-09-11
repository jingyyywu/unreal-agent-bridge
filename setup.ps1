# One-time setup of the agent side (run once after cloning, from the repository root):
#
#   .\setup.ps1              # venv + packages + the embedding model
#   .\setup.ps1 -NoModel     # venv + packages only (intent search then runs BM25 without embeddings)
#
# Creates agent_loop\.venv, installs agent_loop\requirements.txt and the MCP
# server package into it, and downloads the ONNX sentence-embedding model into
# the plugin's Content\Python\models folder (about 90 MB, from Hugging Face).
# The editor side (enable the plugin, Python Developer Mode, the catalog scan)
# is done in the editor: Window > Agent Bridge Monitor > "Prepare catalog".
param([switch]$NoModel)
$ErrorActionPreference = "Stop"
$repo = $PSScriptRoot
$venv = Join-Path $repo "agent_loop\.venv"
$py = Join-Path $venv "Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Host "creating the virtual environment at $venv"
    python -m venv $venv
}
& $py -m pip install --upgrade pip | Out-Host
& $py -m pip install -r (Join-Path $repo "agent_loop\requirements.txt") | Out-Host
& $py -m pip install "mcp[cli]" | Out-Host
if (-not $NoModel) {
    Write-Host "fetching the embedding model into plugin\AgentBridge\Content\Python\models"
    & $py (Join-Path $repo "bridge\retrieval.py") fetch-onnx | Out-Host
}
$envFile = Join-Path $repo "agent_loop\.env"
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $repo "agent_loop\.env.example") $envFile
    Write-Host "NOTE: created agent_loop\.env from .env.example. The bundled loop and the Monitor's built-in agent need your"
    Write-Host "      OpenRouter key in it (OPENROUTER_API_KEY=...); the MCP path does not."
}
Write-Host ""
Write-Host "Agent side ready: $py"
Write-Host "Next: enable the plugin in your project, turn on Python Developer Mode, restart the editor,"
Write-Host "open Window > Agent Bridge Monitor and click 'Prepare catalog'. Then register bridge\mcp_server.py with your MCP client."
