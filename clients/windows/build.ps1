
$ErrorActionPreference = "Stop"

$Source = Join-Path $PSScriptRoot "LeovitResource.cs"
$Dist = Join-Path $PSScriptRoot "dist"
$Output = Join-Path $Dist "LeovitResource.exe"

$Compiler = Join-Path `
    $env:WINDIR `
    "Microsoft.NET\Framework\v4.0.30319\csc.exe"

if (-not (Test-Path $Compiler)) {
    throw ".NET Framework C# compiler not found."
}

if (-not (Test-Path $Source)) {
    throw "Source file not found: $Source"
}

New-Item `
    -ItemType Directory `
    -Path $Dist `
    -Force | Out-Null

& $Compiler `
    /nologo `
    /target:winexe `
    /platform:anycpu `
    /optimize+ `
    /codepage:65001 `
    /reference:System.dll `
    /reference:System.Windows.Forms.dll `
    "/out:$Output" `
    $Source

if ($LASTEXITCODE -ne 0) {
    throw "Compilation failed."
}

Write-Host ""
Write-Host "Build completed." -ForegroundColor Green

Get-Item $Output |
    Select-Object Name, Length, FullName
