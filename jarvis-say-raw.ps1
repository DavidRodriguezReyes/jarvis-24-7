param(
    [Parameter(Mandatory = $true)][string]$TextFile,
    [Parameter(Mandatory = $true)][string]$WavFile
)
$ErrorActionPreference = 'Stop'

$texto = (Get-Content -LiteralPath $TextFile -Raw -Encoding UTF8).Trim()
if (-not $texto) { throw 'No hay texto para sintetizar.' }

$voz = New-Object -ComObject SAPI.SpVoice
try {
    $cat = New-Object -ComObject SAPI.SpObjectTokenCategory
    $cat.SetId('HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech_OneCore\Voices', $false)
    $pablo = $cat.EnumerateTokens() | Where-Object { $_.GetDescription() -like '*Pablo*' } | Select-Object -First 1
    if ($pablo) { $voz.Voice = $pablo }
} catch {}

$voz.Rate = -1
$flujo = New-Object -ComObject SAPI.SpFileStream
$flujo.Open($WavFile, 3)
try {
    $voz.AudioOutputStream = $flujo
    # 2 = SVSFIsNotXML: evita que `<`, `&` o comillas se interpreten como SSML.
    $voz.Speak($texto, 2) | Out-Null
} finally {
    $flujo.Close()
}
