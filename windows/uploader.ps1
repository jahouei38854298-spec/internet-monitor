param([switch]$Once)

$ErrorActionPreference = "Stop"

$Root = "C:\ProgramData\InternetMonitorAgent"
$DataFile = Join-Path $Root "samples.jsonl"
$KeyFile = Join-Path $Root "receiver.key"
$CursorFile = Join-Path $Root "upload_cursor.txt"
$CursorTemp = Join-Path $Root "upload_cursor.tmp"

$Receiver = "http://192.168.80.128:8766/v1/samples"
$Utf8 = New-Object System.Text.UTF8Encoding($false)

$keyText = [IO.File]::ReadAllText($KeyFile).Trim()

if ($keyText -notmatch '^[0-9a-f]{64}$') {
    throw "Invalid receiver key."
}

$keyBytes = New-Object byte[] 32

for ($i = 0; $i -lt 32; $i++) {
    $keyBytes[$i] = [Convert]::ToByte($keyText.Substring($i * 2, 2), 16)
}

$keyText = $null

function Get-NextBatch {
    $offset = 0

    if (Test-Path $CursorFile) {
        $offset = [long]([IO.File]::ReadAllText($CursorFile).Trim())
    }

    $stream = New-Object System.IO.FileStream(
        $DataFile,
        [IO.FileMode]::Open,
        [IO.FileAccess]::Read,
        [IO.FileShare]::ReadWrite
    )

    try {
        if ($offset -gt $stream.Length) {
            throw "Cursor is beyond the sample file."
        }

        $stream.Position = $offset
        $lineBuffer = New-Object System.IO.MemoryStream
        $records = New-Object 'System.Collections.Generic.List[object]'
        $endOffset = $offset

        try {
            while ($true) {
                $b = $stream.ReadByte()

                if ($b -lt 0) {
                    break
                }

                if ($b -eq 10) {
                    $line = [Text.Encoding]::UTF8.GetString(
                        $lineBuffer.ToArray()
                    ).TrimEnd("`r")

                    $lineBuffer.SetLength(0)
                    $endOffset = $stream.Position

                    if ($line.Trim().Length -gt 0) {
                        $records.Add(($line | ConvertFrom-Json))
                    }

                    if ($records.Count -ge 500) {
                        break
                    }
                }
                else {
                    $lineBuffer.WriteByte([byte]$b)
                }
            }
        }
        finally {
            $lineBuffer.Dispose()
        }

        return @{
            Records = $records.ToArray()
            EndOffset = $endOffset
        }
    }
    finally {
        $stream.Dispose()
    }
}

function Save-Cursor {
    param([long]$Offset)

    [IO.File]::WriteAllText(
        $CursorTemp,
        $Offset.ToString(),
        $Utf8
    )

    if (Test-Path $CursorFile) {
        $backupPath = Join-Path $Root "upload_cursor.bak"

        if (Test-Path $backupPath) {
            Remove-Item $backupPath -Force
        }

        [IO.File]::Replace(
            $CursorTemp,
            $CursorFile,
            $backupPath
        )

        if (Test-Path $backupPath) {
            Remove-Item $backupPath -Force
        }
    }
    else {
        [IO.File]::Move($CursorTemp, $CursorFile)
    }
}
Write-Host "Uploader started."

while ($true) {
    try {
        $batch = Get-NextBatch

        if ($batch.Records.Count -eq 0) {
            if ($Once) {
                Write-Host "No complete unsent records remain."
                break
            }

            Start-Sleep -Seconds 1
            continue
        }

        $payload = @{
            samples = @($batch.Records)
        } | ConvertTo-Json -Depth 10 -Compress

        $body = [Text.Encoding]::UTF8.GetBytes($payload)

        $timestamp = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds().ToString()
        $nonce = [Guid]::NewGuid().ToString("N")

        $prefix = [Text.Encoding]::UTF8.GetBytes(
            $timestamp + "`n" + $nonce + "`n"
        )

        $signed = New-Object byte[] ($prefix.Length + $body.Length)

        [Buffer]::BlockCopy($prefix, 0, $signed, 0, $prefix.Length)
        [Buffer]::BlockCopy($body, 0, $signed, $prefix.Length, $body.Length)

        $hmac = [Security.Cryptography.HMACSHA256]::new($keyBytes)

        try {
            $signature = [BitConverter]::ToString(
                $hmac.ComputeHash($signed)
            ).Replace("-", "").ToLowerInvariant()
        }
        finally {
            $hmac.Dispose()
        }

        $headers = @{
            "X-IM-Timestamp" = $timestamp
            "X-IM-Nonce" = $nonce
            "X-IM-Signature" = $signature
        }

        $response = Invoke-RestMethod `
            -Uri $Receiver `
            -Method Post `
            -ContentType "application/json" `
            -Headers $headers `
            -Body $body `
            -TimeoutSec 30

        $expected = @(
            $batch.Records | ForEach-Object { [string]$_.sample_id }
        )

        $acknowledged = @(
            $response.acknowledged_sample_ids |
                ForEach-Object { [string]$_ }
        )

        if ($response.status -ne "accepted") {
            throw "Receiver did not accept the batch."
        }

        if ($acknowledged.Count -ne $expected.Count) {
            throw "Acknowledgment count mismatch. Cursor unchanged."
        }

        $ackSet = New-Object 'System.Collections.Generic.HashSet[string]'

        foreach ($id in $acknowledged) {
            [void]$ackSet.Add($id)
        }

        foreach ($id in $expected) {
            if (-not $ackSet.Contains($id)) {
                throw "A sample was not acknowledged. Cursor unchanged."
            }
        }

        Save-Cursor -Offset $batch.EndOffset

        Write-Host (
            "{0} | Sent={1} | Inserted={2} | Duplicates={3} | Cursor={4}" -f
            (Get-Date -Format "HH:mm:ss"),
            $expected.Count,
            $response.inserted,
            $response.duplicates,
            $batch.EndOffset
        )

        $signed = $null
        $body = $null

    }
    catch {
        Write-Warning $_.Exception.Message

        if ($Once) {
            throw
        }

        Start-Sleep -Seconds 5
    }

    if ($Once) {
        continue
    }
}

$keyBytes = $null
Write-Host "Uploader stopped."