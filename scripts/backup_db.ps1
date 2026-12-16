<#
.SYNOPSIS
    Backup AIVORA SQLite database and uploaded user files on Windows.
#>
param(
    [string]$BackupRoot = "$PSScriptRoot\..\backups"
)

$ErrorActionPreference = "Stop"
$Stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$TargetDir = Join-Path $BackupRoot "aivora_backup_$Stamp"
New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null

$DbFile = "$PSScriptRoot\..\backend\data\aivora.db"
$UploadsDir = "$PSScriptRoot\..\uploads"

if (Test-Path $DbFile) {
    # Use Python sqlite3 online backup API for crash-consistent snapshot
    & "$PSScriptRoot\..\backend\.venv\Scripts\python.exe" -c "import sqlite3; src=sqlite3.connect(r'$DbFile'); dst=sqlite3.connect(r'$TargetDir\aivora.db'); src.backup(dst); dst.close(); src.close()"
    Write-Host "[OK] SQLite database backed up to $TargetDir\aivora.db" -ForegroundColor Green
} else {
    Write-Host "[INFO] Local SQLite DB not found at $DbFile (if using PostgreSQL, use pg_dump)." -ForegroundColor Yellow
}

if (Test-Path $UploadsDir) {
    Copy-Item -Path $UploadsDir -Destination (Join-Path $TargetDir "uploads") -Recurse -Force
    Write-Host "[OK] Uploaded files backed up to $TargetDir\uploads" -ForegroundColor Green
}
