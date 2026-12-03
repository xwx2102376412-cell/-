[CmdletBinding()]
param(
    [string]$ProjectRoot = "",
    [string]$VaultPath = "",
    [switch]$SkipPipInstall
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($ProjectRoot)) {
    $ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
} else {
    if (-not (Test-Path -LiteralPath $ProjectRoot)) {
        New-Item -ItemType Directory -Path $ProjectRoot -Force | Out-Null
    }
    $ProjectRoot = (Resolve-Path -LiteralPath $ProjectRoot).Path
}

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
    "tests",
    "logs",
    "docs"
)

foreach ($relDir in $RequiredProjectDirs) {
    $fullDir = Join-Path $ProjectRoot $relDir
    if (-not (Test-Path -LiteralPath $fullDir)) {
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

$ExampleConfig = Join-Path $ProjectRoot "config\settings.example.toml"
$LocalConfig = Join-Path $ProjectRoot "config\settings.toml"

if (-not (Test-Path -LiteralPath $ExampleConfig)) {
    $defaultToml = @"
[paths]
project_root = "."
vault_path = "../Obsidian-Knowledge-Vault"
inbox_dir = "inbox"
workspace_dir = "workspace"
review_dir = "review"
archive_dir = "archive"
failed_dir = "failed"
data_dir = "data"
logs_dir = "logs"
model_cache_dir = "data/models"

[general]
default_language = "zh"

[workflow]
review_mode = "auto_audit_gate"
watch_enabled = false
source_video_retention = "keep_original"

[security]
allow_cloud_media_upload = false
allow_browser_cookies = false
allow_overwrite_existing_notes = false
"@
    [System.IO.File]::WriteAllText($ExampleConfig, $defaultToml, [System.Text.UTF8Encoding]::new($false))
    Write-Host "[bootstrap] Created config/settings.example.toml"
}

if ([string]::IsNullOrWhiteSpace($VaultPath)) {
    $cfgToRead = if (Test-Path -LiteralPath $LocalConfig) { $LocalConfig } else { $ExampleConfig }
    if (Test-Path -LiteralPath $cfgToRead) {
        $lines = [System.IO.File]::ReadAllLines($cfgToRead, [System.Text.UTF8Encoding]::new($false))
        foreach ($line in $lines) {
            if ($line -match '^\s*vault_path\s*=\s*"([^"]+)"') {
                $rawVault = $Matches[1]
                if ([System.IO.Path]::IsPathRooted($rawVault)) {
                    $VaultPath = $rawVault
                } else {
                    $VaultPath = [System.IO.Path]::GetFullPath((Join-Path $ProjectRoot $rawVault))
                }
                break
            }
        }
    }
}

if (-not [string]::IsNullOrWhiteSpace($VaultPath)) {
    $vaultRootDrive = [System.IO.Path]::GetPathRoot($VaultPath)
    if ([string]::IsNullOrWhiteSpace($vaultRootDrive) -or (Test-Path -LiteralPath $vaultRootDrive)) {
        if (-not (Test-Path -LiteralPath $VaultPath)) {
            New-Item -ItemType Directory -Path $VaultPath -Force | Out-Null
            Write-Host "[bootstrap] Created Vault root: $VaultPath"
        }
        $VaultSubDirs = @(
            "00_知识导航",
            "01_来源笔记",
            "02_原子知识",
            "03_实操SOP",
            "04_案例研究",
            "05_学习测评",
            "06_行动方案",
            "07_待验证知识",
            "90_模板",
            "99_附件"
        )
        foreach ($vSub in $VaultSubDirs) {
            $fullVSub = Join-Path $VaultPath $vSub
            if (-not (Test-Path -LiteralPath $fullVSub)) {
                New-Item -ItemType Directory -Path $fullVSub -Force | Out-Null
                Write-Host "[bootstrap] Created Vault folder: $vSub"
            }
        }
    }
}

if (-not $SkipPipInstall) {
    $VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        $sysPy = $null
        if (Get-Command py -ErrorAction SilentlyContinue) {
            foreach ($ver in @("-3.11", "-3.12", "-3")) {
                $probe = & py $ver -c "import sys; print(sys.executable if sys.version_info >= (3,11) else '')" 2>$null
                if (-not [string]::IsNullOrWhiteSpace($probe) -and (Test-Path -LiteralPath $probe.Trim())) {
                    $sysPy = $probe.Trim()
                    break
                }
            }
        }
        if (-not $sysPy -and (Get-Command python -ErrorAction SilentlyContinue)) {
            $probe = & python -c "import sys; print(sys.executable if sys.version_info >= (3,11) else '')" 2>$null
            if (-not [string]::IsNullOrWhiteSpace($probe) -and (Test-Path -LiteralPath $probe.Trim())) {
                $sysPy = $probe.Trim()
            }
        }
        if (-not $sysPy) {
            throw "No compatible Python (>= 3.11) interpreter found on PATH."
        }
        Write-Host "[bootstrap] Creating virtual environment (.venv)..."
        & $sysPy -m venv (Join-Path $ProjectRoot ".venv")
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to create virtual environment."
        }
    }

    $VenvPytest = Join-Path $ProjectRoot ".venv\Scripts\pytest.exe"
    $ReqFile = Join-Path $ProjectRoot "requirements.txt"
    if ((-not (Test-Path -LiteralPath $VenvPytest)) -and (Test-Path -LiteralPath $ReqFile)) {
        Write-Host "[bootstrap] Installing base test dependencies into .venv..."
        & $VenvPython -m pip install -r $ReqFile
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to install requirements.txt into .venv."
        }
    }
}

Write-Host "[bootstrap] Completed safely without overwriting existing files."
exit 0
