<#
.SYNOPSIS
    Build the zip given to colleagues, and optionally publish the index to a shared folder.

.DESCRIPTION
    The zip holds the code, setup.ps1, the documentation and the package wheels (Python 3.12, 64-bit Windows), so
    setup.ps1 installs without internet access. The zip never holds the index or any IEEE text (except a plugin built
    with -WithIndex): the index is published separately, with -PublishIndex, to a folder whose access is limited to
    people covered by the licence.

    With -Exe the zip holds Windows programs built with PyInstaller instead of the code and wheels, so colleagues need
    no Python at all.

.PARAMETER OutDir
    Where the zip is written (default: dist next to this script).

.PARAMETER Exe
    Build ieee80211-spec-mcp.exe (the MCP server) instead of shipping the code and wheels.

.PARAMETER WithCli
    With -Exe, also build ieee80211-spec.exe (the command line, needed to import PDFs; larger).

.PARAMETER Plugin
    Build a plugin for the AI tool named by -Client (template plugin\<client>) with the server exe inside the plugin,
    instead of the setup.ps1 bundle. The answering guide plugin\claude\...\SKILL.md is copied into every client's
    plugin. docs\QUICKSTART_zh.md describes how colleagues install each one.

.PARAMETER Client
    With -Plugin: claude (default; each user sets the shared index folder in Claude Code), codex, cursor or
    antigravity (the shared index folder is built in with -IndexFrom). With -WithIndex no client needs a shared folder.
    oep: a plugin for OEP on this PC (the Claude Code plugin itself at the zip root, without the session-start hook
    and the shared folder setting); the server reads the index in -DataDir in place (--data-dir), so the zip holds no
    index and stays under OEP's 64 MiB limit. Not with -WithIndex or -IndexFrom.
    claude-team: the Claude Code marketplace of claude, whose server reads the index in -DataDir in place as oep does
    (the team install, docs\OEP_TEAM_INSTALL_zh.md); no shared folder setting and no session-start copy. Not with
    -WithIndex or -IndexFrom.
    Every Claude Code plugin (claude, claude-team) keeps the session-start hook that adds the plugin's fixed hint to
    the session context (ieee80211-spec-mcp.exe --session-context); OEP runs no hooks.

.PARAMETER IndexFrom
    With -Plugin -Client codex, cursor or antigravity: the shared index folder (as published with -PublishIndex) that
    the server copies from at each start.

.PARAMETER WithIndex
    With -Plugin (any -Client): put the index from -DataDir inside the plugin, and the server serves it with
    --bundled-index, so colleagues need no shared folder (nothing to enter at install, no copy at start). The zip then
    holds IEEE text: give it only to people covered by the licence, and build a new zip when the index changes.

.PARAMETER PublishIndex
    Shared folder to copy the index into (optional).

.PARAMETER DataDir
    Data folder holding the index to publish, to put inside the plugin (-WithIndex), or for the plugin to read
    (-Client oep or claude-team, or -VectorDir) (default: the IEEE80211_SPEC_DATA environment variable).

.PARAMETER VectorDir
    With -Plugin -Client claude-team, codex or cursor: absolute local path of the vector folder (model\ and bench\,
    see README) for loose candidates after No match. The server reads the index in -DataDir in place (no
    --index-from copy) and gets --vector-dir; the exe then holds numpy, onnxruntime and tokenizers, but never the
    model, the vectors or the index. The paths are built in: for this PC (or PCs with the same local folders) only.
    The vectors are checked against the -DataDir index before the build.

.PARAMETER BuildPython
    Python that builds the exe and checks the vectors (default: .venv). With -VectorDir it must hold the optional
    vector packages and PyInstaller; it is not installed into.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File make_bundle.ps1 -PublishIndex \\server\share\ieee-index -DataDir C:\ieee-data
#>
param(
    [string]$OutDir = (Join-Path $PSScriptRoot "dist"),
    [switch]$Exe,
    [switch]$WithCli,
    [switch]$Plugin,
    [ValidateSet("claude", "claude-team", "codex", "cursor", "antigravity", "oep")]
    [string]$Client = "claude",
    [string]$IndexFrom = "",
    [switch]$WithIndex,
    [string]$PublishIndex = "",
    [string]$DataDir = $env:IEEE80211_SPEC_DATA,
    [string]$VectorDir = "",
    [string]$BuildPython = ""
)
$ErrorActionPreference = "Stop"
$Repo = $PSScriptRoot
$Python = Join-Path $Repo ".venv\Scripts\python.exe"
$BuildPy = if ($BuildPython) { $BuildPython } else { $Python }

function Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }
function Fail([string]$Text) { Write-Host "ERROR: $Text" -ForegroundColor Red; exit 1 }
function Assert-Index([string]$Path) {
    # Full check (complete, current schema, SQLite integrity), as the shared-folder copy checks its copies.
    $env:PYTHONPATH = Join-Path $Repo "src"
    $problem = & $Python -c "import sys; from pathlib import Path; from ieee80211_spec.sync import index_problem; print(index_problem(Path(sys.argv[1]), integrity=True))" $Path
    if ($LASTEXITCODE -ne 0 -or $problem) { Fail "The index $Path cannot be bundled: $problem" }
}

if (-not (Test-Path $Python)) { Fail "Run setup.ps1 first: make_bundle.ps1 uses .venv to download the wheels." }
if ($BuildPython -and -not (Test-Path $BuildPython)) { Fail "No Python at -BuildPython $BuildPython." }
if ($VectorDir) {
    # Checked before anything is built or copied: the paths go into the plugin as they are.
    if (-not $Plugin -or $Client -notin "claude-team", "codex", "cursor") {
        Fail "-VectorDir is for -Plugin -Client claude-team, codex or cursor."
    }
    if ($WithIndex -or $IndexFrom) { Fail "-VectorDir reads -DataDir in place: it does not take -WithIndex or -IndexFrom." }
    foreach ($path in @($VectorDir, $DataDir)) {
        if ($path -notmatch '^[A-Za-z]:[\\/]') {
            Fail "-VectorDir and -DataDir must be absolute paths on a local drive of this PC (e.g. C:\IEEE80211), not '$path'."
        }
    }
    if (-not (Test-Path (Join-Path $VectorDir "model")) -or -not (Test-Path (Join-Path $VectorDir "bench"))) {
        Fail "No model\ and bench\ in -VectorDir $VectorDir."
    }
}
if ($Plugin -and $Client -notin "claude", "claude-team", "oep" -and -not $IndexFrom -and -not $WithIndex -and -not $VectorDir) {
    Fail "Give -IndexFrom <shared index folder> (the $Client plugin copies the index from it), or -WithIndex."
}
if ($IndexFrom -and -not ($Plugin -and $Client -notin "claude", "claude-team", "oep")) {
    Fail "-IndexFrom is for -Plugin -Client codex, cursor or antigravity (the Claude Code plugin asks each user)."
}
if ($WithIndex -and -not $Plugin) { Fail "-WithIndex is for -Plugin." }
if ($WithIndex -and $IndexFrom) { Fail "Give -WithIndex or -IndexFrom, not both: a plugin has one index source." }
$bundledIndex = ""
$allowedIndex = ""  # with -WithIndex: full path of the checked index copy in the plugin, the only IEEE file allowed
if ($WithIndex) {
    if (-not $DataDir) { Fail "Give -DataDir (or set IEEE80211_SPEC_DATA): -WithIndex takes the index from it." }
    $bundledIndex = Join-Path $DataDir "index\ieee80211_spec.sqlite"
    if (-not (Test-Path $bundledIndex)) { Fail "No index at $bundledIndex." }
    Assert-Index $bundledIndex  # fail before the long build; the copy in the plugin is checked again below
}
$readDataDir = ""  # with -Client oep or claude-team, or -VectorDir: data folder the plugin's server reads (--data-dir)
if ($Client -in "oep", "claude-team" -or $VectorDir) {
    if (-not $Plugin) { Fail "-Client $Client is for -Plugin." }
    if ($WithIndex) { Fail "-Client $Client does not take -WithIndex: the plugin reads the index in -DataDir in place." }
    if (-not $DataDir) { Fail "Give -DataDir (or set IEEE80211_SPEC_DATA): the $Client plugin reads the index in it." }
    $readIndex = Join-Path $DataDir "index\ieee80211_spec.sqlite"
    if (-not (Test-Path $readIndex)) { Fail "No index at $readIndex." }
    Assert-Index $readIndex
    $readDataDir = (Resolve-Path $DataDir).Path
}
$vectorDirFull = ""  # with -VectorDir: the vector folder the plugin's server gets (--vector-dir)
if ($VectorDir) {
    $vectorDirFull = (Resolve-Path $VectorDir).Path
    Step "Checking the vectors against the index (with $BuildPy)"
    $env:PYTHONPATH = Join-Path $Repo "src"
    & $BuildPy -X utf8 -m ieee80211_spec.vectors check --data-dir $readDataDir --vector-dir $vectorDirFull
    if ($LASTEXITCODE -ne 0) { Fail "The vectors in $vectorDirFull do not fit the index in $readDataDir (see above)." }
}
if ($IndexFrom -and -not (Test-Path (Join-Path $IndexFrom "ieee80211_spec.sqlite"))) {
    Write-Host "Warning: no ieee80211_spec.sqlite in $IndexFrom from this PC; the plugin reports it until it is there." `
        -ForegroundColor Yellow
}
$commit = (& git -C $Repo rev-parse --short HEAD 2>$null)
if (-not $commit) { $commit = "nogit" }
$dirty = (& git -C $Repo status --porcelain -- . 2>$null)
if ($dirty) { Write-Host "Warning: the working tree has uncommitted changes; the zip contains them." -ForegroundColor Yellow }

function Build-Exe([string]$Name, [string]$Entry, [string[]]$Excludes, [string]$Dist, [string[]]$Extra = @()) {
    & $BuildPy -m PyInstaller --version *> $null
    if ($LASTEXITCODE -ne 0) {
        if ($BuildPython) { Fail "No PyInstaller in -BuildPython $BuildPython (it is not installed into)." }
        Step "Installing PyInstaller into .venv"
        & $Python -m pip install --disable-pip-version-check -q "pyinstaller==6.22.3"
        if ($LASTEXITCODE -ne 0) { Fail "Cannot install PyInstaller." }
    }
    $work = Join-Path ([IO.Path]::GetTempPath()) "ieee80211-spec-build-$PID"
    Step "Building $Name.exe (PyInstaller, one folder)"
    $excludeArgs = @($Excludes | ForEach-Object { "--exclude-module"; $_ })
    # The search term file is read next to terms.py (ieee80211_spec\ in the exe's _internal folder).
    $terms = Join-Path $Repo "src\ieee80211_spec\search_terms.json"
    & $BuildPy -m PyInstaller --noconfirm --clean --log-level WARN --onedir --console --name $Name `
        --paths (Join-Path $Repo "src") @excludeArgs @Extra --add-data "$terms;ieee80211_spec" --distpath $Dist `
        --workpath (Join-Path $work "build") --specpath $work (Join-Path $Repo "packaging\$Entry")
    if ($LASTEXITCODE -ne 0) { Fail "PyInstaller failed for $Name." }
    if (-not (Test-Path (Join-Path $Dist "$Name\_internal\ieee80211_spec\search_terms.json"))) {
        Fail "$Name.exe was built without ieee80211_spec\search_terms.json."
    }
    Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
}
# setuptools: the server never imports it, but once collected PyInstaller's runtime hook imports it at every start
# (about 0.3 s of the exe's start-up).
# numpy, onnxruntime, tokenizers: optional vector candidates (vectors.py, ".[vectors]"), for source installs only;
# vectors.py imports them lazily, so the exe reports them as not installed.
# With -VectorDir the server exe keeps them (the onnxruntime hook adds its DLLs); vectors.py imports them inside
# functions, so they are named as hidden imports, and onnxruntime's tools / training / model-conversion parts, which
# inference does not use, are left out.
$OptionalExcludes = @("numpy", "onnxruntime", "tokenizers")
$ServerExcludes = @("mcp.cli", "pdfplumber", "pdfminer", "PIL", "pypdfium2", "setuptools")
$ServerExtra = @()
if ($VectorDir) {
    $ServerExcludes += @("onnxruntime.training", "onnxruntime.tools", "onnxruntime.transformers",
        "onnxruntime.quantization")
    $ServerExtra = @("--hidden-import", "numpy", "--hidden-import", "onnxruntime", "--hidden-import", "tokenizers")
} else {
    $ServerExcludes += $OptionalExcludes
}

$suffix = if ($Plugin -and $Client -eq "claude") { "-plugin" } elseif ($Plugin) { "-$Client" } elseif ($Exe) { "-exe" } else { "" }
if ($WithIndex) { $suffix += "-index" }
if ($VectorDir) { $suffix += "-vectors" }
$name = "ieee80211-spec-$(Get-Date -Format yyyyMMdd)-$commit$suffix"
$stage = Join-Path $OutDir $name
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force $stage | Out-Null

function Set-Placeholder([string]$Path, [string]$Pattern, [string]$Value) {
    $text = [IO.File]::ReadAllText($Path)
    if ($text -notmatch $Pattern) { Fail "No $Pattern in $Path." }
    [IO.File]::WriteAllText($Path, ($text -replace $Pattern, $Value.Replace('$', '$$')),
        (New-Object Text.UTF8Encoding($false)))
}

if ($Plugin) {
    # Plugin folder inside the template, plugin manifest and MCP configuration (built-in shared folder) per client.
    $layout = @{
        claude      = @("plugins\ieee80211-spec", ".claude-plugin\plugin.json", "")
        "claude-team" = @("plugins\ieee80211-spec", ".claude-plugin\plugin.json", "")
        codex       = @("plugins\ieee80211-spec", "plugin.json", "mcp.json")
        cursor      = @("ieee80211-spec", ".cursor-plugin\plugin.json", "mcp.json")
        antigravity = @("ieee80211-spec", "plugin.json", "mcp_config.json")
        oep         = @(".", ".claude-plugin\plugin.json", "")
    }[$Client]
    Step "Copying the $Client plugin template"
    if ($Client -eq "oep") {
        # OEP installs one plugin from the zip root (.claude-plugin\plugin.json there), not a marketplace.
        Copy-Item (Join-Path $Repo "plugin\claude\plugins\ieee80211-spec\*") $stage -Recurse
    } elseif ($Client -eq "claude-team") {
        Copy-Item (Join-Path $Repo "plugin\claude\*") $stage -Recurse
    } else {
        Copy-Item (Join-Path $Repo "plugin\$Client\*") $stage -Recurse
    }
    $pluginDir = Join-Path $stage $layout[0]
    if ($Client -notin "claude", "claude-team", "oep") {
        $skill = Join-Path $Repo "plugin\claude\plugins\ieee80211-spec\skills\ieee80211-spec\SKILL.md"
        $skillDir = Join-Path $pluginDir "skills\ieee80211-spec"
        New-Item -ItemType Directory -Force $skillDir | Out-Null
        Copy-Item $skill $skillDir
        if ($Client -eq "antigravity") {
            # Antigravity rules take the guide's body (without the skill's front matter).
            $body = [IO.File]::ReadAllText($skill) -replace '(?s)\A---.*?---\s*', ''
            New-Item -ItemType Directory -Force (Join-Path $pluginDir "rules") | Out-Null
            [IO.File]::WriteAllText((Join-Path $pluginDir "rules\AGENTS.md"), $body, (New-Object Text.UTF8Encoding($false)))
        }
        if ($WithIndex) {
            Set-Placeholder (Join-Path $pluginDir $layout[2]) '"--index-from", "__INDEX_FROM__"' '"--bundled-index"'
        } elseif ($VectorDir) {
            # The index in -DataDir is read in place (no copy at start) and the vector folder named explicitly.
            $vectorArgs = '"--data-dir", ' + (ConvertTo-Json $readDataDir) + ', "--vector-dir", ' +
                (ConvertTo-Json $vectorDirFull)
            Set-Placeholder (Join-Path $pluginDir $layout[2]) '"--index-from", "__INDEX_FROM__"' $vectorArgs
        } else {
            $indexFromJson = ConvertTo-Json $IndexFrom
            Set-Placeholder (Join-Path $pluginDir $layout[2]) '"__INDEX_FROM__"' $indexFromJson
        }
    }
    Build-Exe "ieee80211-spec-mcp" "server_entry.py" $ServerExcludes $pluginDir $ServerExtra
    $now = Get-Date
    $version = "0.$($now.ToString('yyyyMMdd')).$([int]$now.ToString('HHmmss'))"
    Set-Placeholder (Join-Path $pluginDir $layout[1]) '"version": "0\.0\.0"' "`"version`": `"$version`""
    if ($WithIndex) {
        # The server finds the index next to its own folder (--bundled-index): no copy at start, no folder to enter.
        Step "Putting the index inside the plugin"
        New-Item -ItemType Directory -Force (Join-Path $pluginDir "index") | Out-Null
        Copy-Item $bundledIndex (Join-Path $pluginDir "index")
        # Check the copy that goes into the zip: the source may have changed during the build.
        $allowedIndex = (Get-Item (Join-Path $pluginDir "index\ieee80211_spec.sqlite")).FullName
        Assert-Index $allowedIndex
    }
    if (($Client -eq "claude" -and $WithIndex) -or $Client -in "oep", "claude-team") {
        # Drop the session-start copy and the shared folder setting; the server reads the index inside the plugin
        # (-WithIndex) or the -DataDir index in place (oep, claude-team). OEP runs no hooks; Claude Code keeps the
        # session-context hook.
        $hooksDir = Join-Path $pluginDir "hooks"
        if ($Client -eq "oep") {
            Remove-Item $hooksDir -Recurse -Force
        } else {
            $hooksPath = Join-Path $hooksDir "hooks.json"
            $hooks = [IO.File]::ReadAllText($hooksPath) | ConvertFrom-Json
            $hooks.hooks.SessionStart = @($hooks.hooks.SessionStart | Where-Object { $_.hooks[0].args[0] -ne "--sync-index" })
            if ($hooks.hooks.SessionStart.Count -ne 1) { Fail "Unexpected SessionStart hooks in $hooksPath." }
            [IO.File]::WriteAllText($hooksPath, ($hooks | ConvertTo-Json -Depth 10), (New-Object Text.UTF8Encoding($false)))
        }
        $manifestPath = Join-Path $pluginDir $layout[1]
        $manifest = [IO.File]::ReadAllText($manifestPath) | ConvertFrom-Json
        $manifest.PSObject.Properties.Remove("userConfig")
        $serverArgs = if ($WithIndex) { @("--bundled-index") } else { @("--data-dir", $readDataDir) }
        if ($VectorDir) { $serverArgs += @("--vector-dir", $vectorDirFull) }
        $manifest.mcpServers."ieee80211-spec".args = [string[]]$serverArgs
        [IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 10),
            (New-Object Text.UTF8Encoding($false)))
    }
    Copy-Item (Join-Path $Repo "docs\QUICKSTART_zh.md") $stage
    if ($WithIndex) { Copy-Item (Join-Path $Repo "docs\INSTALL_SOP_zh.md") $stage }  # step-by-step install of this zip
    Write-Host "Plugin version $version"
} else {
    Step "Copying documentation and setup.ps1"
    foreach ($file in "setup.ps1", "README.md") { Copy-Item (Join-Path $Repo $file) $stage }
    New-Item -ItemType Directory -Force (Join-Path $stage "docs") | Out-Null
    Copy-Item (Join-Path $Repo "docs\QUICKSTART_zh.md") (Join-Path $stage "docs")
    Set-Content (Join-Path $stage "VERSION") "$name" -Encoding ascii
    if ($Exe) {
        Build-Exe "ieee80211-spec-mcp" "server_entry.py" $ServerExcludes $stage
        if ($WithCli) { Build-Exe "ieee80211-spec" "cli_entry.py" (@("mcp.cli") + $OptionalExcludes) $stage }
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

# -Force: hidden files go into the zip too (see below), so check them as well.
$forbidden = Get-ChildItem $stage -Recurse -File -Force |
    Where-Object { $_.Extension -in ".pdf", ".sqlite", ".sqlite3", ".db" -and $_.FullName -ne $allowedIndex }
if ($forbidden) { Fail "The bundle must not contain IEEE material: $($forbidden.FullName -join ', ')" }
# The model and the vectors stay in the vector folder (-VectorDir); none goes into any zip. Checked by the vector
# folder's file names: package data (onnxruntime samples, numpy test files) may use the same extensions.
$vectorFiles = Get-ChildItem $stage -Recurse -File -Force |
    Where-Object { $_.Name -in "model.onnx", "tokenizer.json" -or $_.Name -like "vectors_full*" }
if ($vectorFiles) { Fail "The bundle must not contain the model or vectors: $($vectorFiles.FullName -join ', ')" }

Step "Writing the zip"
$zip = "$stage.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }
# Not Compress-Archive: Windows PowerShell 5.1 writes entry names with "\", which OEP rejects at plugin install
# ("Path cannot be stored on Windows"). The zip format wants "/".
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$stageRoot = (Get-Item $stage).FullName.TrimEnd('\') + '\'
$archive = [IO.Compression.ZipFile]::Open($zip, [IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($item in Get-ChildItem $stage -Recurse -Force) {
        $entryName = $item.FullName.Substring($stageRoot.Length).Replace('\', '/')
        if (-not $item.PSIsContainer) {
            [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $item.FullName, $entryName,
                [IO.Compression.CompressionLevel]::Optimal)
        } elseif (-not (Get-ChildItem $item.FullName -Force)) {
            [void]$archive.CreateEntry("$entryName/")  # keep an empty folder
        }
    }
} finally {
    $archive.Dispose()
}
Write-Host "Bundle: $zip"
if ($WithIndex) {
    Write-Host "The zip holds the IEEE index: give it only to people covered by the licence." -ForegroundColor Yellow
}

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
