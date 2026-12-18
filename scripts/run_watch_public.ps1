$ErrorActionPreference='Stop'
$env:WATCH_PUBLIC_STARTED=([DateTimeOffset](Get-Process -Id $PID).StartTime).ToUnixTimeSeconds().ToString()
$homeDir=Join-Path $env:LOCALAPPDATA 'CompanyIntelligence\watch\public'
$manifest=Get-Content -LiteralPath (Join-Path $homeDir 'owner.json') -Raw -Encoding UTF8|ConvertFrom-Json
if ($env:CI -or $env:GITHUB_ACTIONS -or $manifest.host -ne [System.Net.Dns]::GetHostName()) {throw 'Host mismatch'}
$release=Join-Path $homeDir $manifest.sha
if ($PSScriptRoot -ne (Join-Path $release 'scripts')){throw 'Release mismatch'}
foreach ($f in $manifest.files){
 if ((Get-FileHash -LiteralPath (Join-Path $release $f.path) -Algorithm SHA256).Hash -ne $f.hash){throw 'Code mismatch'}
}
if ((Get-FileHash -LiteralPath (Join-Path $homeDir 'origins.json')).Hash -ne $manifest.policy){throw 'Policy mismatch'}
$env:PYTHONUTF8='1'
$env:PYTHONPATH=$null
$env:OPENAI_API_KEY=$null
$env:NOTION_TOKEN=$null
$env:WATCH_PUBLISH_KEY=$null
Set-Location -LiteralPath $release
& $manifest.python -I -B -c "import sys,runpy;sys.path[:0]=['.','lib'];runpy.run_module('src.intelligence_watch_public',run_name='__main__')"
exit $LASTEXITCODE
