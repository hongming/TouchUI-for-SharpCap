"""Unified product metadata for TouchUI for SharpCap.

One package, one codebase, one token/data directory.  The default entry is
always the Control-only Gateway; the Observing modules ship in the same
package as an experimental, disabled-by-default, manual-only advanced module.
"""
EDITION = 'control'
OBSERVING = False
GATEWAY_MODULE = 'bridge.gateway_control'
GATEWAY_SOURCE = 'bridge/gateway_control.py'
PRODUCT_NAME = 'TouchUI for SharpCap'
# Compatibility identifiers kept stable for existing installs, tokens and settings.
DATA_DIR_NAME = 'PocketHC'
TOKEN_ENV_VAR = 'POCKETHC_TOKEN'
SHORT_CODE_SALT = 'pockethc-pin:'

# Experimental Observing module metadata (never started by the default launcher).
OBSERVING_EXPERIMENTAL = True
OBSERVING_SUPPORTED = False
OBSERVING_GATEWAY_MODULE = 'bridge.gateway'
OBSERVING_GATEWAY_SOURCE = 'bridge/gateway.py'
OBSERVING_ADAPTER_SCRIPT = 'scripts/sharpcap_observing_start.py'
OBSERVING_GATEWAY_SCRIPT = 'scripts/start_observing_gateway.ps1'
OBSERVING_DEFAULT_PORT = 8081
