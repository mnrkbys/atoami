#Requires -RunAsAdministrator
<#
.SYNOPSIS
  Builds a small NTFS test volume (VHDX) whose USN journal has range tracking on,
  then overwrites, extends and truncates a large file so that $J holds USN_RECORD_V4 records.

.DESCRIPTION
  Steps:
    1. Create an expandable VHDX, attach it, make one NTFS partition and assign a drive letter (diskpart)
    2. Create the USN journal and turn on range tracking (fsutil usn)
    3. Write files and record every operation (UTC time, file, offset, length) to operations.csv
    4. Save fsutil's view of the journal (queryjournal, readjournal with maxver=4) for comparison
    5. Detach the VHDX, which flushes the volume

  Everything is written to the directory of -VhdPath. The script refuses to run if the VHDX already exists
  or the drive letter is in use. It never touches any other disk.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\make_usn_v4_volume.ps1
#>
param(
    [string]$VhdPath = (Join-Path $PSScriptRoot 'usn_v4.vhdx'),
    [char]$DriveLetter = 'V',
    [int]$SizeMB = 1024,
    # Range tracking: the chunk the ranges are rounded to, and the smallest file size that is tracked.
    [long]$ChunkSize = 16KB,
    [long]$FileSizeThreshold = 1MB
)

$ErrorActionPreference = 'Stop'
$OutDir = Split-Path -Parent $VhdPath
$Volume = "${DriveLetter}:"
$OpsCsv = Join-Path $OutDir 'operations.csv'

function Invoke-Native([string]$Exe, [string[]]$Arguments, [string]$OutFile) {
    Write-Host "> $Exe $($Arguments -join ' ')"
    $output = & $Exe @Arguments 2>&1
    if ($OutFile) { $output | Out-File -FilePath $OutFile -Encoding utf8 } else { $output | Write-Host }
    if ($LASTEXITCODE -ne 0) { throw "$Exe failed with exit code $LASTEXITCODE" }
}

function Invoke-Diskpart([string[]]$Lines) {
    $script = [System.IO.Path]::GetTempFileName()
    try {
        Set-Content -Path $script -Value $Lines -Encoding ascii
        Invoke-Native 'diskpart.exe' @('/s', $script)
    } finally {
        Remove-Item $script -ErrorAction SilentlyContinue
    }
}

$Operations = New-Object System.Collections.Generic.List[object]
function Add-Operation([string]$Step, [string]$File, [string]$Operation, [long]$Offset, [long]$Length) {
    $Operations.Add([pscustomobject]@{
        time_utc  = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.fffffffZ')
        step      = $Step
        file      = $File
        operation = $Operation
        offset    = $Offset
        length    = $Length
    })
}

$Random = New-Object System.Random 20261016
function New-Bytes([int]$Length) {
    $buffer = New-Object byte[] $Length
    $Random.NextBytes($buffer)
    return , $buffer
}

function Open-File([string]$Path, [System.IO.FileMode]$Mode) {
    return New-Object System.IO.FileStream($Path, $Mode, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
}

function Write-At([System.IO.FileStream]$Stream, [string]$Step, [string]$File, [long]$Offset, [int]$Length) {
    $bytes = New-Bytes $Length
    $Stream.Seek($Offset, [System.IO.SeekOrigin]::Begin) | Out-Null
    $Stream.Write($bytes, 0, $Length)
    Add-Operation $Step $File 'write' $Offset $Length
}

# --- Preconditions -------------------------------------------------------------------------------
if (Test-Path $VhdPath) { throw "$VhdPath already exists. Move it away or pass another -VhdPath." }
if (Test-Path "${DriveLetter}:\") { throw "Drive ${DriveLetter}: is in use. Pass another -DriveLetter." }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

# --- 1. Volume ------------------------------------------------------------------------------------
Invoke-Diskpart @(
    "create vdisk file=`"$VhdPath`" maximum=$SizeMB type=expandable",
    "select vdisk file=`"$VhdPath`"",
    'attach vdisk',
    'convert gpt',
    'create partition primary',
    'format fs=ntfs quick label=USNV4',
    "assign letter=$DriveLetter"
)
Start-Sleep -Seconds 3
if (-not (Test-Path "${DriveLetter}:\")) { throw "Drive ${DriveLetter}: did not appear after diskpart." }

try {
    # --- 2. USN journal with range tracking -------------------------------------------------------
    Invoke-Native 'fsutil.exe' @('usn', 'createjournal', 'm=33554432', 'a=4194304', $Volume)
    Invoke-Native 'fsutil.exe' @('usn', 'enablerangetracking', "c=$ChunkSize", "s=$FileSizeThreshold", $Volume)
    Invoke-Native 'fsutil.exe' @('usn', 'queryjournal', $Volume) (Join-Path $OutDir 'queryjournal_before.txt')
    Get-Content (Join-Path $OutDir 'queryjournal_before.txt') | Write-Host

    $Big = "${DriveLetter}:\big.bin"
    $Small = "${DriveLetter}:\small.bin"

    # --- 3. File operations -----------------------------------------------------------------------
    # A: create a 64 MiB file (above the threshold) in 1 MiB writes
    $s = Open-File $Big ([System.IO.FileMode]::CreateNew)
    try { for ($i = 0; $i -lt 64; $i++) { Write-At $s 'A-create' 'big.bin' ($i * 1MB) 1MB } } finally { $s.Dispose() }
    Start-Sleep -Seconds 2

    # B: overwrite three 4 KiB blocks far apart, in one open/close
    $s = Open-File $Big ([System.IO.FileMode]::Open)
    try { foreach ($o in @(1MB, 24MB, 48MB)) { Write-At $s 'B-overwrite-3' 'big.bin' $o 4KB } } finally { $s.Dispose() }
    Start-Sleep -Seconds 2

    # C: overwrite 300 scattered 4 KiB blocks (128 KiB apart), enough to need more than one V4 record
    $s = Open-File $Big ([System.IO.FileMode]::Open)
    try { for ($i = 0; $i -lt 300; $i++) { Write-At $s 'C-overwrite-300' 'big.bin' (2MB + $i * 128KB) 4KB } } finally { $s.Dispose() }
    Start-Sleep -Seconds 2

    # D: unaligned writes: a few bytes inside one chunk, and a write that spans several chunks
    $s = Open-File $Big ([System.IO.FileMode]::Open)
    try {
        Write-At $s 'D-unaligned' 'big.bin' 5000 100
        Write-At $s 'D-unaligned' 'big.bin' 40000 50000
    } finally { $s.Dispose() }
    Start-Sleep -Seconds 2

    # E: append 2 MiB
    $s = Open-File $Big ([System.IO.FileMode]::Open)
    try { Write-At $s 'E-extend' 'big.bin' (64MB) 2MB } finally { $s.Dispose() }
    Start-Sleep -Seconds 2

    # F: truncate to 32 MiB
    $s = Open-File $Big ([System.IO.FileMode]::Open)
    try { $s.SetLength(32MB); Add-Operation 'F-truncate' 'big.bin' 'set_length' 32MB 0 } finally { $s.Dispose() }
    Start-Sleep -Seconds 2

    # G: a file below the threshold, created and then overwritten (expect no V4)
    $s = Open-File $Small ([System.IO.FileMode]::CreateNew)
    try { Write-At $s 'G-small' 'small.bin' 0 64KB } finally { $s.Dispose() }
    $s = Open-File $Small ([System.IO.FileMode]::Open)
    try { Write-At $s 'G-small' 'small.bin' 4096 4096 } finally { $s.Dispose() }
    Start-Sleep -Seconds 2

    # H: the large file again, overwrite after the truncation (one block)
    $s = Open-File $Big ([System.IO.FileMode]::Open)
    try { Write-At $s 'H-overwrite-after-truncate' 'big.bin' 16MB 4KB } finally { $s.Dispose() }

    $Operations | Export-Csv -Path $OpsCsv -NoTypeInformation -Encoding utf8

    # --- 4. fsutil's view, for comparison with what we read from $J -------------------------------
    Invoke-Native 'fsutil.exe' @('file', 'queryfileid', $Big) (Join-Path $OutDir 'fileid_big.txt')
    Invoke-Native 'fsutil.exe' @('file', 'queryfileid', $Small) (Join-Path $OutDir 'fileid_small.txt')
    Invoke-Native 'fsutil.exe' @('usn', 'queryjournal', $Volume) (Join-Path $OutDir 'queryjournal_after.txt')
    try {
        Invoke-Native 'fsutil.exe' @('usn', 'readjournal', $Volume, 'minver=2', 'maxver=4') (Join-Path $OutDir 'readjournal_maxver4.txt')
    } catch {
        Write-Warning "readjournal with maxver=4 failed: $_ (the VHDX is still usable)"
    }
} finally {
    # --- 5. Detach (flushes the volume) -----------------------------------------------------------
    Invoke-Diskpart @("select vdisk file=`"$VhdPath`"", 'detach vdisk')
}

Write-Host ''
Write-Host "Done. Files in ${OutDir}:"
Get-ChildItem $OutDir | Format-Table Name, Length -AutoSize | Out-String | Write-Host
