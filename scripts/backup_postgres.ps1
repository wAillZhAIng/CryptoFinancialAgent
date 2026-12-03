# Daily PostgreSQL Backup Script (Windows PowerShell)
param(
    [string]$ContainerName = "cryptoagent-postgres",
    [string]$DbUser = "cryptoagent",
    [string]$DbName = "cryptoagent",
    [string]$OutDir = "d:\cryptoagent\backups",
    [int]$KeepDays = 14
)

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$outFile = Join-Path $OutDir "cryptoagent_$ts.sql"

docker exec $ContainerName pg_dump -U $DbUser -d $DbName --clean --if-exists > $outFile
if ($LASTEXITCODE -ne 0) {
    Write-Error "pg_dump failed!"
    exit 1
}

# Prune old backups
Get-ChildItem -Path $OutDir -Filter "cryptoagent_*.sql" |
    Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-$KeepDays) } |
    Remove-Item -Force

Write-Output "Backup saved to $outFile"
