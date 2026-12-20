<#
  Sets Prism up on Windows: Python and Prism's packages (with uv), a Prism shortcut on the desktop
  and in the Start menu, and, if you want this computer to run models itself, Ollama.

  Run it from the Prism folder:  Install-Prism.bat   (or: powershell -ExecutionPolicy Bypass -File windows\install.ps1)

  -Engines     also install Ollama (with winget) without asking
  -NoEngines   don't ask about engines (a computer that borrows another computer's GPU needs none)
  -NoShortcuts don't make shortcuts
#>
param([switch]$Engines, [switch]$NoEngines, [switch]$NoShortcuts)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Say($text) { Write-Host "  $text" }
function Step($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }

Write-Host ""
Write-Host "  Prism for Windows" -ForegroundColor Magenta
Write-Host "  $Root"

# ---------------------------------------------------------------- uv (installs Python and the packages)
Step "Python"
$uv = Get-Command uv -ErrorAction SilentlyContinue
if ($uv) { $uv = $uv.Source }
foreach ($cand in @("$env:USERPROFILE\.local\bin\uv.exe", "$env:USERPROFILE\.cargo\bin\uv.exe")) {
  if (-not $uv -and (Test-Path $cand)) { $uv = $cand }
}
if (-not $uv) {
  Say "Installing uv (it downloads Python for Prism; nothing else on your computer changes)..."
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
  foreach ($cand in @("$env:USERPROFILE\.local\bin\uv.exe", "$env:USERPROFILE\.cargo\bin\uv.exe")) {
    if (-not $uv -and (Test-Path $cand)) { $uv = $cand }
  }
  if (-not $uv) { throw "uv didn't install. See https://docs.astral.sh/uv/ and run this again." }
}
Say "uv: $uv"

$py = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
  Say "Making Prism's Python environment (.venv)..."
  & $uv venv .venv -p 3.11
  if ($LASTEXITCODE -ne 0) { throw "Couldn't make the Python environment." }
}
Say "Installing Prism's packages..."
& $uv pip install --python $py -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Installing the packages failed (see above)." }

# ---------------------------------------------------------------- engines (only for running models here)
Step "Engines"
$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollama -and (Test-Path "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe")) { $ollama = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" }
if ($ollama) {
  Say "Ollama is installed."
} elseif (-not $NoEngines) {
  $want = $Engines
  if (-not $want) {
    Say "Ollama runs chat models on this computer's graphics card."
    Say "Skip it if this computer will borrow another computer's GPU (Settings > Borrow a GPU)."
    $answer = Read-Host "  Install Ollama now? [y/N]"
    $want = $answer -match '^(y|yes)$'
  }
  if ($want) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
      winget install --id Ollama.Ollama -e --accept-package-agreements --accept-source-agreements
    } else {
      Say "winget isn't available: download Ollama from https://ollama.com/download"
    }
  }
}
$comfy = @("$Root\..\ComfyUI\main.py", "$Root\..\ComfyUI_windows_portable\ComfyUI\main.py", "$env:USERPROFILE\ComfyUI\main.py",
           "$env:USERPROFILE\ComfyUI_windows_portable\ComfyUI\main.py") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($comfy) {
  Say "ComfyUI: $(Split-Path -Parent (Resolve-Path $comfy))"
} else {
  Say "ComfyUI (pictures, video, 3D) isn't next to Prism. To run those here, get the Windows portable build from"
  Say "https://github.com/comfyanonymous/ComfyUI/releases , unpack it next to the Prism folder, and Prism finds it."
}

# ---------------------------------------------------------------- shortcuts
if (-not $NoShortcuts) {
  Step "Shortcuts"
  $shell = New-Object -ComObject WScript.Shell
  $targets = @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))
  foreach ($dir in $targets) {
    $lnk = $shell.CreateShortcut((Join-Path $dir "Prism.lnk"))
    $lnk.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $lnk.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Root\windows\start-prism.ps1`""
    $lnk.WorkingDirectory = $Root
    $lnk.IconLocation = "$Root\windows\prism.ico"
    $lnk.Description = "Prism: your local AI workstation"
    $lnk.Save()
    Say "Made $(Join-Path $dir 'Prism.lnk')"
  }
}

Step "Done"
Say "Start Prism from the Prism shortcut (or Prism.bat). It opens in your browser at http://127.0.0.1:8420"
Write-Host ""
