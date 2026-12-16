param(
    [int]$Port = 8081,
    [string]$BindHost = '127.0.0.1',
    [int]$BridgePort = 8765,
    [double]$PreviewFps = 12.0,
    [switch]$AllowLan
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $root 'bridge'))) { throw "Project directory not found: $root" }
Set-Location $root
Write-Host 'WARNING: TouchUI for SharpCap Observing is EXPERIMENTAL, UNFINISHED, UNSUPPORTED and provided WITHOUT ANY STABILITY GUARANTEE.' -ForegroundColor Yellow
Write-Host 'Manual entry only. The default launcher and Gateway remain Control-only.' -ForegroundColor Yellow
# Local loopback remains the default. -AllowLan is an explicit, separate
# choice; it also requires a firewall decision by the operator.
$gatewayArgs = @('-u', '-m', 'bridge.gateway', '--host', $BindHost, '--port', "$Port",
                 '--bridge-port', "$BridgePort", '--preview-fps', "$PreviewFps")
if ($AllowLan) {
    if ($BindHost -eq '127.0.0.1') { $gatewayArgs[4] = '0.0.0.0' }
    $gatewayArgs += '--allow-lan'
}
# Prefer the per-user bundled runtime installed by the package, then fall
# back to a system Python on PATH for manually extracted packages.
$pythonExe = 'python'
$bundledPython = Join-Path $root 'runtime\python\python.exe'
if (Test-Path -LiteralPath $bundledPython) { $pythonExe = $bundledPython }
# Run this script in a retained terminal or SSH session. Do not use
# Start-Process for a durable service.
& $pythonExe @gatewayArgs
