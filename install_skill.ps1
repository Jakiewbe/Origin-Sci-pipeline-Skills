# Atomic Multi-Host Installer for SciOrigin Pipeline (100% ASCII for PowerShell 5.1/7 locale safety)
# Supports: Antigravity, Cursor, Codex, OpenCode, Gemini CLI (.agents/skills),
#           Claude Code (.claude/skills), WorkBuddy (.workbuddy/skills),
#           CodeBuddy (.codebuddy/skills), and Trae (.trae/skills).
param(
    [ValidateSet("Workspace", "Global", "Both")]
    [string]$Scope = "Workspace",
    [ValidateSet("Standard", "Antigravity", "ClaudeCode", "WorkBuddy", "CodeBuddy", "Trae", "AllWorkspace")]
    [string]$Target = "Standard",
    [string]$ProjectRoot = (Get-Location).Path
)

$ErrorActionPreference = "Stop"
$SuiteRoot      = Split-Path -Parent $MyInvocation.MyCommand.Path
$SkillSrc       = Join-Path $SuiteRoot "skills\origin-sci-pipeline"
$PluginJsonPath = Join-Path $SuiteRoot "plugin.json"
$UserHome       = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }

if (-not (Test-Path -LiteralPath $SkillSrc)) {
    throw "Skill source directory not found: $SkillSrc"
}
if (-not (Test-Path -LiteralPath $PluginJsonPath)) {
    throw "Plugin manifest not found: $PluginJsonPath"
}

# Strict plugin.json parse (never silently swallow malformed manifests)
$ManifestObj = Get-Content -Raw -Encoding UTF8 -LiteralPath $PluginJsonPath | ConvertFrom-Json
if (-not $ManifestObj.version) {
    throw "plugin.json is missing required 'version' field: $PluginJsonPath"
}
$VersionLabel = "v$($ManifestObj.version)"

function Scrub-PythonCaches {
    param([Parameter(Mandatory = $true)][string]$RootDir)
    Get-ChildItem -LiteralPath $RootDir -Recurse -Force -ErrorAction SilentlyContinue |
        Where-Object {
            ($_.PSIsContainer -and $_.Name -eq "__pycache__") -or
            (-not $_.PSIsContainer -and $_.Extension -in @(".pyc", ".pyo"))
        } |
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
}

function Get-TreeFingerprint {
    param([Parameter(Mandatory = $true)][string]$RootDir)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $sb = New-Object System.Text.StringBuilder
        $baseLen = $RootDir.TrimEnd('\', '/').Length + 1
        Get-ChildItem -LiteralPath $RootDir -Recurse -File -Force |
            Sort-Object FullName |
            ForEach-Object {
                $rel = $_.FullName.Substring($baseLen).Replace('\', '/')
                # Use the same SHA256 provider even when the host cannot autoload Get-FileHash.
                $stream = [System.IO.File]::OpenRead($_.FullName)
                try {
                    $fh = ([System.BitConverter]::ToString($sha.ComputeHash($stream)) -replace '-', '').ToLowerInvariant()
                } finally {
                    $stream.Dispose()
                }
                [void]$sb.AppendLine("${rel}:${fh}")
            }
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($sb.ToString())
        $hashBytes = $sha.ComputeHash($bytes)
        return ([System.BitConverter]::ToString($hashBytes) -replace '-', '').ToLowerInvariant().Substring(0, 12)
    } finally {
        $sha.Dispose()
    }
}

function Install-StagedSkillTree {
    param(
        [Parameter(Mandatory = $true)][string]$SourceDir,
        [Parameter(Mandatory = $true)][string]$TargetDir
    )
    $parentDir = Split-Path -Parent $TargetDir
    New-Item -ItemType Directory -Force -Path $parentDir | Out-Null

    $guidTag    = [System.Guid]::NewGuid().ToString("N").Substring(0, 8)
    $stageDir   = Join-Path $parentDir (".sci_stage_" + $guidTag)
    $backupDir  = Join-Path $parentDir (".sci_backup_" + $guidTag)

    try {
        New-Item -ItemType Directory -Force -Path $stageDir | Out-Null
        Get-ChildItem -LiteralPath $SourceDir -Force | ForEach-Object {
            Copy-Item -LiteralPath $_.FullName -Destination $stageDir -Recurse -Force
        }
        Scrub-PythonCaches -RootDir $stageDir

        $reqSkill = Join-Path $stageDir "SKILL.md"
        $reqRun   = Join-Path $stageDir "scripts\run_pipeline.py"
        if (-not (Test-Path -LiteralPath $reqSkill) -or -not (Test-Path -LiteralPath $reqRun)) {
            throw "Staged skill verification failed (missing SKILL.md or scripts\run_pipeline.py) in $stageDir"
        }

        # Compute full SHA-256 fingerprint on staged tree BEFORE touching existing installation
        $stageFp = Get-TreeFingerprint -RootDir $stageDir

        if (Test-Path -LiteralPath $TargetDir) {
            Move-Item -LiteralPath $TargetDir -Destination $backupDir
        }
        Move-Item -LiteralPath $stageDir -Destination $TargetDir
        if (Test-Path -LiteralPath $backupDir) {
            Remove-Item -Recurse -Force -LiteralPath $backupDir -ErrorAction SilentlyContinue
        }
        return $stageFp
    } catch {
        if ((Test-Path -LiteralPath $backupDir) -and (-not (Test-Path -LiteralPath $TargetDir))) {
            Move-Item -LiteralPath $backupDir -Destination $TargetDir -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $stageDir) {
            Remove-Item -Recurse -Force -LiteralPath $stageDir -ErrorAction SilentlyContinue
        }
        throw
    }
}

function Install-StagedAntigravityPlugin {
    param([Parameter(Mandatory = $true)][string]$PluginDir)
    $parentDir = Split-Path -Parent $PluginDir
    New-Item -ItemType Directory -Force -Path $parentDir | Out-Null

    $guidTag   = [System.Guid]::NewGuid().ToString("N").Substring(0, 8)
    $stageDir  = Join-Path $parentDir (".sci_plugin_stage_" + $guidTag)
    $backupDir = Join-Path $parentDir (".sci_plugin_backup_" + $guidTag)

    try {
        New-Item -ItemType Directory -Force -Path $stageDir | Out-Null
        Copy-Item -Force -LiteralPath $PluginJsonPath -Destination $stageDir
        Copy-Item -Force -LiteralPath (Join-Path $SuiteRoot "README.md") -Destination $stageDir
        Copy-Item -Recurse -Force -LiteralPath (Join-Path $SuiteRoot "assets") -Destination (Join-Path $stageDir "assets")
        Copy-Item -Recurse -Force -LiteralPath (Join-Path $SuiteRoot "skills") -Destination (Join-Path $stageDir "skills")
        Scrub-PythonCaches -RootDir $stageDir

        $reqSkill = Join-Path $stageDir "skills\origin-sci-pipeline\SKILL.md"
        $reqRun   = Join-Path $stageDir "skills\origin-sci-pipeline\scripts\run_pipeline.py"
        if (-not (Test-Path -LiteralPath $reqSkill) -or -not (Test-Path -LiteralPath $reqRun)) {
            throw "Staged Antigravity plugin verification failed in $stageDir"
        }

        # Compute full SHA-256 fingerprint across entire staged plugin (plugin.json, README.md, assets/, skills/) BEFORE swap
        $stageFp = Get-TreeFingerprint -RootDir $stageDir

        if (Test-Path -LiteralPath $PluginDir) {
            Move-Item -LiteralPath $PluginDir -Destination $backupDir
        }
        Move-Item -LiteralPath $stageDir -Destination $PluginDir
        if (Test-Path -LiteralPath $backupDir) {
            Remove-Item -Recurse -Force -LiteralPath $backupDir -ErrorAction SilentlyContinue
        }
        return $stageFp
    } catch {
        if ((Test-Path -LiteralPath $backupDir) -and (-not (Test-Path -LiteralPath $PluginDir))) {
            Move-Item -LiteralPath $backupDir -Destination $PluginDir -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath $stageDir) {
            Remove-Item -Recurse -Force -LiteralPath $stageDir -ErrorAction SilentlyContinue
        }
        throw
    }
}

$WorkspaceRelPaths = @{
    Standard    = ".agents\skills\origin-sci-pipeline"
    Antigravity = ".agents\skills\origin-sci-pipeline"
    ClaudeCode  = ".claude\skills\origin-sci-pipeline"
    WorkBuddy   = ".workbuddy\skills\origin-sci-pipeline"
    CodeBuddy   = ".codebuddy\skills\origin-sci-pipeline"
    Trae        = ".trae\skills\origin-sci-pipeline"
}

$GlobalSkillRelPaths = @{
    ClaudeCode = ".claude\skills\origin-sci-pipeline"
    WorkBuddy  = ".workbuddy\skills\origin-sci-pipeline"
    CodeBuddy  = ".codebuddy\skills\origin-sci-pipeline"
    Trae       = ".trae\skills\origin-sci-pipeline"
}

if ($Scope -in @("Workspace", "Both")) {
    $wsTargets = if ($Target -eq "AllWorkspace") {
        @("Standard", "ClaudeCode", "WorkBuddy", "CodeBuddy", "Trae")
    } else {
        @($Target)
    }
    foreach ($tName in $wsTargets) {
        $wsDest = Join-Path $ProjectRoot $WorkspaceRelPaths[$tName]
        $fp = Install-StagedSkillTree -SourceDir $SkillSrc -TargetDir $wsDest
        Write-Host "[OK] Installed SciOrigin $VersionLabel ($tName Workspace, sha=$fp) -> $wsDest" -ForegroundColor Green
    }
}

if ($Scope -in @("Global", "Both")) {
    if ($Target -in @("Standard", "Antigravity", "AllWorkspace")) {
        $GlobalPluginDir = Join-Path $UserHome ".gemini\config\plugins\origin-sci-pipeline"
        $fpPlug = Install-StagedAntigravityPlugin -PluginDir $GlobalPluginDir
        Write-Host "[OK] Installed SciOrigin $VersionLabel (Antigravity Global Plugin, sha=$fpPlug) -> $GlobalPluginDir" -ForegroundColor Cyan

        if ($Target -eq "Standard") {
            $GlobalStdDir = Join-Path $UserHome ".agents\skills\origin-sci-pipeline"
            $fpStd = Install-StagedSkillTree -SourceDir $SkillSrc -TargetDir $GlobalStdDir
            Write-Host "[OK] Synced SciOrigin $VersionLabel (Standard Global Skill, sha=$fpStd) -> $GlobalStdDir" -ForegroundColor Cyan
        }
    }
    if ($GlobalSkillRelPaths.ContainsKey($Target)) {
        $glDest = Join-Path $UserHome $GlobalSkillRelPaths[$Target]
        $fpGl = Install-StagedSkillTree -SourceDir $SkillSrc -TargetDir $glDest
        Write-Host "[OK] Installed SciOrigin $VersionLabel ($Target Global Skill, sha=$fpGl) -> $glDest" -ForegroundColor Cyan
    }
}
