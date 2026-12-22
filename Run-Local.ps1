# Use one process per role. This launcher loads model settings only.
param([Parameter(Mandatory)][ValidateSet("api","worker","verify","workercheck")][string]$Role,
      [string]$NexusRoot=$env:RELAY_NEXUS_ROOT, [switch]$Nexus06)
$ErrorActionPreference = "Stop"
$work = (Resolve-Path (Join-Path $PSScriptRoot "../../work")).Path
$python = Join-Path $work "relay-venv/Scripts/python.exe"
$env:DATABASE_URL = "sqlite:///" + $work.Replace('\','/') + "/relay-user-demo.db"
$runtime = Join-Path $work "wasi-python"
if (Test-Path -LiteralPath (Join-Path $runtime "python.wasm")) {
  $env:RELAY_WASI_ROOT=$runtime
}
if (Test-Path (Join-Path $work "relay-venv/Lib/site-packages/win32/win32job.pyd")) { $env:RELAY_WINDOWS_CODING="1"; $env:RELAY_CODING_TOKENS="220000" }
$allowed = @(
  "RELAY_WINDOWS_CODING","RELAY_CODING_WALL","RELAY_CODING_DECISIONS","RELAY_CODING_TOKENS",
  "RELAY_TOKENIZER_FILES","RELAY_CONTEXT_WINDOWS","RELAY_CONTEXT_OVERHEAD","RELAY_CONTEXT_THRESHOLDS","RELAY_MEMORY_BUDGET",
  "RELAY_MODEL_MODE","RELAY_MODEL_API_KEY","RELAY_MODEL_BASE_URL","RELAY_MODEL","RELAY_LOCAL_OLLAMA","RELAY_MCP_SERVERS",
  "RELAY_MAX_TOKENS","RELAY_MAX_RUN_COST","RELAY_CONTEXT_LIMIT","RELAY_COST_PER_MILLION_TOKENS",
  "RELAY_RUN_SECONDS","RELAY_MAX_STEPS","RELAY_MAX_DECISIONS","RELAY_MAX_ATTEMPTS","RELAY_MAX_CORRECTIONS",
  "RELAY_AGENT_PROFILE","RELAY_MAX_REPLANS","RELAY_APPROVAL_SECONDS","RELAY_MODEL_FALLBACKS","RELAY_MEMORY_MODE",
  "ORCAROUTER_API_KEY","OPENROUTER_API_KEY","ZAI_API_KEY","GROQ_API_KEY","MISTRAL_API_KEY",
  "CLOUDFLARE_API_TOKEN","CLOUDFLARE_ACCOUNT_ID","COHERE_API_KEY","NVIDIA_API_KEY",
  "CEREBRAS_API_KEY","AI_GATEWAY_API_KEY"
)
foreach ($line in (Get-Content -LiteralPath (Join-Path $PSScriptRoot ".env"))) {
  if ($line -match '^([A-Z0-9_]+)=(.*)$' -and $allowed -contains $Matches[1]) {
    [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim().Trim('"').Trim("'"), "Process")
  }
}
if ($NexusRoot) {
  $settings=Get-Content -Raw -LiteralPath (Join-Path $NexusRoot "work/relay-nexus/settings.json") | ConvertFrom-Json
  $registration=$settings.registration
  $registration | Add-Member -NotePropertyName command -NotePropertyValue $python -Force
  $bridge=(Resolve-Path (Join-Path $NexusRoot "outputs/relay-nexus/bridge.py")).Path
  if ($Nexus06) {
    $bridge=(Resolve-Path (Join-Path $NexusRoot "outputs/nexus-0.6/integrations/bridge.py")).Path
    $readers=@{
      open_result="Open the retained source document using evidence_id."
      find_text="Find a literal term in a retained document using evidence_id."
      get_evidence="Get the full quoted passage using evidence_id."
    }
    foreach ($name in $readers.Keys) {
      $registration.tools | Add-Member -NotePropertyName $name -NotePropertyValue @{
        name=$name; description=$readers[$name]; read_only=$true
      } -Force
    }
  }
  $registration | Add-Member -NotePropertyName args -NotePropertyValue @($bridge) -Force
  $registry=@()
  if ($env:RELAY_MCP_SERVERS) { $registry=@($env:RELAY_MCP_SERVERS | ConvertFrom-Json) }
  $registry+=@($registration)
  $env:RELAY_MCP_SERVERS=ConvertTo-Json -InputObject $registry -Depth 12 -Compress
  if ($Role -ne 'api') {
    $env:RELAY_MCP_SECRET_NEXUS_READ=$settings.reader
    $env:RELAY_MCP_SECRET_NEXUS_ADMIN=$settings.admin
  }
}
$env:PYTHONUTF8='1'
Push-Location (Join-Path $PSScriptRoot "backend")
try {
  if ($Role -eq "api") {
    & $python -m uvicorn relay.api:app --host 127.0.0.1 --port 18776 --no-access-log
  } elseif ($Role -eq "worker") {
    & $python -m relay.worker
  } else {
    $check=if ($Role -eq "verify") {"verify.py"} else {"worker_check.py"}
    Get-Content -LiteralPath (Join-Path $NexusRoot "outputs/relay-nexus/$check") -Raw | & $python -
  }
  if ($LASTEXITCODE) { throw "Relay $Role exited with code $LASTEXITCODE" }
} finally {
  Pop-Location
}
