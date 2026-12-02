param(
    [ValidateSet("Workspace", "Global", "Both")]
    [string]$Scope = "Workspace",
    [string]$ProjectRoot = (Get-Location).Path
)

$ErrorActionPreference = "Stop"
$SuiteRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$SkillSrc  = Join-Path $SuiteRoot "skills\sci-origin-pipeline"
$PluginJsonPath = Join-Path $SuiteRoot "plugin.json"

if (-not (Test-Path $SkillSrc)) {
    throw "Skill source directory not found: $SkillSrc"
}

$VersionLabel = "v9.0.0"
if (Test-Path $PluginJsonPath) {
    try {
        $pj = Get-Content -Raw -Encoding UTF8 $PluginJsonPath | ConvertFrom-Json
        if ($pj.version) { $VersionLabel = "v$($pj.version)" }
    } catch {}
}

function Copy-CleanTree {
    param(
        [Parameter(Mandatory = $true)][string]$SourceDir,
        [Parameter(Mandatory = $true)][string]$TargetDir
    )
    if (Test-Path $TargetDir) { Remove-Item -Recurse -Force $TargetDir }
    New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
    Copy-Item -Recurse -Force (Join-Path $SourceDir "*") $TargetDir
    Get-ChildItem -Path $TargetDir -Recurse -Force -ErrorAction SilentlyContinue |
        Where-Object { ($_.PSIsContainer -and $_.Name -eq "__pycache__") -or (-not $_.PSIsContainer -and $_.Extension -in @(".pyc", ".pyo")) } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

if ($Scope -in @("Workspace", "Both")) {
    $WsTarget = Join-Path $ProjectRoot ".agents\skills\sci-origin-pipeline"
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $WsTarget) | Out-Null
    Copy-CleanTree -SourceDir $SkillSrc -TargetDir $WsTarget
    Write-Host "[OK] Installed SciOrigin $VersionLabel Workspace Skill -> $WsTarget" -ForegroundColor Green
}

if ($Scope -in @("Global", "Both")) {
    $GlobalPluginDir = Join-Path $HOME ".gemini\config\plugins\sci-origin-pipeline"
    New-Item -ItemType Directory -Force -Path $GlobalPluginDir | Out-Null
    Copy-Item -Force $PluginJsonPath $GlobalPluginDir
    Copy-Item -Force (Join-Path $SuiteRoot "README.md") $GlobalPluginDir
    Copy-CleanTree -SourceDir (Join-Path $SuiteRoot "assets") -TargetDir (Join-Path $GlobalPluginDir "assets")
    Copy-CleanTree -SourceDir (Join-Path $SuiteRoot "skills") -TargetDir (Join-Path $GlobalPluginDir "skills")
    Write-Host "[OK] Installed SciOrigin $VersionLabel Global Antigravity Plugin -> $GlobalPluginDir" -ForegroundColor Cyan
}
