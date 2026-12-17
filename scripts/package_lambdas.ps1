# Packages lambda_fetcher and lambda_planner together with shared/ into deployable .zip files
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
$Dist = Join-Path $Root "dist"

if (Test-Path $Dist) { Remove-Item $Dist -Recurse -Force }
New-Item -ItemType Directory -Path $Dist | Out-Null

foreach ($fn in @("lambda_fetcher", "lambda_planner")) {
    $Stage = Join-Path $Dist "${fn}_stage"
    New-Item -ItemType Directory -Path $Stage | Out-Null

    Copy-Item (Join-Path $Root "$fn\*") -Destination $Stage -Recurse -Exclude "README.md", "requirements.txt"
    Copy-Item (Join-Path $Root "shared") -Destination (Join-Path $Stage "shared") -Recurse

    $ZipPath = Join-Path $Dist "$fn.zip"
    Compress-Archive -Path (Join-Path $Stage "*") -DestinationPath $ZipPath -Force
    Remove-Item $Stage -Recurse -Force
    Write-Host "Built $ZipPath"
}
