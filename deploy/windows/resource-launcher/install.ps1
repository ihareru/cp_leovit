# Install for the current Windows user; works with Windows PowerShell 2+.
$ErrorActionPreference = 'Stop'
$sourceDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$source = Join-Path $sourceDir 'ResourceLauncher.cs'
$destination = Join-Path $env:LOCALAPPDATA 'Leovit\ResourceLauncher'
$exe = Join-Path $destination 'ResourceLauncher.exe'

$root = [Microsoft.Win32.Registry]::CurrentUser
$protocolPath = 'Software\Classes\leovit-resource'
$previous = $root.OpenSubKey("$protocolPath\shell\open\command")
if ($previous) {
    try {
        $currentCommand = $previous.GetValue('')
        if ($currentCommand -ne ('"{0}" "%1"' -f $exe)) {
            throw 'The protocol is registered to another handler. Nothing changed.'
        }
    }
    finally {
        $previous.Close()
    }
}

# .NET Framework 4.x is included with Windows 10.
# Windows 7 may have 4.x or the built-in .NET Framework 3.5.1.
$framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework'
$compilers = @(
    (Join-Path $framework 'v4.0.30319\csc.exe'),
    (Join-Path $framework 'v3.5\csc.exe')
)

$compiler = $compilers | Where-Object { Test-Path -LiteralPath $_ } |
    Select-Object -First 1

if (-not $compiler) {
    throw 'No .NET Framework 4.x or 3.5 C# compiler found.'
}

if (-not (Test-Path -LiteralPath $source)) {
    throw 'ResourceLauncher.cs is missing.'
}

New-Item -ItemType Directory -Path $destination -Force | Out-Null

& $compiler /nologo /target:winexe /platform:anycpu /codepage:65001 `
    /reference:System.Windows.Forms.dll "/out:$exe" $source

if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $exe)) {
    throw 'ResourceLauncher.exe compilation failed.'
}

$protocol = $root.CreateSubKey($protocolPath)
try {
    $protocol.SetValue('', 'URL:Leovit Resource Protocol',
        [Microsoft.Win32.RegistryValueKind]::String)
    $protocol.SetValue('URL Protocol', '',
        [Microsoft.Win32.RegistryValueKind]::String)

    $command = $protocol.CreateSubKey('shell\open\command')
    try {
        $command.SetValue('', ('"{0}" "%1"' -f $exe),
            [Microsoft.Win32.RegistryValueKind]::String)
    }
    finally {
        $command.Close()
    }
}
finally {
    $protocol.Close()
}

Write-Host "Installed: $exe"
Write-Host 'Registered: leovit-resource://'
