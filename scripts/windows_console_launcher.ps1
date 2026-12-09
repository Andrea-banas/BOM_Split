$ErrorActionPreference = 'Stop'
$project = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $project '.venv\Scripts\python.exe'
$launcher = Join-Path $PSScriptRoot 'windows_launcher.py'
$exitCode = 0
$ownsMutex = $false
$mutex = [Threading.Mutex]::new($false, 'Local\BOM_Split_Console_5000')

try {
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        throw "Python environment is missing: $python"
    }

    try {
        $ownsMutex = $mutex.WaitOne([TimeSpan]::FromSeconds(2))
    } catch [Threading.AbandonedMutexException] {
        $ownsMutex = $true
    }
    if (-not $ownsMutex) {
        throw 'BOM Split already has a launch window open.'
    }

    & $python -I -B -X utf8 $launcher
    $startExitCode = $LASTEXITCODE
    if ($startExitCode -ne 0) {
        throw "BOM Split failed to start (exit code $startExitCode)."
    }

    Write-Host 'BOM Split is running. Press Enter in this window to stop safely.'
    try {
        [void][Console]::ReadLine()
    } finally {
        Write-Host 'BOM Split is finishing active requests...'
        & $python -I -B -X utf8 $launcher --stop
        $stopExitCode = $LASTEXITCODE
        if ($stopExitCode -ne 0) {
            throw "BOM Split could not be stopped safely (exit code $stopExitCode). Use Stop_BOM_Split.cmd for service recovery."
        }
    }
    Write-Host 'BOM Split is stopped.'
} catch {
    $exitCode = 1
    Write-Host "BOM Split: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Press Enter to close this window.'
    [void][Console]::ReadLine()
} finally {
    if ($ownsMutex) {
        $mutex.ReleaseMutex()
    }
    $mutex.Dispose()
}

exit $exitCode
