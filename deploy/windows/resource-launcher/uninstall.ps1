# Remove the demo handler for the current Windows user.
$ErrorActionPreference = 'Stop'
$root = [Microsoft.Win32.Registry]::CurrentUser
$protocolPath = 'Software\Classes\leovit-resource'
$destination = Join-Path $env:LOCALAPPDATA 'Leovit\ResourceLauncher'
$exe = Join-Path $destination 'ResourceLauncher.exe'

$command = $root.OpenSubKey("$protocolPath\shell\open\command")
if ($command) {
    try {
        $registered = $command.GetValue('')
        if ($registered -ne ('"{0}" "%1"' -f $exe)) {
            throw 'The protocol is registered to another handler. Nothing removed.'
        }
    }
    finally {
        $command.Close()
    }
    $root.DeleteSubKeyTree($protocolPath)
}

if (Test-Path -LiteralPath $exe) {
    Remove-Item -LiteralPath $exe -Force
}

Write-Host 'Leovit Resource Launcher removed.'
