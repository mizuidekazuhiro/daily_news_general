$ErrorActionPreference='Stop'
$base=Join-Path $env:LOCALAPPDATA 'CompanyIntelligence\watch'
$cfg=Get-Content -Raw -LiteralPath (Join-Path $base 'trial-owner.json') -Encoding UTF8 | ConvertFrom-Json
if ((Get-Date).ToUniversalTime() -ge [datetimeoffset]::Parse($cfg.end).UtcDateTime) { exit 0 }
if ($env:CI -or $env:GITHUB_ACTIONS -or $cfg.host -ne [System.Net.Dns]::GetHostName()){throw 'Wrong host'}
$release=Join-Path $base ('trial\'+$cfg.sha)
if ((Resolve-Path -LiteralPath $PSScriptRoot).Path -ne (Join-Path $release 'scripts')){throw 'Release mismatch'}
foreach ($f in $cfg.files) {
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $release $f.path)).Hash -ne $f.hash) {throw 'Release mismatch'}
}
Set-Location -LiteralPath $release
$env:PYTHONPATH=$null
$env:NOTION_TOKEN=$null
$env:PYTHONUTF8='1'
$cred=Import-Clixml -LiteralPath (Join-Path $env:LOCALAPPDATA $cfg.credential)
if ($cred -isnot [System.Security.SecureString]){throw 'Credential unavailable'}
$env:OPENAI_API_KEY=[System.Net.NetworkCredential]::new('', $cred).Password
try {
    & $cfg.python -B -s -m src.intelligence_watch_trial
    $code=$LASTEXITCODE
} finally { $env:OPENAI_API_KEY=$null }
exit $code
