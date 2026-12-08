param(
    [int]$Port = 8080,
    [string]$BindHost = '127.0.0.1',
    [double]$PreviewFps = 12.0,
    [switch]$AllowLan
)
$ErrorActionPreference = 'Stop'
$root = 'C:\SharpCap-Bridge'
if (-not (Test-Path $root)) { throw "Project directory not found: $root" }
Set-Location $root
# Local loopback remains the default.  -AllowLan is an explicit, separate
# choice for a field LAN trial; it also requires a firewall decision by the
# operator.  Do not enable it silently.
$gatewayArgs = @('-u', '-m', 'bridge.gateway', '--host', $BindHost, '--port', "$Port")
if ($AllowLan) {
    if ($BindHost -eq '127.0.0.1') { $gatewayArgs[4] = '0.0.0.0' }
    $gatewayArgs += '--allow-lan'
}
$gatewayArgs += '--preview-fps'
$gatewayArgs += "$PreviewFps"
# Run this script in a retained terminal or SSH session. Windows detaches
# child processes poorly here; do not use Start-Process for a durable service.
python @gatewayArgs
