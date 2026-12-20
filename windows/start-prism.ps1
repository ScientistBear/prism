<#
  Start Prism in the background (or reuse the one that's running) and open it in the browser.
  The Prism shortcut and Prism.bat run this.

  -NoBrowser   just start it
  -NoDialog    report problems in the console instead of a message box (for scripts)
  -Port <n>    another port (default 8420, or PRISM_PORT)
#>
param([switch]$NoBrowser, [switch]$NoDialog, [int]$Port = 0)

$Root = Split-Path -Parent $PSScriptRoot
if (-not $Port) { $Port = if ($env:PRISM_PORT) { [int]$env:PRISM_PORT } else { 8420 } }
$Url = "http://127.0.0.1:$Port"
$Log = Join-Path $Root "data\logs\prism.log"
$Py = Join-Path $Root ".venv\Scripts\python.exe"

function Up {
  try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 "$Url/api/ping" | Out-Null; return $true } catch { return $false }
}

function Tell($text) {
  if ($NoDialog) { Write-Host $text; return }
  Add-Type -AssemblyName System.Windows.Forms
  [System.Windows.Forms.MessageBox]::Show($text, "Prism") | Out-Null
}

if (-not (Up)) {
  if (-not (Test-Path $Py)) {
    Tell "Prism isn't set up yet. Run Install-Prism.bat in the Prism folder first."
    exit 1
  }
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Log) | Out-Null
  Add-Content -Path $Log -Value "`r`n==== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') starting Prism ===="
  # UTF-8 everywhere, whatever language Windows is set to (Prism and the engines it starts)
  $env:PYTHONUTF8 = "1"
  # a hidden console: the engines and tools Prism runs share it, so no windows flash up
  Start-Process -FilePath $Py -ArgumentList @("`"$Root\run.py`"", "--port", "$Port", "--log", "`"$Log`"") `
    -WorkingDirectory $Root -WindowStyle Hidden
  $ok = $false
  for ($i = 0; $i -lt 180; $i++) {
    Start-Sleep -Milliseconds 500
    if (Up) { $ok = $true; break }
  }
  if (-not $ok) {
    Tell "Prism didn't start. Its log is $Log"
    exit 1
  }
}
if (-not $NoBrowser) { Start-Process $Url }
