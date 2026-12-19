# Portable Auto-Discovery Launcher for SciOrigin Pipeline (100% ASCII for PowerShell 5.1/7 locale safety)
# Strictly locks SCIORIGIN_PYTHON (resolved to an exact absolute executable path), enforces Python >= 3.10,
# enables UTF-8 I/O, and NEVER silently downgrades native Origin commands to --skip-origin.
# NOTE: Intentionally omits param([Parameter(...)]) so PowerShell does NOT inject Common Parameters
# (-OutBuffer/-OutVariable/-Verbose/etc.) that collide with short CLI flags like `-o` in `init-template ... -o`.
$PipelineArgs = @($args | ForEach-Object { [string]$_ })

$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONDONTWRITEBYTECODE = "1"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RunnerPy  = Join-Path $ScriptDir "run_pipeline.py"

function Write-LauncherErrorJson {
    param(
        [string]$ErrorCode,
        [string]$Message,
        [string]$Hint,
        [string]$PythonChecked = ""
    )
    $obj = [ordered]@{
        status         = "error"
        execution_mode = "error"
        error_code     = $ErrorCode
        message        = $Message
        hint           = $Hint
        python_checked = if ($PythonChecked) { $PythonChecked } else { $null }
    }
    $prevEnc = [Console]::OutputEncoding
    try {
        [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
        Write-Output ($obj | ConvertTo-Json -Depth 4)
    } finally {
        [Console]::OutputEncoding = $prevEnc
    }
    exit 2
}

function Resolve-SciOriginPythonPath {
    param([string]$RawPy)
    if (-not $RawPy) { return $null }
    $trimmed = $RawPy.Trim()
    if (-not $trimmed) { return $null }

    # Always resolve to an exact absolute file path so probing and invocation can never disagree across CWD vs PATH
    if (Test-Path -LiteralPath $trimmed -PathType Leaf) {
        try {
            return (Resolve-Path -LiteralPath $trimmed).ProviderPath
        } catch {
            return $null
        }
    }
    if ($trimmed -notmatch '[\\/]') {
        $cmd = Get-Command -Name $trimmed -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cmd -and $cmd.Source -and (Test-Path -LiteralPath $cmd.Source -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $cmd.Source).ProviderPath
        }
    }
    return $null
}

function Test-SciOriginPython {
    param([string]$PyAbsPath)
    if (-not $PyAbsPath -or -not (Test-Path -LiteralPath $PyAbsPath -PathType Leaf)) {
        return "invalid"
    }
    $prevEap = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $probe = & $PyAbsPath -B -c "import sys, importlib.util; ok = sys.version_info >= (3, 10); op = bool(importlib.util.find_spec('originpro')) if ok else False; print(('originpro' if op else 'py310') if ok else 'invalid')" 2>$null
        $ec = $LASTEXITCODE
        $txt = if ($probe) { ($probe | Select-Object -Last 1).ToString().Trim() } else { "" }
        if ($ec -eq 0 -and ($txt -eq "originpro" -or $txt -eq "py310")) {
            return $txt
        }
        return "invalid"
    } catch {
        return "invalid"
    } finally {
        $ErrorActionPreference = $prevEap
    }
}

$KnownSubCmds = @("run", "run-batch", "validate", "doctor", "check-origin", "list-modes", "list-packs", "list-templates", "extract-style", "init-template", "scan", "inspect", "inspect-opju", "audit-opju", "audit-paper", "deploy", "rollback", "inspect-project", "preview-graph", "plan-edit", "apply-edit", "undo-edit")
$SubCmd = ""
$SubCmdIdx = -1
for ($i = 0; $i -lt $PipelineArgs.Count; $i++) {
    if ($KnownSubCmds -contains $PipelineArgs[$i]) {
        $SubCmd = $PipelineArgs[$i]
        $SubCmdIdx = $i
        break
    }
}
$HasSkipOrigin = ($PipelineArgs -contains "--skip-origin")
$HasHelpFlag   = ($PipelineArgs -contains "-h") -or ($PipelineArgs -contains "--help")
$LiveOriginExts = @(".opju", ".opj", ".otpu", ".otp", ".oth")
$OfflineOnlyExts = @(".pal", ".opu")
$AllUffAssetExts = @(".otpu", ".otp", ".oth", ".pal", ".opu", ".opju", ".opj")

function Resolve-SciOriginAssetExt([string]$Token) {
    if (-not $Token) { return "" }
    $ext = [System.IO.Path]::GetExtension($Token)
    if ($ext) { return $ext.ToLowerInvariant() }
    if (Test-Path -LiteralPath $Token) { return "" }
    $uffRoots = New-Object System.Collections.Generic.List[string]
    if ($env:SCIORIGIN_USER_FILES_DIR) {
        foreach ($envPart in $env:SCIORIGIN_USER_FILES_DIR.Split([System.IO.Path]::PathSeparator, [System.StringSplitOptions]::RemoveEmptyEntries)) {
            $trimPart = $envPart.Trim()
            if ($trimPart -and (Test-Path -LiteralPath $trimPart -PathType Container) -and (-not $uffRoots.Contains($trimPart))) {
                $uffRoots.Add($trimPart)
            }
        }
    }
    try {
        $regItems = Get-ChildItem -Path "HKCU:\Software\OriginLab" -ErrorAction SilentlyContinue
        foreach ($rk in $regItems) {
            $intlKey = Join-Path $rk.PSPath "International"
            $pVal = (Get-ItemProperty -Path $intlKey -Name "Path" -ErrorAction SilentlyContinue).Path
            if ($pVal -and (Test-Path -LiteralPath $pVal -PathType Container) -and (-not $uffRoots.Contains($pVal))) {
                $uffRoots.Add($pVal)
            }
        }
    } catch {}
    $docUff = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "OriginLab\User Files"
    if ((Test-Path -LiteralPath $docUff -PathType Container) -and (-not $uffRoots.Contains($docUff))) {
        $uffRoots.Add($docUff)
    }
    foreach ($rt in $uffRoots) {
        foreach ($ax in $AllUffAssetExts) {
            if (Test-Path -LiteralPath (Join-Path $rt ($Token + $ax)) -PathType Leaf) {
                return $ax
            }
        }
        try {
            $found = Get-ChildItem -LiteralPath $rt -Recurse -File -Filter "$Token.*" -ErrorAction SilentlyContinue |
                Where-Object { ($AllUffAssetExts -contains $_.Extension.ToLowerInvariant()) -and ($_.BaseName.ToLowerInvariant() -eq $Token.ToLowerInvariant()) } |
                Select-Object -First 1
            if ($found) { return $found.Extension.ToLowerInvariant() }
        } catch {}
    }
    return ""
}

$InspectsOriginAsset = $false
if ($SubCmd -eq "inspect" -and $SubCmdIdx -ge 0) {
    $ValOptsInsp = @("--graph")
    for ($j = $SubCmdIdx + 1; $j -lt $PipelineArgs.Count; $j++) {
        $tok = $PipelineArgs[$j]
        if ($ValOptsInsp -contains $tok) { $j++; continue }
        if ($tok -and (-not $tok.StartsWith("-"))) {
            $effExt = Resolve-SciOriginAssetExt $tok
            if ($LiveOriginExts -contains $effExt) { $InspectsOriginAsset = $true }
            break
        }
    }
}
$ExtractsLiveStyle = $false
if ($SubCmd -eq "extract-style" -and $SubCmdIdx -ge 0) {
    $ValOptsExt = @("-o", "--output", "--paper-style-out", "--preset-id", "--paper-id", "--journal-spec", "--graph")
    for ($j = $SubCmdIdx + 1; $j -lt $PipelineArgs.Count; $j++) {
        $tok = $PipelineArgs[$j]
        if ($ValOptsExt -contains $tok) { $j++; continue }
        if ($tok -and (-not $tok.StartsWith("-"))) {
            $effExt = Resolve-SciOriginAssetExt $tok
            if (-not ($OfflineOnlyExts -contains $effExt)) { $ExtractsLiveStyle = $true; break }
        }
    }
}
$InitsFromLiveAsset = $false
if ($SubCmd -eq "init-template" -and $SubCmdIdx -ge 0) {
    for ($j = $SubCmdIdx + 1; $j -lt ($PipelineArgs.Count - 1); $j++) {
        if ($PipelineArgs[$j] -eq "--from") {
            $effExt = Resolve-SciOriginAssetExt $PipelineArgs[$j + 1]
            if ($LiveOriginExts -contains $effExt) { $InitsFromLiveAsset = $true }
            break
        }
    }
}
$NeedsOriginPro = (-not $HasSkipOrigin) -and (-not $HasHelpFlag) -and (
    ($SubCmd -in @("run", "inspect-opju", "audit-opju", "inspect-project", "apply-edit")) -or $InspectsOriginAsset -or $ExtractsLiveStyle -or $InitsFromLiveAsset
)

$SelectedPy = $null

# 1. Strict lock when SCIORIGIN_PYTHON is explicitly configured (resolved to absolute path; never silently override)
if ($env:SCIORIGIN_PYTHON -and $env:SCIORIGIN_PYTHON.Trim().Length -gt 0) {
    $PinnedRaw = $env:SCIORIGIN_PYTHON.Trim()
    $PinnedPy  = Resolve-SciOriginPythonPath $PinnedRaw
    if (-not $PinnedPy) {
        Write-LauncherErrorJson -ErrorCode "ERR_PYTHON_INVALID" `
            -Message "SCIORIGIN_PYTHON could not be resolved to an existing executable: $PinnedRaw" `
            -Hint "Set SCIORIGIN_PYTHON to an absolute Python 3.10+ executable path (e.g. py311\python.exe) or unset SCIORIGIN_PYTHON for auto-discovery." `
            -PythonChecked $PinnedRaw
    }
    $PinnedStatus = Test-SciOriginPython $PinnedPy
    if ($PinnedStatus -eq "invalid") {
        Write-LauncherErrorJson -ErrorCode "ERR_PYTHON_INVALID" `
            -Message "SCIORIGIN_PYTHON does not point to a valid Python 3.10+ interpreter: $PinnedPy" `
            -Hint "Set SCIORIGIN_PYTHON to a Python 3.10+ executable (e.g. py311\python.exe) or unset SCIORIGIN_PYTHON for auto-discovery." `
            -PythonChecked $PinnedPy
    }
    if ($NeedsOriginPro -and ($PinnedStatus -ne "originpro")) {
        Write-LauncherErrorJson -ErrorCode "ERR_ORIGINPRO_MISSING" `
            -Message "SCIORIGIN_PYTHON ($PinnedPy) lacks the 'originpro' package required for native OriginPro execution." `
            -Hint "Install originpro in this Python 3.10+ environment, point SCIORIGIN_PYTHON to an environment with originpro, or explicitly pass --skip-origin for offline preview." `
            -PythonChecked $PinnedPy
    }
    $SelectedPy = $PinnedPy
} else {
    # 2. Auto-discovery across active envs, local venvs, user Python3*, conda roots, py launcher, and PATH
    $Candidates = @()
    function Add-CandidatePy([string]$RawPath) {
        $resolved = Resolve-SciOriginPythonPath $RawPath
        if ($resolved -and ($script:Candidates -notcontains $resolved)) {
            $script:Candidates += $resolved
        }
    }

    if ($env:CONDA_PREFIX) {
        Add-CandidatePy (Join-Path $env:CONDA_PREFIX "python.exe")
    }
    if ($env:VIRTUAL_ENV) {
        Add-CandidatePy (Join-Path $env:VIRTUAL_ENV "Scripts\python.exe")
    }

    $CwdDir = (Get-Location).Path
    foreach ($localVenv in @(".venv\Scripts\python.exe", "venv\Scripts\python.exe")) {
        Add-CandidatePy (Join-Path $CwdDir $localVenv)
    }

    $UserHome = if ($env:USERPROFILE) { $env:USERPROFILE } else { $HOME }
    $PyLocalRoot = Join-Path $UserHome "AppData\Local\Programs\Python"
    if (Test-Path -LiteralPath $PyLocalRoot) {
        Get-ChildItem $PyLocalRoot -Directory -Filter "Python3*" -ErrorAction SilentlyContinue | Sort-Object Name -Descending | ForEach-Object {
            Add-CandidatePy (Join-Path $_.FullName "python.exe")
        }
    }

    $EnvRoots = @(
        (Join-Path $UserHome ".conda\envs"),
        (Join-Path $UserHome "miniconda3\envs"),
        (Join-Path $UserHome "miniforge3\envs"),
        (Join-Path $UserHome "anaconda3\envs")
    )
    if ($env:SCIORIGIN_SKIP_PROGRAMDATA -ne "1") {
        $EnvRoots += @(
            "C:\ProgramData\Miniconda3\envs",
            "C:\ProgramData\Anaconda3\envs"
        )
    }

    foreach ($root in $EnvRoots) {
        if (Test-Path -LiteralPath $root) {
            Get-ChildItem $root -Directory -ErrorAction SilentlyContinue | ForEach-Object {
                Add-CandidatePy (Join-Path $_.FullName "python.exe")
            }
        }
    }

    $PyLauncher = (Get-Command py -ErrorAction SilentlyContinue)
    if ($PyLauncher) {
        $prevEap = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $Py3Path = & py -3 -B -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $Py3Path) {
                $Py3Str = ($Py3Path | Select-Object -Last 1).ToString().Trim()
                Add-CandidatePy $Py3Str
            }
        } finally {
            $ErrorActionPreference = $prevEap
        }
    }

    Add-CandidatePy "python"

    $FallbackPy310 = $null
    foreach ($py in $Candidates) {
        $st = Test-SciOriginPython $py
        if ($st -eq "originpro") {
            $SelectedPy = $py
            break
        } elseif ($st -eq "py310" -and (-not $FallbackPy310)) {
            $FallbackPy310 = $py
        }
    }

    if (-not $SelectedPy) {
        if ($NeedsOriginPro) {
            Write-LauncherErrorJson -ErrorCode "ERR_ORIGINPRO_MISSING" `
                -Message "No Python 3.10+ environment with 'originpro' was found for native OriginPro execution." `
                -Hint "Install originpro in Python 3.10+ (e.g. conda env py311), set SCIORIGIN_PYTHON, or explicitly pass --skip-origin for offline preview." `
                -PythonChecked $FallbackPy310
        } elseif ($FallbackPy310) {
            $SelectedPy = $FallbackPy310
        } else {
            Write-LauncherErrorJson -ErrorCode "ERR_PYTHON_NOT_FOUND" `
                -Message "No usable Python 3.10+ environment was found." `
                -Hint "Install Python 3.10+ with dependencies (pip install numpy scipy pandas openpyxl pillow matplotlib; plus originpro on Windows) or set SCIORIGIN_PYTHON."
        }
    }
}

$PrevOutEnc = [Console]::OutputEncoding
try {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    & $SelectedPy -B $RunnerPy @PipelineArgs
    $ExitCode = $LASTEXITCODE
} finally {
    [Console]::OutputEncoding = $PrevOutEnc
}
exit $ExitCode
