# Voz de Windows: el mismo asistente, las mismas cuentas y el mismo historial que la web.
Add-Type -AssemblyName System.Speech
Add-Type -AssemblyName System.Net.Http
$port = if ($env:JARVIS_PORT) { $env:JARVIS_PORT } else { '8787' }
$base = "http://127.0.0.1:$port"
$mutex = New-Object Threading.Mutex($false, 'Local\JarvisDesktop')
try { $owner = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owner = $true }
if (-not $owner) { $mutex.Dispose(); exit }

function Set-Activity([string]$state, [string]$text = '') {
    try {
        $json = @{state=$state; text=$text} | ConvertTo-Json -Compress
        Invoke-RestMethod "$base/api/activity" -Method Post -ContentType 'application/json; charset=utf-8' `
            -Body ([Text.Encoding]::UTF8.GetBytes($json)) -TimeoutSec 2 | Out-Null
    } catch { }
}

function Say([string]$phrase, [string]$visible) {
    Set-Activity 'speaking' $visible
    Write-Host $phrase
    $voice.Speak($phrase)
}

function Speak-Pending([string]$text, [ref]$cursor, [bool]$finished) {
    while ($cursor.Value -lt $text.Length) {
        $rest = $text.Substring($cursor.Value)
        $boundary = [regex]::Match($rest, '(?s)^.*?(?:[.!?…](?=\s|$)|\n)|^.{100,155}\s')
        if ($boundary.Success) { $length = $boundary.Length }
        elseif ($finished) { $length = $rest.Length }
        else { break }
        $cursor.Value += $length
        $phrase = $rest.Substring(0, $length).Trim()
        if ($phrase) { Say $phrase $text.Substring(0, $cursor.Value) }
    }
}

function Ask-Jarvis([string]$text) {
    $offset = [int][TimeZoneInfo]::Local.GetUtcOffset([DateTime]::Now).TotalMinutes
    $payload = @{text=$text; offset=$offset} | ConvertTo-Json -Compress
    $req = New-Object Net.Http.HttpRequestMessage([Net.Http.HttpMethod]::Post, "$base/api/chat/stream")
    $req.Content = New-Object Net.Http.StringContent($payload, [Text.Encoding]::UTF8, 'application/json')
    $response = $null
    $reader = $null
    try {
        $response = $http.SendAsync($req, [Net.Http.HttpCompletionOption]::ResponseHeadersRead).GetAwaiter().GetResult()
        $null = $response.EnsureSuccessStatusCode()
        $reader = New-Object IO.StreamReader($response.Content.ReadAsStreamAsync().Result, [Text.Encoding]::UTF8)
        $answer = ''
        $cursor = 0
        while ($null -ne ($line = $reader.ReadLine())) {
            $event = $line | ConvertFrom-Json
            if ($event.error) { throw $event.error }
            if ($event.delta) {
                $answer += $event.delta
                Speak-Pending $answer ([ref]$cursor) $false
            }
            if ($event.done) {
                $action = $event.action
                if ($action.navigate) {
                    if ($action.type -eq 'open' -and $action.url -match '^https://') { Start-Process $action.url }
                    elseif ($action.type -eq 'connect' -and $action.url -match '^/api/(google|spotify)/connect$') {
                        Start-Process ($base + $action.url)
                    }
                }
                Speak-Pending $event.answer ([ref]$cursor) $true
                return
            }
        }
        throw 'Respuesta interrumpida.'
    } finally {
        if ($reader) { $reader.Dispose() }
        if ($response) { $response.Dispose() }
        $req.Dispose()
    }
}

$http = New-Object Net.Http.HttpClient
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
$recognizer = $null
try {
    try { Start-Process chrome "--app=$base" -ErrorAction Stop }
    catch { try { Start-Process msedge "--app=$base" -ErrorAction Stop } catch { Start-Process $base } }
    $spanishVoice = $voice.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'es-*' } | Select-Object -First 1
    if ($spanishVoice) { $voice.SelectVoice($spanishVoice.VoiceInfo.Name) }
    $spanish = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers() |
        Where-Object { $_.Culture.Name -like 'es-*' } | Select-Object -First 1
    if (-not $spanish) { return } # La interfaz conserva dictado del navegador y teclado.
    $recognizer = New-Object System.Speech.Recognition.SpeechRecognitionEngine($spanish)
    $recognizer.SetInputToDefaultAudioDevice()
    $recognizer.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
    $waiting = $false
    while ($true) {
        $heard = $recognizer.Recognize([TimeSpan]::FromSeconds(10))
        if (-not $heard) { $waiting = $false; Set-Activity 'idle'; continue }
        $inputText = $heard.Text.Trim().TrimEnd('.', '?', '!')
        if ($inputText -match '^(?:(?:oye|hey)[, ]+)?jarvis\b[\s,.:]*(.*)$') { $inputText = $Matches[1] }
        elseif (-not $waiting) { continue }
        try {
            if ((Invoke-RestMethod "$base/api/activity" -TimeoutSec 2).browserMic) { $waiting = $false; continue }
        } catch { }
        if (-not $inputText) {
            $waiting = $true
            Say 'Dime.' 'Dime.'
            Set-Activity 'listening'
            continue
        }
        $waiting = $false
        if ($inputText -match '^(termina|adiós|hasta luego|apágate)$') { Say 'Hasta luego.' 'Hasta luego.'; break }
        Set-Activity 'thinking'
        try { Ask-Jarvis $inputText }
        catch { Say 'No pude completar la respuesta. Comprueba la conexión con Jarvis.' 'Comprueba la conexión con Jarvis.' }
        Set-Activity 'idle'
    }
} finally {
    Set-Activity 'idle'
    if ($recognizer) { $recognizer.Dispose() }
    $voice.Dispose()
    $http.Dispose()
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
