param([switch]$Backfill)
$ErrorActionPreference = 'Stop'
$root = Join-Path $env:LOCALAPPDATA 'CompanyIntelligence\watch'
$cfg = Get-Content -Raw -LiteralPath (Join-Path $root 'watch-owner.json') -Encoding UTF8 | ConvertFrom-Json
$release = Join-Path $root ('releases\' + $cfg.sha)
if ((Resolve-Path -LiteralPath $PSScriptRoot).Path -ne (Join-Path $release 'scripts')) { throw 'Release mismatch' }
$manifest = Get-Content -LiteralPath (Join-Path $release 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($f in $manifest.files) {
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $release $f.path)).Hash -ne $f.hash) { throw 'Source mismatch' }
}
$cred = Import-Clixml -LiteralPath (Join-Path $env:LOCALAPPDATA $cfg.credential)
if ($cred -isnot [System.Security.SecureString]) { throw 'Invalid credential' }
Set-Location -LiteralPath $release
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:OPENAI_API_KEY = $null
$env:PYTHONPATH = $null
$env:NOTION_TOKEN = [System.Net.NetworkCredential]::new('', $cred).Password
try {
    if ($Backfill) {
        & $cfg.python -B -s -m src.intelligence_watch_local --backfill
    } else {
        & $cfg.python -B -s -m src.intelligence_watch_local
    }
    $status = $LASTEXITCODE
} finally { $env:NOTION_TOKEN = $null }
exit $status
