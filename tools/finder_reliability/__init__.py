"""V0.4 Phase 13 simulated reliability and soak-testing toolkit.

Development/test-only package.  It is intentionally not listed in
``packaging/package-files.txt`` and must never be shipped in the Windows
installer.  Default mode is ``simulated``: no real Gateway, SharpCap, USB
serial port, camera, mount or real credential file is touched.
"""

__all__ = ['assertions', 'metrics', 'report', 'run', 'scenarios', 'sim']
