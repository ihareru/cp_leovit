
$ErrorActionPreference = "Stop"

$Source = Join-Path `
    $PSScriptRoot `
    "dist\LeovitResource.exe"

$InstallDir = Join-Path `
    $env:LOCALAPPDATA `
    "Leovit\ResourceHandler"

$ExePath = Join-Path `
    $InstallDir `
    "LeovitResource.exe"

$RegistryPath = `
    "HKCU:\Software\Classes\leovit-resource"

if (-not (Test-Path $Source)) {
    throw "Build LeovitResource.exe first."
}

New-Item `
    -ItemType Directory `
    -Path $InstallDir `
    -Force | Out-Null

Copy-Item `
    -Path $Source `
    -Destination $ExePath `
    -Force

New-Item `
    -Path $RegistryPath `
    -Force | Out-Null

Set-Item `
    -Path $RegistryPath `
    -Value "URL:Leovit Resource Protocol"

New-ItemProperty `
    -Path $RegistryPath `
    -Name "URL Protocol" `
    -Value "" `
    -PropertyType String `
    -Force | Out-Null

$IconPath = "$RegistryPath\DefaultIcon"

New-Item `
    -Path $IconPath `
    -Force | Out-Null

Set-Item `
    -Path $IconPath `
    -Value ('"{0}",0' -f $ExePath)

$CommandPath = "$RegistryPath\shell\open\command"

New-Item `
    -Path $CommandPath `
    -Force | Out-Null

$Command = '"{0}" "%1"' -f $ExePath

Set-Item `
    -Path $CommandPath `
    -Value $Command

Write-Host ""
Write-Host "Leovit Resource Handler installed." `
    -ForegroundColor Green

Write-Host "Executable: $ExePath"
Write-Host "Protocol: leovit-resource://"
