<#
.SYNOPSIS
    One-step setup of the IEEE 802.11 spec retrieval tool and its MCP server.

.DESCRIPTION
    Creates .venv (Python 3.12, 64-bit) with the pinned packages, puts an index into a data folder outside the
    repository (copied from a shared folder, or imported from your own IEEE PDFs), registers the MCP server with
    Claude Code and / or Codex, and checks the result. Running it again is safe: it updates the copied index when the
    shared one changed, and a client that already has the server is left unchanged.

.PARAMETER DataDir
    Data folder for the index (outside any git repository; default %LOCALAPPDATA%\ieee80211-spec-data).

.PARAMETER IndexFrom
    Folder holding a ready-made ieee80211_spec.sqlite (for example a company share); it is copied into DataDir.

.PARAMETER Pdf
    IEEE PDFs you are licensed to use, imported into DataDir (instead of IndexFrom).

.PARAMETER Wheelhouse
    Folder with the package wheels from make_bundle.ps1, to install without internet access.

.PARAMETER Client
    Where to register the MCP server: claude, codex, both (default) or none.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File setup.ps1 -IndexFrom \\server\share\ieee-index -Wheelhouse .\wheels

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File setup.ps1 -Pdf D:\pdf\80211-2024.pdf,D:\pdf\80211be-2024.pdf
#>
param(
    [string]$DataDir = (Join-Path $env:LOCALAPPDATA "ieee80211-spec-data"),
    [string]$IndexFrom = "",
    [string[]]$Pdf = @(),
    [string]$Wheelhouse = "",
    [ValidateSet("claude", "codex", "both", "none")][string]$Client = "both"
)
$ErrorActionPreference = "Stop"
$Name = "ieee80211-spec"
$Repo = $PSScriptRoot
$Src = Join-Path $Repo "src"
$Venv = Join-Path $Repo ".venv"
$Python = Join-Path $Venv "Scripts\python.exe"

function Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Fail([string]$Text) { Write-Host "ERROR: $Text" -ForegroundColor Red; exit 1 }

function Invoke-Native([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { Fail "$Exe $($Arguments -join ' ') failed (exit $LASTEXITCODE)." }
}

# 1. Data folder: absolute, outside every git repository
$DataDir = [IO.Path]::GetFullPath($DataDir)
$probe = $DataDir
while ($probe) {
    if (Test-Path (Join-Path $probe ".git")) { Fail "The data folder $DataDir is inside the git repository $probe. Choose a folder outside it." }
    $probe = Split-Path $probe -Parent
}
New-Item -ItemType Directory -Force $DataDir | Out-Null

# 2. Python 3.12 64-bit and the virtual environment
if (-not (Test-Path $Python)) {
    Step "Creating $Venv (Python 3.12, 64-bit)"
    if (-not (Get-Command py -ErrorAction SilentlyContinue)) { Fail "The Python launcher 'py' was not found. Install Python 3.12 (64-bit) from python.org." }
    $bits = & py -3.12 -c "import struct; print(struct.calcsize('P') * 8)" 2>$null
    if ($LASTEXITCODE -ne 0) { Fail "Python 3.12 is not installed. Install Python 3.12 (64-bit) from python.org." }
    if ($bits -ne "64") { Fail "Python 3.12 is $bits-bit; the 64-bit version is required." }
    Invoke-Native "py" @("-3.12", "-m", "venv", $Venv)
}
Step "Installing packages into .venv"
$pipArgs = @("-m", "pip", "install", "--disable-pip-version-check", "-q")
if ($Wheelhouse) {
    if (-not (Test-Path $Wheelhouse)) { Fail "Wheel folder not found: $Wheelhouse" }
    $pipArgs += @("--no-index", "--find-links", [IO.Path]::GetFullPath($Wheelhouse))
}
Invoke-Native $Python ($pipArgs + @("pdfplumber==0.11.11", "mcp==2.3.0"))

$env:PYTHONPATH = $Src
$Cli = @("-X", "utf8", "-m", "ieee80211_spec.cli", "--data-dir", $DataDir)

# 3. Index: copy the shared one, or import PDFs
if ($IndexFrom -and $Pdf.Count -gt 0) { Fail "Give either -IndexFrom or -Pdf, not both." }
if ($IndexFrom) {
    $shared = Join-Path $IndexFrom "ieee80211_spec.sqlite"
    if (-not (Test-Path $shared)) { Fail "No ieee80211_spec.sqlite in $IndexFrom." }
    $indexDir = Join-Path $DataDir "index"
    $local = Join-Path $indexDir "ieee80211_spec.sqlite"
    New-Item -ItemType Directory -Force $indexDir | Out-Null
    if ((Test-Path $local) -and (Get-FileHash $local).Hash -eq (Get-FileHash $shared).Hash) {
        Write-Host "The local index is already the same as $shared."
    } else {
        Step "Copying the index from $IndexFrom"
        $temp = "$local.copy-$PID"
        Copy-Item $shared $temp
        try {
            Move-Item $temp $local -Force
        } catch {
            Remove-Item $temp -ErrorAction SilentlyContinue
            Fail "Cannot replace $local; it is in use. Close Claude Code / Codex and run setup.ps1 again."
        }
    }
}
if ($Pdf.Count -gt 0) {
    foreach ($file in $Pdf) { if (-not (Test-Path $file)) { Fail "PDF not found: $file" } }
    Step "Importing $($Pdf.Count) PDF(s) (about 0.1 s per page)"
    Invoke-Native $Python ($Cli + @("import") + @($Pdf | ForEach-Object { [IO.Path]::GetFullPath($_) }))
}

# 4. Register the MCP server
$ServerArgs = @("-X", "utf8", "-m", "ieee80211_spec.server")
if ($Client -in @("claude", "both")) {
    if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
        Write-Host "Claude Code (claude) not found; skipped." -ForegroundColor Yellow
    } else {
        $claudeConfig = Join-Path $HOME ".claude.json"
        if ((Test-Path $claudeConfig) -and (Select-String -Path $claudeConfig -Pattern "`"$Name`"" -Quiet)) {
            Write-Host "Claude Code already has '$Name'; left unchanged (remove it with: claude mcp remove --scope user $Name)." -ForegroundColor Yellow
        } else {
            Step "Registering '$Name' with Claude Code (user scope)"
            Invoke-Native "claude" (@("mcp", "add", "--scope", "user", $Name, "-e", "PYTHONPATH=$Src", "-e",
                                     "IEEE80211_SPEC_DATA=$DataDir", "--", $Python) + $ServerArgs)
        }
    }
}
if ($Client -in @("codex", "both")) {
    $codexDir = Join-Path $HOME ".codex"
    $codexConfig = Join-Path $codexDir "config.toml"
    if ((Test-Path $codexConfig) -and (Select-String -Path $codexConfig -Pattern "^\[mcp_servers\.$Name\]" -Quiet)) {
        Write-Host "Codex already has [mcp_servers.$Name]; left unchanged." -ForegroundColor Yellow
    } elseif (-not (Get-Command codex -ErrorAction SilentlyContinue) -and -not (Test-Path $codexDir)) {
        Write-Host "Codex not found; skipped." -ForegroundColor Yellow
    } else {
        Step "Registering '$Name' with Codex ($codexConfig)"
        New-Item -ItemType Directory -Force $codexDir | Out-Null
        if (Test-Path $codexConfig) {
            $backup = "$codexConfig.backup-$(Get-Date -Format yyyyMMdd-HHmmss)"
            Copy-Item $codexConfig $backup
            Write-Host "Backed up the Codex config to $backup"
        }
        $toml = @(
            "", "[mcp_servers.$Name]", "command = '$Python'", 'args = ["-X", "utf8", "-m", "ieee80211_spec.server"]',
            "", "[mcp_servers.$Name.env]", "PYTHONPATH = '$Src'", "IEEE80211_SPEC_DATA = '$DataDir'", ""
        ) -join "`n"
        [IO.File]::AppendAllText($codexConfig, $toml, (New-Object Text.UTF8Encoding($false)))
    }
}

# 5. Check
Step "Checking the index"
& $Python ($Cli + @("list-specs"))
if ($LASTEXITCODE -ne 0) {
    Write-Host "No usable index yet. Run setup.ps1 again with -IndexFrom <shared index folder> or -Pdf <file.pdf>." -ForegroundColor Yellow
    exit 1
}
Write-Host ""
Write-Host "Done. Restart Claude Code / Codex, then ask the agent to call list_specs." -ForegroundColor Green
