param(
    [int]$Port = 8080,
    [string]$BindHost = '127.0.0.1',
    [switch]$AllowLan
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $root 'bridge'))) { throw "Project directory not found: $root" }
Set-Location $root
# Local loopback remains the default.  -AllowLan is an explicit, separate
# choice; it also requires a firewall decision by the operator.
$gatewayArgs = @('-u', '-m', 'bridge.gateway_control', '--host', $BindHost, '--port', "$Port")
if ($AllowLan) {
    if ($BindHost -eq '127.0.0.1') { $gatewayArgs[4] = '0.0.0.0' }
    $gatewayArgs += '--allow-lan'
}
# Prefer the per-user bundled runtime installed by TouchUI for SharpCap Setup, then fall
# back to a system Python on PATH for manually extracted packages.
$pythonExe = 'python'
$bundledPython = Join-Path $root 'runtime\python\python.exe'
if (Test-Path -LiteralPath $bundledPython) { $pythonExe = $bundledPython }
# Run this script in a retained terminal or SSH session. Do not use
# Start-Process for a durable service.
& $pythonExe @gatewayArgs
