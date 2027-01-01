# Per-user Windows Startup shortcut helper for TouchUI for SharpCap.
# Called only by scripts/windows_launcher.py with paths in environment
# variables (Unicode safe for spaces and non-ASCII user directories).
# It never elevates, never writes outside the given .lnk path and never
# changes system policy. -ExecutionPolicy Bypass applies to this process only.
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('inspect', 'create', 'remove')]
    [string]$Action
)
$ErrorActionPreference = 'Stop'
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch {
}
$path = $env:TUI_STARTUP_SHORTCUT_PATH
if ([string]::IsNullOrWhiteSpace($path)) {
    Write-Output '{"error":"missing_path"}'
    exit 1
}
$shell = New-Object -ComObject WScript.Shell
if ($Action -eq 'remove') {
    if (Test-Path -LiteralPath $path) {
        Remove-Item -LiteralPath $path -Force
    }
    Write-Output '{"removed":true}'
    exit 0
}
if ($Action -eq 'create') {
    $target = $env:TUI_STARTUP_SHORTCUT_TARGET
    if ([string]::IsNullOrWhiteSpace($target)) {
        Write-Output '{"saved":false,"error":"missing_target"}'
        exit 1
    }
    $directory = Split-Path -Parent $path
    if (-not [string]::IsNullOrWhiteSpace($directory) -and -not (Test-Path -LiteralPath $directory)) {
        New-Item -ItemType Directory -Path $directory -Force | Out-Null
    }
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = $target
    $shortcut.Arguments = [string]$env:TUI_STARTUP_SHORTCUT_ARGUMENTS
    $shortcut.WorkingDirectory = [string]$env:TUI_STARTUP_SHORTCUT_WORKDIR
    $shortcut.Description = [string]$env:TUI_STARTUP_SHORTCUT_DESCRIPTION
    $icon = [string]$env:TUI_STARTUP_SHORTCUT_ICON
    if (-not [string]::IsNullOrWhiteSpace($icon)) {
        $shortcut.IconLocation = $icon
    }
    $shortcut.Save()
    Write-Output '{"saved":true}'
    exit 0
}
if (Test-Path -LiteralPath $path) {
    $shortcut = $shell.CreateShortcut($path)
    $result = @{
        exists = $true
        target = [string]$shortcut.TargetPath
        arguments = [string]$shortcut.Arguments
        working_dir = [string]$shortcut.WorkingDirectory
        description = [string]$shortcut.Description
    }
} else {
    $result = @{ exists = $false }
}
$result | ConvertTo-Json -Compress
exit 0
