$connections = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if (-not $connections) {
    Write-Host "Clipper is not running on port 8000."
    exit 0
}

foreach ($connection in $connections) {
    try {
        Stop-Process -Id $connection.OwningProcess -Force -ErrorAction Stop
        Write-Host "Stopped Clipper process $($connection.OwningProcess)."
    } catch {
        Write-Host "Could not stop process $($connection.OwningProcess): $($_.Exception.Message)"
    }
}
