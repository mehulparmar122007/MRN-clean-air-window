# Packages lambda_fetcher and lambda_planner together with shared/ into deployable .zip files
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Dist = Join-Path $Root "dist"

if (Test-Path $Dist) { Remove-Item $Dist -Recurse -Force }
New-Item -ItemType Directory -Path $Dist | Out-Null

foreach ($fn in @("lambda_fetcher", "lambda_planner")) {
    $Stage = Join-Path $Dist "${fn}_stage"
    New-Item -ItemType Directory -Path $Stage | Out-Null

    Copy-Item (Join-Path $Root "$fn\*") -Destination $Stage -Recurse -Exclude "README.md", "requirements.txt", "__pycache__"
    if ($fn -eq "lambda_planner") {
        Copy-Item (Join-Path $Root "lambda_fetcher\clients.py") -Destination (Join-Path $Stage "clients.py")
    }
    Copy-Item (Join-Path $Root "shared") -Destination (Join-Path $Stage "shared") -Recurse

    Get-ChildItem $Stage -Directory -Filter "__pycache__" -Recurse | Remove-Item -Recurse -Force

    $ZipPath = Join-Path $Dist "$fn.zip"
    python -c "import os, zipfile; stage=r'$Stage'; out=r'$ZipPath'; z=zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED); [z.write(os.path.join(r,f), os.path.relpath(os.path.join(r,f), stage).replace(os.sep,'/')) for r,_,fs in os.walk(stage) for f in fs]; z.close()"
    Remove-Item $Stage -Recurse -Force
    Write-Host "Built $ZipPath"
}
