"""Create a per-user token without printing it. Run using Windows CPython 3."""
import csv
import os
import secrets
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge.config import token_path

if os.name != 'nt':
    raise SystemExit('This setup script is for Windows')

path = Path(token_path())
path.parent.mkdir(parents=True, exist_ok=True)
if not path.exists():
    with path.open('x', encoding='ascii') as stream:
        stream.write(secrets.token_urlsafe(32) + '\n')

identity = subprocess.check_output(['whoami', '/user', '/fo', 'csv', '/nh'], text=True)
sid = next(csv.reader([identity.strip()]))[1]
subprocess.run(['icacls', str(path), '/inheritance:r', '/grant:r',
                '*%s:F' % sid, '*S-1-5-18:F'], check=True, capture_output=True)
print('Per-user authentication file ready: %s (token not displayed)' % path)
