"""EXPERIMENTAL Observing SharpCap adapter entry: Control core + Observing extension.

Included in the unified package for manual exploration only and never loaded
by the default Control sharpcap_start.py script.  Nothing here is activated by
file presence or environment variables; scripts/sharpcap_observing_start.py
imports this module manually.  Experimental, unsupported, no stability guarantee.
"""
from bridge.observing import (ObservingExtension, ADAPTER_BUILD,
                              PREVIEW_TRIAL_BUDGET, PREVIEW_TRIAL_CAMERA,
                              STILL_MAX_BYTES, check_drawing, load_drawing,
                              load_jpeg_encoder, interpolation_mode, save_jpeg)
from bridge.sharpcap_control import SharpCapControlAdapter, describe_type


class SharpCapAdapter(ObservingExtension, SharpCapControlAdapter):
    ADAPTER_BUILD = ADAPTER_BUILD


__all__ = ['SharpCapAdapter', 'SharpCapControlAdapter', 'ADAPTER_BUILD',
           'PREVIEW_TRIAL_BUDGET', 'PREVIEW_TRIAL_CAMERA', 'STILL_MAX_BYTES',
           'check_drawing', 'load_drawing', 'load_jpeg_encoder',
           'interpolation_mode', 'save_jpeg', 'describe_type']
