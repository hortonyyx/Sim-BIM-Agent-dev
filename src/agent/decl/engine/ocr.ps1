$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime] | Out-Null
$method=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Length -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'
} | Select-Object -First 1
function Wait-Recognition($op,$type) {
    $method.MakeGenericMethod($type).Invoke($null,@($op)).GetAwaiter().GetResult()
}
$engines=foreach ($tag in 'en-US','zh-Hans-CN') {
    [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new($tag))
}
$rows=foreach ($path in Get-ChildItem -LiteralPath $env:SIMBIM_IMAGES -Filter '*.png') {
    $file=Wait-Recognition ([Windows.Storage.StorageFile]::GetFileFromPathAsync($path.FullName)) ([Windows.Storage.StorageFile])
    $stream=Wait-Recognition ($file.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
    $decoder=Wait-Recognition ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap=Wait-Recognition ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    foreach ($engine in $engines) {
        if (!$engine) {continue}
        $result=Wait-Recognition ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        foreach ($line in $result.Lines) {
            if (!$line.Words.Count) {continue}; $p=$line.Words[0].BoundingRect
            @($path.BaseName,$line.Text,([double]@($p.X)[0] / [double]$bitmap.PixelWidth),([double]@($p.Y)[0] / [double]$bitmap.PixelHeight)) | ConvertTo-Json -Compress
        }
    }
    $bitmap.Dispose()
    $stream.Dispose()
}
[IO.File]::WriteAllLines((Join-Path $env:SIMBIM_IMAGES 'result.txt'),[string[]]@($rows))




