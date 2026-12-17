param([Parameter(Mandatory=$true)][string]$Folder)
# Rendered local PNGs only. Emit separate observations, never amend a source fact.
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null=[Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime]
$method=[System.WindowsRuntimeSystemExtensions].GetMethods()|Where-Object{$_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'}|Select-Object -First 1
function Resolve-WatchTask($operation,$type){
 $t=$method.MakeGenericMethod($type).Invoke($null,@($operation))
 if(!$t.Wait(40000)){throw 'timeout'}
 return $t.Result
}
$Folder=(Resolve-Path -LiteralPath $Folder).Path
foreach($lang in [Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages){
 if($lang.LanguageTag -notmatch '^(en-US|ja)$'){continue}
 $engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
 foreach($item in Get-ChildItem -LiteralPath $Folder -Filter '*.png' -File){
  if($item.BaseName -notmatch '^[0-9a-f]{64}-\d+$' -or $item.Length -gt 32MB){continue}
  $path=$item.FullName+'.'+$lang.LanguageTag+'.json'
  if(Test-Path -LiteralPath $path){continue}
  $bmp=$null;$stream=$null
  try{
   $src=Resolve-WatchTask ([Windows.Storage.StorageFile]::GetFileFromPathAsync($item.FullName)) ([Windows.Storage.StorageFile])
   $stream=Resolve-WatchTask ($src.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
   $dec=Resolve-WatchTask ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
   if($dec.PixelWidth*$dec.PixelHeight -gt 16000000){throw 'size'}
   $bmp=Resolve-WatchTask ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
   $result=Resolve-WatchTask ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
   $rows=foreach($line in $result.Lines){
    $words=foreach($w in $line.Words){$r=$w.BoundingRect;@{text=$w.Text;box=@($r.X,$r.Y,$r.Width,$r.Height)}}
    @{text=$line.Text;words=@($words)}
   }
   $value=@{lines=@($rows);review=$true;engine='Windows.Media.Ocr';lang=$lang.LanguageTag;size=@($dec.PixelWidth,$dec.PixelHeight)}
   [IO.File]::WriteAllText(($path+'.tmp'),($value|ConvertTo-Json -Depth 9 -Compress),[Text.UTF8Encoding]::new($false))
   [IO.File]::Move(($path+'.tmp'),$path)
  }finally{if($bmp){$bmp.Dispose()};if($stream){$stream.Dispose()}}
 }
}
