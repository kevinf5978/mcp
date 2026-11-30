<#
.SYNOPSIS
    Build the zip given to colleagues, and optionally publish the index to a shared folder.

.DESCRIPTION
    The zip holds the code, setup.ps1, the documentation and the package wheels (Python 3.12, 64-bit Windows), so
    setup.ps1 installs without internet access. The zip never holds the index or any IEEE text: the index is
    published separately, with -PublishIndex, to a folder whose access is limited to people covered by the licence.

    With -Exe the zip holds Windows programs built with PyInstaller instead of the code and wheels, so colleagues need
    no Python at all.

.PARAMETER OutDir
    Where the zip is written (default: dist next to this script).

.PARAMETER Exe
    Build ieee80211-spec-mcp.exe (the MCP server) instead of shipping the code and wheels.

.PARAMETER WithCli
    With -Exe, also build ieee80211-spec.exe (the command line, needed to import PDFs; larger).

.PARAMETER Plugin
    Build the Claude Code marketplace folder (plugin\claude) with the server exe inside the plugin, instead of the
    setup.ps1 bundle. Colleagues add it with: claude plugin marketplace add <folder>.

.PARAMETER PublishIndex
    Shared folder to copy the index into (optional).

.PARAMETER DataDir
    Data folder holding the index to publish (default: the IEEE80211_SPEC_DATA environment variable).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File make_bundle.ps1 -PublishIndex \\server\share\ieee-index -DataDir C:\ieee-data
#>
param(
    [string]$OutDir = (Join-Path $PSScriptRoot "dist"),
    [switch]$Exe,
    [switch]$WithCli,
    [switch]$Plugin,
    [string]$PublishIndex = "",
    [string]$DataDir = $env:IEEE80211_SPEC_DATA
)
$ErrorActionPreference = "Stop"
$Repo = $PSScriptRoot
$Python = Join-Path $Repo ".venv\Scripts\python.exe"

function Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Fail([string]$Text) { Write-Host "ERROR: $Text" -ForegroundColor Red; exit 1 }

if (-not (Test-Path $Python)) { Fail "Run setup.ps1 first: make_bundle.ps1 uses .venv to download the wheels." }
$commit = (& git -C $Repo rev-parse --short HEAD 2>$null)
if (-not $commit) { $commit = "nogit" }
$dirty = (& git -C $Repo status --porcelain -- . 2>$null)
if ($dirty) { Write-Host "Warning: the working tree has uncommitted changes; the zip contains them." -ForegroundColor Yellow }

function Build-Exe([string]$Name, [string]$Entry, [string[]]$Excludes, [string]$Dist) {
    & $Python -m PyInstaller --version *> $null
    if ($LASTEXITCODE -ne 0) {
        Step "Installing PyInstaller into .venv"
        & $Python -m pip install --disable-pip-version-check -q "pyinstaller==6.22.3"
        if ($LASTEXITCODE -ne 0) { Fail "Cannot install PyInstaller." }
    }
    $work = Join-Path ([IO.Path]::GetTempPath()) "ieee80211-spec-build-$PID"
    Step "Building $Name.exe (PyInstaller, one folder)"
    $excludeArgs = @($Excludes | ForEach-Object { "--exclude-module"; $_ })
    & $Python -m PyInstaller --noconfirm --clean --log-level WARN --onedir --console --name $Name `
        --paths (Join-Path $Repo "src") @excludeArgs --distpath $Dist --workpath (Join-Path $work "build") `
        --specpath $work (Join-Path $Repo "packaging\$Entry")
    if ($LASTEXITCODE -ne 0) { Fail "PyInstaller failed for $Name." }
    Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
}
$ServerExcludes = @("mcp.cli", "pdfplumber", "pdfminer", "PIL", "pypdfium2")

$suffix = if ($Plugin) { "-plugin" } elseif ($Exe) { "-exe" } else { "" }
$name = "ieee80211-spec-$(Get-Date -Format yyyyMMdd)-$commit$suffix"
$stage = Join-Path $OutDir $name
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force $stage | Out-Null

if ($Plugin) {
    Step "Copying the Claude Code marketplace and plugin"
    Copy-Item (Join-Path $Repo "plugin\claude\*") $stage -Recurse
    $pluginDir = Join-Path $stage "plugins\ieee80211-spec"
    Build-Exe "ieee80211-spec-mcp" "server_entry.py" $ServerExcludes $pluginDir
    $now = Get-Date
    $version = "0.$($now.ToString('yyyyMMdd')).$([int]$now.ToString('HHmmss'))"
    $manifest = Join-Path $pluginDir ".claude-plugin\plugin.json"
    $text = [IO.File]::ReadAllText($manifest) -replace '"version": "0\.0\.0"', "`"version`": `"$version`""
    [IO.File]::WriteAllText($manifest, $text, (New-Object Text.UTF8Encoding($false)))
    Copy-Item (Join-Path $Repo "docs\QUICKSTART_zh.md") $stage
    Write-Host "Plugin version $version"
} else {
    Step "Copying documentation and setup.ps1"
    foreach ($file in "setup.ps1", "README.md") { Copy-Item (Join-Path $Repo $file) $stage }
    New-Item -ItemType Directory -Force (Join-Path $stage "docs") | Out-Null
    Copy-Item (Join-Path $Repo "docs\QUICKSTART_zh.md") (Join-Path $stage "docs")
    Set-Content (Join-Path $stage "VERSION") "$name" -Encoding ascii
    if ($Exe) {
        Build-Exe "ieee80211-spec-mcp" "server_entry.py" $ServerExcludes $stage
        if ($WithCli) { Build-Exe "ieee80211-spec" "cli_entry.py" @("mcp.cli") $stage }
    } else {
        Step "Copying code"
        Copy-Item (Join-Path $Repo "src") $stage -Recurse
        Get-ChildItem $stage -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
        Copy-Item (Join-Path $Repo "pyproject.toml") $stage
        Step "Downloading wheels for Python 3.12, 64-bit Windows"
        & $Python -m pip download --disable-pip-version-check -q --only-binary=:all: --platform win_amd64 `
            --python-version 3.12 --implementation cp -d (Join-Path $stage "wheels") "pdfplumber==0.11.11" "mcp==2.3.0"
        if ($LASTEXITCODE -ne 0) { Fail "pip download failed (exit $LASTEXITCODE)." }
    }
}

$forbidden = Get-ChildItem $stage -Recurse -File | Where-Object { $_.Extension -in ".pdf", ".sqlite", ".sqlite3", ".db" }
if ($forbidden) { Fail "The bundle must not contain IEEE material: $($forbidden.FullName -join ', ')" }

Step "Writing the zip"
$zip = "$stage.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
Compress-Archive -Path (Join-Path $stage "*") -DestinationPath $zip
Write-Host "Bundle: $zip"

if ($PublishIndex) {
    if (-not $DataDir) { Fail "Give -DataDir (or set IEEE80211_SPEC_DATA) to publish the index." }
    $source = Join-Path $DataDir "index\ieee80211_spec.sqlite"
    if (-not (Test-Path $source)) { Fail "No index at $source." }
    Step "Publishing the index to $PublishIndex"
    New-Item -ItemType Directory -Force $PublishIndex | Out-Null
    $target = Join-Path $PublishIndex "ieee80211_spec.sqlite"
    $temp = "$target.copy-$PID"
    Copy-Item $source $temp
    try {
        Move-Item $temp $target -Force
    } catch {
        Remove-Item $temp -ErrorAction SilentlyContinue
        Fail "Cannot replace $target; someone is reading it directly. Try again later."
    }
    $env:PYTHONPATH = Join-Path $Repo "src"
    & $Python -X utf8 -m ieee80211_spec.cli --data-dir $DataDir list-specs |
        Set-Content (Join-Path $PublishIndex "INDEX_CONTENTS.md") -Encoding utf8
    Write-Host "Index published: $target (contents listed in INDEX_CONTENTS.md)"
}
