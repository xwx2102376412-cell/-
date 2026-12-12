[CmdletBinding()]
param(
    [string]$ProjectRoot = "",
    [string]$VaultPath = "",
    [string]$ConfigPath = "",
    [switch]$SkipVenv
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Enforce UTF-8 console & Python I/O so Chinese/space paths work on English (cp1252/cp437) Windows too
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

function Assert-SafeDirectoryAncestorsAndCreate {
    <#
    .SYNOPSIS
    S0-R02 Security Gate: Validates drive anchor and EVERY ancestor directory from drive root
    down to TargetPath against symlinks, NTFS junctions, mount points (ReparsePoint), and subst
    virtual drives BEFORE creating any directory, .venv, or configuration file.
    #>
    param(
        [Parameter(Mandatory = $true)][string]$RawPath,
        [Parameter(Mandatory = $true)][string]$Label,
        [switch]$ValidateOnly
    )

    if ([string]::IsNullOrWhiteSpace($RawPath) -or ($RawPath -ne $RawPath.Trim()) -or $RawPath.Contains([char]0)) {
        Write-Error "[$Label] Path is empty, has leading/trailing whitespace, or contains NUL bytes: '$RawPath'"
        exit 1
    }
    if ($RawPath.StartsWith("\\")) {
        Write-Error "[$Label] UNC network paths are forbidden: '$RawPath'"
        exit 1
    }
    if ($RawPath -match '^[A-Za-z]:(?![\\/])') {
        Write-Error "[$Label] Windows drive-relative path is forbidden: '$RawPath'"
        exit 1
    }
    if ($RawPath -match '^[\\/]') {
        Write-Error "[$Label] Drive-less root-relative path is forbidden on Windows: '$RawPath'"
        exit 1
    }

    $rawSegmentsCheck = ($RawPath -replace '/', '\') -split '\\'
    foreach ($seg in ($rawSegmentsCheck | Select-Object -Skip 1)) {
        if ($seg -eq "..") {
            Write-Error "[$Label] Parent traversal ('..') is forbidden in boundary root: '$RawPath'"
            exit 1
        }
    }

    $fullLexical = [System.IO.Path]::GetFullPath($RawPath)
    $driveRoot = [System.IO.Path]::GetPathRoot($fullLexical)
    if ([string]::IsNullOrWhiteSpace($driveRoot) -or (-not (Test-Path -LiteralPath $driveRoot))) {
        Write-Error "[$Label] Target drive root does not exist: '$driveRoot'"
        exit 1
    }

    # Check against subst virtual drives via cmd subst listing
    $prevEapSubst = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $substLines = @(& subst 2>$null)
    } finally {
        $ErrorActionPreference = $prevEapSubst
    }
    $drivePrefix = $driveRoot.TrimEnd('\').ToUpperInvariant()
    foreach ($sLine in $substLines) {
        if ($sLine -and $sLine.ToUpperInvariant().StartsWith("${drivePrefix}\:")) {
            Write-Error "[$Label] Subst virtual drive is forbidden: '$drivePrefix'"
            exit 1
        }
    }

    $rootItem = Get-Item -LiteralPath $driveRoot -Force
    if (($rootItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        Write-Error "[$Label] Drive root is an unapproved reparse point: '$driveRoot'"
        exit 1
    }

    $relRemainder = $fullLexical.Substring($driveRoot.Length).TrimEnd('\')
    $segments = if ([string]::IsNullOrEmpty($relRemainder)) { @() } else { $relRemainder -split '\\' }

    $reservedNames = @(
        "CON","PRN","AUX","NUL","CONIN$","CONOUT$",
        "COM1","COM2","COM3","COM4","COM5","COM6","COM7","COM8","COM9",
        "LPT1","LPT2","LPT3","LPT4","LPT5","LPT6","LPT7","LPT8","LPT9"
    )

    # Pass 1: Verify ALL existing ancestors and target BEFORE creating anything on disk!
    $cursor = $driveRoot
    foreach ($seg in $segments) {
        if ([string]::IsNullOrEmpty($seg) -or $seg -eq "." -or $seg -eq "..") {
            Write-Error "[$Label] Invalid path segment '$seg' in '$fullLexical'"
            exit 1
        }
        if ($seg.EndsWith(" ") -or $seg.EndsWith(".")) {
            Write-Error "[$Label] Segment with trailing space or period is forbidden: '$seg'"
            exit 1
        }
        if ($seg.IndexOfAny([char[]]'<>:"/\|?*') -ge 0) {
            Write-Error "[$Label] Segment contains illegal character: '$seg'"
            exit 1
        }
        $stem = ($seg -split '\.')[0].ToUpperInvariant()
        if ($reservedNames -contains $stem) {
            Write-Error "[$Label] Windows reserved device name is forbidden: '$seg'"
            exit 1
        }

        $cursor = Join-Path $cursor $seg
        if (Test-Path -LiteralPath $cursor) {
            $item = Get-Item -LiteralPath $cursor -Force
            if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                Write-Error "[$Label] Reparse point / symlink / NTFS junction is forbidden in boundary or ancestor path: '$cursor'"
                exit 1
            }
            if (-not $item.PSIsContainer) {
                Write-Error "[$Label] Expected directory but found file along path: '$cursor'"
                exit 1
            }
        }
    }

    if ($ValidateOnly) {
        return $fullLexical
    }

    # Pass 2: Create missing segments step-by-step and re-verify no reparse point appeared
    $cursor = $driveRoot
    foreach ($seg in $segments) {
        $cursor = Join-Path $cursor $seg
        if (-not (Test-Path -LiteralPath $cursor)) {
            New-Item -ItemType Directory -Path $cursor -Force | Out-Null
        }
        $itemAfter = Get-Item -LiteralPath $cursor -Force
        if (($itemAfter.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0 -or (-not $itemAfter.PSIsContainer)) {
            Write-Error "[$Label] Unsafe reparse point or non-directory detected after creation at: '$cursor'"
            exit 1
        }
    }

    return (Resolve-Path -LiteralPath $fullLexical).Path
}

# S0-R02 Gate Step 0: Validate script repository root AND target ProjectRoot (plus CLI VaultPath if supplied)
# BEFORE creating any subdirectory, .gitkeep, config file, or Python virtual environment!
$RawRepoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
$RepoRoot = Assert-SafeDirectoryAncestorsAndCreate -RawPath $RawRepoRoot -Label "RepoRoot" -ValidateOnly
$RepoRoot = (Resolve-Path -LiteralPath $RepoRoot).Path

if ([string]::IsNullOrWhiteSpace($ProjectRoot)) {
    $ProjectRoot = $RepoRoot
} else {
    $ProjectRoot = Assert-SafeDirectoryAncestorsAndCreate -RawPath $ProjectRoot -Label "ProjectRoot"
}

if (-not [string]::IsNullOrWhiteSpace($VaultPath)) {
    $null = Assert-SafeDirectoryAncestorsAndCreate -RawPath $VaultPath -Label "VaultPath" -ValidateOnly
}

function Find-SystemPython311Plus {
    # Prefer active PATH 'python' first when it is Python 3.12/3.13 (honors CI actions/setup-python & activated envs)
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $prevEapPyPath = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $probe = & python -c "import sys; print(sys.executable if (3,12) <= sys.version_info[:2] <= (3,13) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and (-not [string]::IsNullOrWhiteSpace($probe))) {
                $candidate = ($probe | Out-String).Trim()
                if (Test-Path -LiteralPath $candidate) { return $candidate }
            }
        } catch {} finally {
            $ErrorActionPreference = $prevEapPyPath
        }
    }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($verFlag in @("-3.12", "-3.13", "-3.11", "-3")) {
            $prevEapPy = $ErrorActionPreference
            try {
                $ErrorActionPreference = "Continue"
                $probe = & py $verFlag -c "import sys; print(sys.executable if (3,11) <= sys.version_info[:2] <= (3,13) else '')" 2>$null
                if ($LASTEXITCODE -eq 0 -and (-not [string]::IsNullOrWhiteSpace($probe))) {
                    $candidate = ($probe | Out-String).Trim()
                    if (Test-Path -LiteralPath $candidate) { return $candidate }
                }
            } catch {} finally {
                $ErrorActionPreference = $prevEapPy
            }
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $prevEapPy2 = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $probe = & python -c "import sys; print(sys.executable if sys.version_info >= (3,11) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and (-not [string]::IsNullOrWhiteSpace($probe))) {
                $candidate = ($probe | Out-String).Trim()
                if (Test-Path -LiteralPath $candidate) { return $candidate }
            }
        } catch {} finally {
            $ErrorActionPreference = $prevEapPy2
        }
    }
    return $null
}

# 1. Create required project subdirectories non-destructively
$RequiredProjectDirs = @(
    ".agents\skills",
    "src",
    "scripts",
    "config",
    "config\domains",
    "inbox",
    "workspace",
    "workspace\jobs",
    "review",
    "archive",
    "failed",
    "data",
    "data\models",
    "tests",
    "logs",
    "docs"
)

foreach ($relDir in $RequiredProjectDirs) {
    $fullDir = Join-Path $ProjectRoot $relDir
    if (Test-Path -LiteralPath $fullDir) {
        $item = Get-Item -LiteralPath $fullDir -Force
        if (-not $item.PSIsContainer) {
            Write-Error "Project directory path is occupied by a file: $fullDir"
            exit 1
        }
        if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            Write-Error "Reparse point / NTFS junction detected on project directory: $fullDir"
            exit 1
        }
    } else {
        New-Item -ItemType Directory -Path $fullDir -Force | Out-Null
        Write-Host "[bootstrap] Created directory: $relDir"
    }
}

$GitkeepDirs = @(".agents\skills", "inbox", "workspace", "review", "archive", "failed", "data", "logs")
foreach ($relKeep in $GitkeepDirs) {
    $keepFile = Join-Path (Join-Path $ProjectRoot $relKeep) ".gitkeep"
    if (-not (Test-Path -LiteralPath $keepFile)) {
        [System.IO.File]::WriteAllText($keepFile, "", [System.Text.UTF8Encoding]::new($false))
    }
}

# Ensure config/settings.example.toml exists if bootstrapping a bare skeleton
$ExampleConfig = Join-Path $ProjectRoot "config\settings.example.toml"
$RepoExampleConfig = Join-Path $RepoRoot "config\settings.example.toml"
if (-not (Test-Path -LiteralPath $ExampleConfig)) {
    if (Test-Path -LiteralPath $RepoExampleConfig) {
        Copy-Item -LiteralPath $RepoExampleConfig -Destination $ExampleConfig -Force:$false
        Write-Host "[bootstrap] Seeded config/settings.example.toml"
    } else {
        Write-Error "Missing config/settings.example.toml in both ProjectRoot and RepoRoot."
        exit 1
    }
}

$ReqFile = Join-Path $ProjectRoot "requirements.txt"
$RepoReqFile = Join-Path $RepoRoot "requirements.txt"
if ((-not (Test-Path -LiteralPath $ReqFile)) -and (Test-Path -LiteralPath $RepoReqFile)) {
    Copy-Item -LiteralPath $RepoReqFile -Destination $ReqFile -Force:$false
}

# 2. Virtual environment creation, integrity verification, requirements check & pip check
$ActivePython = $null
$VenvDir = Join-Path $ProjectRoot ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"

if (-not $SkipVenv) {
    if (Test-Path -LiteralPath $VenvDir) {
        $venvDirItem = Get-Item -LiteralPath $VenvDir -Force
        if (($venvDirItem.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            Write-Error "Virtual environment directory (.venv) cannot be a symlink or junction: $VenvDir"
            exit 1
        }
    }
    $venvHealthy = $false
    if (Test-Path -LiteralPath $VenvPython) {
        $prevEapVenv = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $verCheck = & $VenvPython -c "import sys; assert sys.version_info >= (3, 11); print('VENV_OK')" 2>$null
            if ($LASTEXITCODE -eq 0 -and (($verCheck | Out-String).Trim() -eq "VENV_OK")) {
                & $VenvPython -m pip --version >$null 2>$null
                if ($LASTEXITCODE -eq 0) {
                    $venvHealthy = $true
                }
            }
        } catch {
            $venvHealthy = $false
        } finally {
            $ErrorActionPreference = $prevEapVenv
        }
        if (-not $venvHealthy) {
            Write-Error "Existing virtual environment at $VenvDir failed integrity verification (broken Python or pip)."
            exit 1
        }
    } else {
        $sysPy = Find-SystemPython311Plus
        if (-not $sysPy) {
            Write-Error "No compatible Python (>= 3.11) interpreter found to create .venv."
            exit 1
        }
        Write-Host "[bootstrap] Creating isolated virtual environment (.venv)..."
        $prevEapMkVenv = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            & $sysPy -m venv $VenvDir
            $mkVenvExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEapMkVenv
        }
        if ($mkVenvExit -ne 0 -or (-not (Test-Path -LiteralPath $VenvPython))) {
            Write-Error "Failed to create virtual environment at $VenvDir."
            exit 1
        }
    }

    $ActivePython = $VenvPython

    if (Test-Path -LiteralPath $ReqFile) {
        $prevPyPath = $env:PYTHONPATH
        $prevEap = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $env:PYTHONPATH = $RepoRoot
            $null = & $ActivePython -m src.bootstrap_support check-reqs --requirements $ReqFile 2>&1
            $reqsExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEap
            $env:PYTHONPATH = $prevPyPath
        }

        if ($reqsExit -ne 0) {
            Write-Host "[bootstrap] Installing missing/mismatched dependencies from requirements.txt..."
            $prevEap2 = $ErrorActionPreference
            try {
                $ErrorActionPreference = "Continue"
                & $ActivePython -m pip install --disable-pip-version-check -r $ReqFile
                $pipInstallExit = $LASTEXITCODE
            } finally {
                $ErrorActionPreference = $prevEap2
            }
            if ($pipInstallExit -ne 0) {
                Write-Error "Failed to install requirements.txt into .venv."
                exit 1
            }
            $prevPyPath = $env:PYTHONPATH
            $prevEapRe = $ErrorActionPreference
            try {
                $ErrorActionPreference = "Continue"
                $env:PYTHONPATH = $RepoRoot
                & $ActivePython -m src.bootstrap_support check-reqs --requirements $ReqFile
                $reqsAfterExit = $LASTEXITCODE
            } finally {
                $ErrorActionPreference = $prevEapRe
                $env:PYTHONPATH = $prevPyPath
            }
            if ($reqsAfterExit -ne 0) {
                Write-Error "requirements.txt verification failed after pip install."
                exit 1
            }
        } else {
            Write-Host "[bootstrap] All requirements.txt dependencies already satisfied; skipping pip install."
        }
    }

    $prevEapCheck = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        & $ActivePython -m pip check
        $pipCheckExit = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEapCheck
    }
    if ($pipCheckExit -ne 0) {
        Write-Error "pip check reported broken package dependencies in .venv."
        exit 1
    }
} else {
    if (Test-Path -LiteralPath $VenvPython) {
        $ActivePython = $VenvPython
    } else {
        $ActivePython = Find-SystemPython311Plus
    }
    if (-not $ActivePython) {
        Write-Error "No Python (>= 3.11) interpreter available to validate configuration and Vault."
        exit 1
    }
}

# 3. Unified Python config validation + safe Vault directory & 5 base template initialization
$ProjectSeedDir = Join-Path $ProjectRoot "config\obsidian_seed"
$RepoSeedDir = Join-Path $RepoRoot "config\obsidian_seed"
$SeedDir = if (Test-Path -LiteralPath $ProjectSeedDir) { $ProjectSeedDir } else { $RepoSeedDir }

$initArgs = @(
    "-m", "src.bootstrap_support",
    "init-vault",
    "--project-root", $ProjectRoot,
    "--seed-dir", $SeedDir
)
if (-not [string]::IsNullOrWhiteSpace($ConfigPath)) {
    $initArgs += @("--config", $ConfigPath)
}
if (-not [string]::IsNullOrWhiteSpace($VaultPath)) {
    $initArgs += @("--vault-path", $VaultPath)
}

$prevPyPath2 = $env:PYTHONPATH
$prevEapInit = $ErrorActionPreference
try {
    $ErrorActionPreference = "Continue"
    $pyPathRoot = if (Test-Path -LiteralPath (Join-Path $ProjectRoot "src\bootstrap_support.py")) { $ProjectRoot } else { $RepoRoot }
    $env:PYTHONPATH = $pyPathRoot
    $vaultInitOut = & $ActivePython @initArgs
    $initExit = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $prevEapInit
    $env:PYTHONPATH = $prevPyPath2
}

if ($initExit -ne 0) {
    Write-Error "Vault and configuration initialization failed with exit code $initExit."
    exit $initExit
}

Write-Host "[bootstrap] Vault & configuration verified: $vaultInitOut"
Write-Host "[bootstrap] Completed safely without overwriting existing files."
exit 0
