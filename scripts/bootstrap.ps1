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

$RepoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path

if ([string]::IsNullOrWhiteSpace($ProjectRoot)) {
    $ProjectRoot = $RepoRoot
} else {
    $projRootAnchor = [System.IO.Path]::GetPathRoot($ProjectRoot)
    if (-not [string]::IsNullOrWhiteSpace($projRootAnchor) -and (-not (Test-Path -LiteralPath $projRootAnchor))) {
        Write-Error "ProjectRoot drive does not exist: $projRootAnchor"
        exit 1
    }
    if (-not (Test-Path -LiteralPath $ProjectRoot)) {
        New-Item -ItemType Directory -Path $ProjectRoot -Force | Out-Null
    }
    $ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).Path
}

function Find-SystemPython311Plus {
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($verFlag in @("-3.11", "-3.12", "-3")) {
            try {
                $probe = & py $verFlag -c "import sys; print(sys.executable if sys.version_info >= (3,11) else '')" 2>$null
                if ($LASTEXITCODE -eq 0 -and (-not [string]::IsNullOrWhiteSpace($probe))) {
                    $candidate = ($probe | Out-String).Trim()
                    if (Test-Path -LiteralPath $candidate) { return $candidate }
                }
            } catch {}
        }
    }
    if (Get-Command python -ErrorAction SilentlyContinue) {
        try {
            $probe = & python -c "import sys; print(sys.executable if sys.version_info >= (3,11) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and (-not [string]::IsNullOrWhiteSpace($probe))) {
                $candidate = ($probe | Out-String).Trim()
                if (Test-Path -LiteralPath $candidate) { return $candidate }
            }
        } catch {}
    }
    return $null
}

# 1. Create required project subdirectories non-destructively
$RequiredProjectDirs = @(
    ".agents\skills",
    "src",
    "scripts",
    "config",
    "inbox",
    "workspace",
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
    $venvHealthy = $false
    if (Test-Path -LiteralPath $VenvPython) {
        try {
            $verCheck = & $VenvPython -c "import sys; assert sys.version_info >= (3, 11); print('VENV_OK')" 2>$null
            if ($LASTEXITCODE -eq 0 -and (($verCheck | Out-String).Trim() -eq "VENV_OK")) {
                & $VenvPython -m pip --version >$null 2>$null
                if ($LASTEXITCODE -eq 0) {
                    $venvHealthy = $true
                }
            }
        } catch {
            $venvHealthy = $false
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
        & $sysPy -m venv $VenvDir
        if ($LASTEXITCODE -ne 0 -or (-not (Test-Path -LiteralPath $VenvPython))) {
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
            try {
                $env:PYTHONPATH = $RepoRoot
                & $ActivePython -m src.bootstrap_support check-reqs --requirements $ReqFile
                if ($LASTEXITCODE -ne 0) {
                    Write-Error "requirements.txt verification failed after pip install."
                    exit 1
                }
            } finally {
                $env:PYTHONPATH = $prevPyPath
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
