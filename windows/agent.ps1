$ErrorActionPreference = "Stop"

$Root = "C:\ProgramData\InternetMonitorAgent"
$DataFile = Join-Path $Root "samples.jsonl"
$ErrorFile = Join-Path $Root "agent_errors.log"

$ExpectedGuid = "BDA4340B-AA4D-490B-87C0-1912DE2A0E6E"
$ExpectedMac = "60-CF-84-AC-25-FB"
$IntervalSeconds = 1

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-DurableLine {
    param(
        [string]$Path,
        [string]$Line
    )

    $bytes = $Utf8NoBom.GetBytes($Line + [Environment]::NewLine)
    $stream = New-Object System.IO.FileStream(
        $Path,
        [System.IO.FileMode]::Append,
        [System.IO.FileAccess]::Write,
        [System.IO.FileShare]::Read
    )

    try {
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush($true)
    }
    finally {
        $stream.Dispose()
    }
}

function Write-AgentError {
    param([string]$Message)

    $line = "$(Get-Date -Format o) $Message"
    Add-Content -LiteralPath $ErrorFile -Value $line -Encoding UTF8
}

$adapter = Get-NetAdapter |
    Where-Object {
        $_.InterfaceGuid.ToString().Trim("{}") -eq $ExpectedGuid
    } |
    Select-Object -First 1

if (-not $adapter) {
    throw "Configured network adapter GUID was not found."
}

if ($adapter.MacAddress -ne $ExpectedMac) {
    throw "Adapter MAC address does not match the configured hardware."
}

$bootTime = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString("o")
$previous = $null

if (Test-Path $DataFile) {
    $lastLine = Get-Content -LiteralPath $DataFile -Tail 1
    if ($lastLine) {
        try {
            $previous = $lastLine | ConvertFrom-Json
        }
        catch {
            Write-AgentError "Could not parse last sample. Starting with a new baseline."
        }
    }
}

Write-Host "Internet Monitor Agent started."
Write-Host "Adapter: $($adapter.Name)"
Write-Host "MAC: $ExpectedMac"
Write-Host "Boot time UTC: $bootTime"
Write-Host "Data file: $DataFile"
Write-Host "Press Ctrl+C to stop this test run."

while ($true) {
    try {
        $adapter = Get-NetAdapter |
            Where-Object {
                $_.InterfaceGuid.ToString().Trim("{}") -eq $ExpectedGuid
            } |
            Select-Object -First 1

        if (-not $adapter -or $adapter.Status -ne "Up") {
            throw "Configured network adapter is unavailable or disconnected."
        }

        if ($adapter.MacAddress -ne $ExpectedMac) {
            throw "Adapter MAC address changed. Sampling stopped for safety."
        }

        $stats = Get-NetAdapterStatistics -Name $adapter.Name
        $now = [DateTime]::UtcNow

        $deltaReceived = $null
        $deltaSent = $null
        $sampleStatus = "baseline"

        if (
            $previous -and
            $previous.boot_time_utc -eq $bootTime -and
            $previous.adapter_guid -eq $ExpectedGuid
        ) {
            if (
                [long]$stats.ReceivedBytes -ge [long]$previous.received_bytes -and
                [long]$stats.SentBytes -ge [long]$previous.sent_bytes
            ) {
                $deltaReceived = [long]$stats.ReceivedBytes - [long]$previous.received_bytes
                $deltaSent = [long]$stats.SentBytes - [long]$previous.sent_bytes
                $sampleStatus = "ok"
            }
            else {
                $sampleStatus = "counter_reset"
            }
        }

        $record = [PSCustomObject]@{
            sample_id          = [Guid]::NewGuid().ToString()
            timestamp_utc      = $now.ToString("o")
            boot_time_utc      = $bootTime
            adapter_guid       = $ExpectedGuid
            mac_address        = $ExpectedMac
            received_bytes     = [long]$stats.ReceivedBytes
            sent_bytes         = [long]$stats.SentBytes
            delta_received_bytes = $deltaReceived
            delta_sent_bytes   = $deltaSent
            sample_status      = $sampleStatus
        }

        $json = $record | ConvertTo-Json -Compress
        Write-DurableLine -Path $DataFile -Line $json

        $previous = $record

        Write-Host (
            "{0} | RX={1} | TX={2} | Status={3}" -f
            $now.ToString("HH:mm:ss"),
            $record.received_bytes,
            $record.sent_bytes,
            $sampleStatus
        )
    }
    catch {
        Write-AgentError $_.Exception.Message
        Write-Warning $_.Exception.Message
    }

    Start-Sleep -Seconds $IntervalSeconds
}
