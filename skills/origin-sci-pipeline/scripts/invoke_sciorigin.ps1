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

$KnownSubCmds = @("run", "run-batch", "validate", "doctor", "check-origin", "uff-clean", "uff-rollback", "list-modes", "list-packs", "list-templates", "extract-style", "init-template", "scan", "inspect", "propose", "inspect-opju", "audit-opju", "audit-paper", "export-ppt", "export-compose", "sync-layout", "deploy", "rollback", "inspect-project", "preview-graph", "plan-edit", "apply-edit", "undo-edit")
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
$DoctorLive = ($SubCmd -in @("doctor", "check-origin")) -and ($PipelineArgs -contains "--live")
$NeedsOriginPro = (-not $HasSkipOrigin) -and (-not $HasHelpFlag) -and (
    ($SubCmd -in @("run", "run-batch", "inspect-opju", "audit-opju", "export-ppt", "export-compose", "sync-layout", "inspect-project", "apply-edit")) -or $InspectsOriginAsset -or $ExtractsLiveStyle -or $InitsFromLiveAsset -or $DoctorLive
)

$SelectedPy = $null

# 1. Strict lock when SCIORIGIN_PYTHON is explicitly configured (resolved to absolute path; never silently override)
if ($env:SCIORIGIN_PYTHON -and $env:SCIORIGIN_PYTHON.Trim().Length -gt 0) {
    $PinnedRaw = $env:SCIORIGIN_PYTHON.Trim()
    $PinnedPy  = Resolve-SciOriginPythonPath $PinnedRaw
    if (-not $PinnedPy) {
        Write-LauncherErrorJson -ErrorCode "ERR_PYTHON_INVALID" `
            -Message "SCIORIGIN_PYTHON could not be resolved to an existing executable: $PinnedRaw" `
            -Hint 'Set a valid Python 3.10+ path via: $env:SCIORIGIN_PYTHON = "<path-to-python310+>\python.exe" (or clear it with: Remove-Item Env:SCIORIGIN_PYTHON -ErrorAction SilentlyContinue).' `
            -PythonChecked $PinnedRaw
    }
    $PinnedStatus = Test-SciOriginPython $PinnedPy
    if ($PinnedStatus -eq "invalid") {
        Write-LauncherErrorJson -ErrorCode "ERR_PYTHON_INVALID" `
            -Message "SCIORIGIN_PYTHON does not point to a valid Python 3.10+ interpreter: $PinnedPy" `
            -Hint 'Point SCIORIGIN_PYTHON to Python 3.10+ via: $env:SCIORIGIN_PYTHON = "<path-to-python310+>\python.exe" (or unset it for auto-discovery: Remove-Item Env:SCIORIGIN_PYTHON -ErrorAction SilentlyContinue).' `
            -PythonChecked $PinnedPy
    }
    if ($NeedsOriginPro -and ($PinnedStatus -ne "originpro")) {
        Write-LauncherErrorJson -ErrorCode "ERR_ORIGINPRO_MISSING" `
            -Message "SCIORIGIN_PYTHON ($PinnedPy) lacks the 'originpro' package required for native OriginPro execution." `
            -Hint "Run: & `"$PinnedPy`" -m pip install originpro  (or set `$env:SCIORIGIN_PYTHON = `"<path-to-python-with-originpro>\python.exe`", or pass --skip-origin for offline preview)." `
            -PythonChecked $PinnedPy
    }
    $SelectedPy = $PinnedPy
} else {
    # 2. Auto-discovery across active envs, local venvs, user Python3*, conda roots, Origin bundled Python, py launcher, and PATH
    $Candidates = @()
    function Add-CandidatePy([string]$RawPath) {
        $resolved = Resolve-SciOriginPythonPath $RawPath
        if ($resolved -and ($script:Candidates -notcontains $resolved)) {
            $script:Candidates += $resolved
        }
    }

    function Add-OriginBundledPyFromDir([string]$RawDirOrExe) {
        if (-not $RawDirOrExe) { return }
        $clean = $RawDirOrExe.Trim().Trim('"').Trim("'")
        if (-not $clean) { return }
        if ($clean -match '(.+?\.exe)\b') {
            $clean = $Matches[1].Trim().Trim('"')
        }
        $targetDir = $clean
        if ($clean.ToLowerInvariant().EndsWith(".exe")) {
            if (Test-Path -LiteralPath $clean -PathType Leaf) {
                try {
                    $clean = (Resolve-Path -LiteralPath $clean).ProviderPath
                } catch {}
            }
            $targetDir = Split-Path -Parent $clean
        }
        if (-not $targetDir -or (-not (Test-Path -LiteralPath $targetDir -PathType Container))) {
            return
        }
        try {
            $targetDir = (Resolve-Path -LiteralPath $targetDir).ProviderPath
        } catch {}
        Add-CandidatePy (Join-Path $targetDir "Python\python.exe")
        $pySub = Join-Path $targetDir "Python"
        if (Test-Path -LiteralPath $pySub -PathType Container) {
            Get-ChildItem -LiteralPath $pySub -Directory -Filter "Python3*" -ErrorAction SilentlyContinue |
                Sort-Object Name -Descending | ForEach-Object {
                    Add-CandidatePy (Join-Path $_.FullName "python.exe")
                }
        }
    }

    function Add-OriginBundledPythonCandidates {
        # 2a. COM LocalServer32 (Origin.ApplicationSI / Origin.Application)
        foreach ($progId in @("Origin.ApplicationSI", "Origin.Application")) {
            try {
                $clsid = (Get-ItemProperty -Path "Registry::HKEY_CLASSES_ROOT\$progId\CLSID" -ErrorAction SilentlyContinue).'(default)'
                if ($clsid) {
                    $srv = (Get-ItemProperty -Path "Registry::HKEY_CLASSES_ROOT\CLSID\$clsid\LocalServer32" -ErrorAction SilentlyContinue).'(default)'
                    if ($srv) { Add-OriginBundledPyFromDir ([string]$srv) }
                }
            } catch {}
        }

        # 2b. Registry HKLM / HKCU Software\OriginLab (and WOW6432Node)
        $regBases = @(
            "HKLM:\SOFTWARE\OriginLab",
            "HKLM:\SOFTWARE\WOW6432Node\OriginLab",
            "HKCU:\SOFTWARE\OriginLab",
            "HKCU:\SOFTWARE\WOW6432Node\OriginLab"
        )
        $valProps = @("Path", "InstallDir", "InstallPath", "Dir", "Exe", "Executable Path")
        foreach ($rb in $regBases) {
            try {
                if (-not (Test-Path -Path $rb)) { continue }
                $subKeys = Get-ChildItem -Path $rb -ErrorAction SilentlyContinue
                foreach ($sk in $subKeys) {
                    if (-not $sk.PSChildName.ToLowerInvariant().StartsWith("origin")) { continue }
                    $props = Get-ItemProperty -Path $sk.PSPath -ErrorAction SilentlyContinue
                    if ($props) {
                        foreach ($vp in $valProps) {
                            $v = $props.$vp
                            if ($v) { Add-OriginBundledPyFromDir ([string]$v) }
                        }
                    }
                    $intlPath = Join-Path $sk.PSPath "International"
                    if (Test-Path -Path $intlPath) {
                        $iprops = Get-ItemProperty -Path $intlPath -ErrorAction SilentlyContinue
                        if ($iprops) {
                            foreach ($ivp in @("Executable Path", "InstallDir", "InstallPath")) {
                                $iv = $iprops.$ivp
                                if ($iv) { Add-OriginBundledPyFromDir ([string]$iv) }
                            }
                        }
                    }
                }
            } catch {}
        }

        # 2c. Standard OriginLab install roots on C:\ and D:\
        foreach ($origRoot in @(
            "C:\Program Files\OriginLab",
            "C:\Program Files (x86)\OriginLab",
            "D:\Program Files\OriginLab",
            "D:\Program Files (x86)\OriginLab"
        )) {
            if (Test-Path -LiteralPath $origRoot -PathType Container) {
                Get-ChildItem -LiteralPath $origRoot -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending | ForEach-Object {
                    Add-OriginBundledPyFromDir $_.FullName
                }
            }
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

    Add-OriginBundledPythonCandidates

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
            $InstallHint = if ($FallbackPy310) {
                "Run: & `"$FallbackPy310`" -m pip install originpro  (or set `$env:SCIORIGIN_PYTHON = `"<path-to-python-with-originpro>\python.exe`", or pass --skip-origin for offline preview)."
            } else {
                'Install Python 3.10+ and run: python -m pip install originpro  (or set $env:SCIORIGIN_PYTHON = "<path-to-python-with-originpro>\python.exe", or pass --skip-origin for offline preview).'
            }
            Write-LauncherErrorJson -ErrorCode "ERR_ORIGINPRO_MISSING" `
                -Message "No Python 3.10+ environment with 'originpro' was found for native OriginPro execution." `
                -Hint $InstallHint `
                -PythonChecked $FallbackPy310
        } elseif ($FallbackPy310) {
            $SelectedPy = $FallbackPy310
        } else {
            Write-LauncherErrorJson -ErrorCode "ERR_PYTHON_NOT_FOUND" `
                -Message "No usable Python 3.10+ environment was found." `
                -Hint 'Install Python 3.10+ and run: python -m pip install originpro numpy scipy pandas openpyxl pillow matplotlib  (or set $env:SCIORIGIN_PYTHON = "<path-to-python310+>\python.exe").'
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
