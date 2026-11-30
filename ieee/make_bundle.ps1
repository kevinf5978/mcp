<#
.SYNOPSIS
    Build the zip given to colleagues, and optionally publish the index to a shared folder.

.DESCRIPTION
    The zip holds the code, setup.ps1, the documentation and the package wheels (Python 3.12, 64-bit Windows), so
    setup.ps1 installs without internet access. The zip never holds the index or any IEEE text: the index is
    published separately, with -PublishIndex, to a folder whose access is limited to people covered by the licence.

.PARAMETER OutDir
    Where the zip is written (default: dist next to this script).

.PARAMETER PublishIndex
    Shared folder to copy the index into (optional).

.PARAMETER DataDir
    Data folder holding the index to publish (default: the IEEE80211_SPEC_DATA environment variable).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File make_bundle.ps1 -PublishIndex \\server\share\ieee-index -DataDir C:\ieee-data
#>
param(
    [string]$OutDir = (Join-Path $PSScriptRoot "dist"),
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
$name = "ieee80211-spec-$(Get-Date -Format yyyyMMdd)-$commit"
$stage = Join-Path $OutDir $name
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force $stage | Out-Null

Step "Copying code and documentation"
Copy-Item (Join-Path $Repo "src") $stage -Recurse
Get-ChildItem $stage -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
foreach ($file in "setup.ps1", "README.md", "pyproject.toml") { Copy-Item (Join-Path $Repo $file) $stage }
New-Item -ItemType Directory -Force (Join-Path $stage "docs") | Out-Null
Copy-Item (Join-Path $Repo "docs\QUICKSTART_zh.md") (Join-Path $stage "docs")
Set-Content (Join-Path $stage "VERSION") "$name" -Encoding ascii

Step "Downloading wheels for Python 3.12, 64-bit Windows"
& $Python -m pip download --disable-pip-version-check -q --only-binary=:all: --platform win_amd64 `
    --python-version 3.12 --implementation cp -d (Join-Path $stage "wheels") "pdfplumber==0.11.11" "mcp==2.3.0"
if ($LASTEXITCODE -ne 0) { Fail "pip download failed (exit $LASTEXITCODE)." }

$forbidden = Get-ChildItem $stage -Recurse -File | Where-Object { $_.Extension -in ".pdf", ".sqlite", ".sqlite3", ".db", ".png" }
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
