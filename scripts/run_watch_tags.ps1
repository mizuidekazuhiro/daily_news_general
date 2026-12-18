$ErrorActionPreference='Stop'
$base=Join-Path $env:LOCALAPPDATA 'CompanyIntelligence\tag-review'
$cfg=Get-Content -LiteralPath (Join-Path $base 'owner.json') -Encoding UTF8 -Raw | ConvertFrom-Json
if ($env:CI -or $env:GITHUB_ACTIONS -or $cfg.host -ne [System.Net.Dns]::GetHostName() -or (Get-TimeZone).Id -ne 'Tokyo Standard Time'){throw 'Host mismatch'}
$release=Join-Path $base ('releases\'+$cfg.sha)
if ((Resolve-Path -LiteralPath $PSScriptRoot).Path -ne (Join-Path $release 'scripts')){throw 'Release mismatch'}
foreach($f in $cfg.files){
 if ((Get-FileHash -LiteralPath (Join-Path $release $f.path) -Algorithm SHA256).Hash -ne $f.hash){throw 'Invalid release'}
}
Set-Location -LiteralPath $release
$env:PYTHONUTF8='1'
$env:PYTHONPATH=$null
$env:OPENAI_API_KEY=$null
$env:NOTION_TOKEN=$null
try {
 foreach ($key in @('NOTION_TOKEN','OPENAI_API_KEY')){
  if ($key -eq 'OPENAI_API_KEY' -and (Test-Path -LiteralPath "$base\stop-ai")){continue}
  $cred=Import-Clixml -LiteralPath (Join-Path $env:LOCALAPPDATA "CodexMigrationBatchJobs\daily_news_general\remaining-secrets\$key.clixml")
  if ($cred -isnot [System.Security.SecureString]) {throw 'Credential unavailable'}
  [Environment]::SetEnvironmentVariable($key,[System.Net.NetworkCredential]::new('', $cred).Password,'Process')
 }
 & $cfg.python -I -B -X utf8 -c 'import sys;sys.path.insert(0,sys.argv[1]);from src.intelligence_watch_tag_review import main;main()' $release
 if($LASTEXITCODE -ne 0){throw 'Tag review failed'}
} finally {
 $env:OPENAI_API_KEY=$null
 $env:NOTION_TOKEN=$null
}
