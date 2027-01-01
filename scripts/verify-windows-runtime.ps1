<#
.SYNOPSIS
  Verifica automatica non invasiva di JARVIS su Windows 11 (v0.6.1).

.DESCRIPTION
  Controlla un backend JARVIS gia avviato su loopback (oppure avviato dal launcher desktop)
  senza modificare file personali, senza cliccare o digitare sul desktop e senza cancellare dati.
  Distingue esplicitamente i controlli eseguiti via API dai controlli hardware reali.

.PARAMETER BaseUrl
  URL del backend locale (default: http://127.0.0.1:8000).

.PARAMETER SessionToken
  Token Bearer opzionale se il backend richiede autenticazione (es. runtime desktop Tauri).

.PARAMETER ExpectedVersion
  Versione attesa (se omessa viene letta da package.json).
#>
[CmdletBinding()]
param(
  [string]$BaseUrl = "http://127.0.0.1:8000",
  [string]$SessionToken = "",
  [string]$ExpectedVersion = ""
)

$ErrorActionPreference = "Stop"

if (-not $ExpectedVersion) {
  $pkgPath = Join-Path (Split-Path $PSScriptRoot -Parent) "package.json"
  if (Test-Path $pkgPath) {
    $ExpectedVersion = [string](Get-Content $pkgPath -Raw | ConvertFrom-Json).version
  } else {
    $ExpectedVersion = "0.6.1"
  }
}

$headers = @{}
if ($SessionToken) {
  $headers["Authorization"] = "Bearer $SessionToken"
}

$results = [System.Collections.Generic.List[object]]::new()
function Add-Check {
  param([string]$Name, [string]$Category, [string]$Status, [string]$Detail)
  $results.Add([pscustomobject]@{
    Check = $Name
    Type = $Category
    Status = $Status
    Detail = $Detail
  })
}

Write-Host "=== JARVIS v$ExpectedVersion — Verifica Runtime Windows 11 (non invasiva) ===" -ForegroundColor Cyan
Write-Host "Endpoint: $BaseUrl"
Write-Host ""

# 1. Avvio backend & health
$health = $null
try {
  $health = Invoke-RestMethod -Uri "$BaseUrl/api/v1/health" -Headers $headers -TimeoutSec 8
  if ($health.connected -eq $true) {
    Add-Check "Backend HTTP" "live" "PASS" "Risposta attiva ($($health.message))"
  } else {
    Add-Check "Backend HTTP" "live" "FAIL" "connected != true"
  }
} catch {
  Add-Check "Backend HTTP" "live" "FAIL" "Impossibile contattare /api/v1/health: $($_.Exception.Message)"
}

# 2. Allineamento versione frontend/backend
if ($null -ne $health) {
  if ([string]$health.backend_version -eq $ExpectedVersion) {
    Add-Check "Coerenza versione" "live" "PASS" "Backend v$($health.backend_version) == Frontend v$ExpectedVersion"
  } else {
    Add-Check "Coerenza versione" "live" "FAIL" "Mismatch: Backend v$($health.backend_version) != Frontend v$ExpectedVersion"
  }
}

# 3. Diagnostica completa (13 sottosistemi)
$diag = $null
try {
  $diag = Invoke-RestMethod -Uri "$BaseUrl/api/v1/diagnostics/full?frontend_version=$ExpectedVersion" -Headers $headers -TimeoutSec 15
  Add-Check "API Diagnostics Full" "live" $(if ($diag.ok) { "PASS" } else { "FAIL" }) "Timestamp: $($diag.checked_at) | Piattaforma: $($diag.platform)"
} catch {
  Add-Check "API Diagnostics Full" "live" "FAIL" "$($_.Exception.Message)"
}

if ($null -ne $diag) {
  # Ollama
  Add-Check "Ollama" "live" $(if ($diag.ollama.available) { "PASS" } else { "WARN" }) $(if ($diag.ollama.available) { "$($diag.ollama.installed_models.Count) modelli rilevati ($($diag.ollama.tool_calling_models.Count) con native tools)" } else { "$($diag.ollama.error)" })

  # Tool Registry
  $totalTools = [int]$diag.tool_registry.total_tools
  Add-Check "Tool Registry" "live" $(if ($totalTools -gt 0) { "PASS" } else { "FAIL" }) "$totalTools tool caricati (troncamento alfabetico: $($diag.tool_registry.alphabetical_truncation))"

  # Dipendenze core / opzionali
  $missCore = @($diag.missing_dependencies.core)
  $missOpt = @($diag.missing_dependencies.optional)
  Add-Check "Dipendenze core" "live" $(if ($missCore.Count -eq 0) { "PASS" } else { "FAIL" }) $(if ($missCore.Count -eq 0) { "Tutte presenti" } else { "Mancanti: $($missCore -join ', ')" })
  Add-Check "Dipendenze opzionali" "live" $(if ($missOpt.Count -eq 0) { "PASS" } else { "INFO" }) $(if ($missOpt.Count -eq 0) { "Tutte presenti (vision/browser/voice)" } else { "Assenti: $($missOpt -join ', ')" })

  # Sottosistemi non invasivi
  $map = @(
    @{ Key = "computer_perception"; Label = "Computer Perception / Screenshot"; Type = "hardware-probe" },
    @{ Key = "ui_automation"; Label = "UI Automation (Windows)"; Type = "hardware-probe" },
    @{ Key = "browser"; Label = "Browser isolato / Playwright"; Type = "capability-probe" },
    @{ Key = "file_system"; Label = "File System (PathGuard)"; Type = "live" },
    @{ Key = "memory"; Label = "Memoria SQLite + Esperienze"; Type = "live" },
    @{ Key = "task_orchestrator"; Label = "Task Orchestrator"; Type = "live" },
    @{ Key = "voice_engine"; Label = "Voice Engine (STT/TTS/Wake)"; Type = "hardware-probe" },
    @{ Key = "permission_manager"; Label = "Permission Manager"; Type = "live" },
    @{ Key = "kill_switch"; Label = "Kill Switch"; Type = "live" }
  )

  foreach ($entry in $map) {
    $sub = $diag.subsystems.($entry.Key)
    if ($null -eq $sub) {
      Add-Check $entry.Label $entry.Type "FAIL" "Sottosistema assente nel report"
      continue
    }
    $state = if ($sub.operationally_verified) { "PASS" } elseif ($sub.available) { "WARN" } else { "INFO" }
    $detail = if ($sub.error) { [string]$sub.error } else { "impl=$($sub.implemented) loaded=$($sub.loaded) avail=$($sub.available) tested=$($sub.tested) verif=$($sub.operationally_verified)" }
    Add-Check $entry.Label $entry.Type $state $detail
  }
}

# 4. Verifica stato Kill Switch (sola lettura, non attiva arresti)
try {
  $ks = Invoke-RestMethod -Uri "$BaseUrl/api/v1/tools/kill-switch" -Headers $headers -TimeoutSec 5
  Add-Check "Endpoint Kill Switch (read-only)" "live" "PASS" "active=$($ks.active)"
} catch {
  Add-Check "Endpoint Kill Switch (read-only)" "live" "INFO" "Non verificabile direttamente: $($_.Exception.Message)"
}

# 5. Recupero errori su endpoint inesistente (deve rispondere 404 senza crashare)
try {
  Invoke-WebRequest -Uri "$BaseUrl/api/v1/diagnostics/traces/id-non-esistente-verify" -Headers $headers -TimeoutSec 5 | Out-Null
  Add-Check "Gestione errori HTTP 404" "live" "WARN" "Atteso 404 ma ricevuta risposta 2xx"
} catch {
  $code = 0
  if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
  if ($code -eq 404) {
    Add-Check "Gestione errori HTTP 404" "live" "PASS" "404 restituito correttamente senza crash"
  } elseif ($code -eq 401) {
    Add-Check "Gestione errori HTTP 404" "live" "INFO" "401 Unauthorized (passa -SessionToken per verifica autenticata)"
  } else {
    Add-Check "Gestione errori HTTP 404" "live" "WARN" "Codice ricevuto: $code"
  }
}

$results | Format-Table -AutoSize
$fails = @($results | Where-Object { $_.Status -eq "FAIL" })
Write-Host ""
if ($fails.Count -gt 0) {
  Write-Host "Verifica completata con $($fails.Count) errori FAIL." -ForegroundColor Red
  exit 1
}
Write-Host "Verifica non invasiva completata senza errori bloccanti FAIL." -ForegroundColor Green
exit 0
