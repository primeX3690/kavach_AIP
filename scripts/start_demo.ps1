$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
if (-not (Test-Path (Join-Path $Root 'data\mbtiles\gshhg-global-demo.mbtiles'))) {
    throw 'Missing bundled offline basemap: data\mbtiles\gshhg-global-demo.mbtiles'
}

Write-Host 'Starting KAVACH AIP and its bundled offline basemap on http://127.0.0.1:8080 ...'
if (Get-Command python -ErrorAction SilentlyContinue) {
    & python run_demo.py --host 127.0.0.1 --port 8080
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 run_demo.py --host 127.0.0.1 --port 8080
} else {
    throw 'Python 3 was not found. Install Python 3 and ensure python.exe or the py launcher is on PATH.'
}
if ($LASTEXITCODE -ne 0) { throw "KAVACH demo exited with code $LASTEXITCODE." }
