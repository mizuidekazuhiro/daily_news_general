param([Parameter(Mandatory=$true)][ValidateSet('bulletin','checks')][string]$Job)
$ErrorActionPreference='Stop'
$root=Join-Path $env:LOCALAPPDATA 'CompanyIntelligence\watch'
$homeDir=Join-Path $root $Job
$cfg=Get-Content -LiteralPath (Join-Path $homeDir 'target.json') -Encoding UTF8 -Raw | ConvertFrom-Json
if ($env:CI -or $env:GITHUB_ACTIONS -or $cfg.host -ne [System.Net.Dns]::GetHostName()) {throw 'Host mismatch'}
$release=Join-Path $homeDir $cfg.release
if ((Resolve-Path -LiteralPath $PSScriptRoot).Path -ne (Join-Path $release 'scripts')){throw 'Release mismatch'}
foreach($f in $cfg.files){
 if ((Get-FileHash -LiteralPath (Join-Path $release $f.path) -Algorithm SHA256).Hash -ne $f.hash){throw 'Invalid release'}
}
Set-Location -LiteralPath $release
$env:PYTHONUTF8='1'
$env:NOTION_TOKEN=$null
$env:OPENAI_API_KEY=$null
$env:PYTHONPATH=$null
$env:WATCH_PUBLISH_KEY=$null
$key=if($Job -eq 'bulletin'){'NOTION_TOKEN'}else{'OPENAI_API_KEY'}
$cred=Import-Clixml -LiteralPath (Join-Path $env:LOCALAPPDATA "CodexMigrationBatchJobs\daily_news_general\remaining-secrets\$key.clixml")
if ($cred -isnot [System.Security.SecureString]) {throw 'Credential unavailable'}
try {
 if ($Job -eq 'bulletin'){
  $env:WATCH_PUBLISH_KEY=[System.Net.NetworkCredential]::new('', $cred).Password
  & $cfg.python -B -s -m src.intelligence_watch_bulletin
 }else{
  $env:OPENAI_API_KEY=[System.Net.NetworkCredential]::new('', $cred).Password
  & $cfg.python -B -s -m src.intelligence_watch_checks
 }
 $code=$LASTEXITCODE
}finally{
 $env:WATCH_PUBLISH_KEY=$null
 $env:OPENAI_API_KEY=$null
}
exit $code
