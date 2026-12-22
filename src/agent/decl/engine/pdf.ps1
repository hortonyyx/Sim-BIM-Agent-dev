param([string]$Source,[string]$Destination)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null
function Wait-PdfOperation($Operation, $ResultType) {
    $method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Length -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1'
    } | Select-Object -First 1
    $method.MakeGenericMethod($ResultType).Invoke($null,@($Operation)).GetAwaiter().GetResult()
}
$file = Wait-PdfOperation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Source)) ([Windows.Storage.StorageFile])
$pdf = Wait-PdfOperation ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
for ($i=0; $i -lt $pdf.PageCount; $i++){
    $page = $pdf.GetPage($i)
    $memory = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
    $size = $page.Size
    $scale = [Math]::Min(4.0, 3000.0 / [Math]::Max($size.Width, $size.Height))
    $options = [Windows.Data.Pdf.PdfPageRenderOptions]::new()
    $options.DestinationWidth = [uint32][Math]::Round($size.Width * $scale)
    $options.DestinationHeight = [uint32][Math]::Round($size.Height * $scale)
    $action = $page.RenderToStreamAsync($memory, $options)
    $method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Length -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' } | Select-Object -First 1
    $method.Invoke($null,@($action)).GetAwaiter().GetResult() | Out-Null
    $memory.Seek(0) | Out-Null
    $stream = [IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($memory)
    $dest = [IO.File]::Create((Join-Path (Resolve-Path $Destination) ("{0}.png" -f ($i+1))))
    try { $stream.CopyTo($dest) } finally { $dest.Dispose(); $stream.Dispose(); $page.Dispose() }
}
