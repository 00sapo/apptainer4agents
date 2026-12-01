#!/usr/bin/env python3
"""Build the distributable single-file a4a (shell header + ZIP payload)."""
from pathlib import Path
import hashlib
import io
import zipfile

root = Path(__file__).resolve().parents[1]
payload = io.BytesIO()
with zipfile.ZipFile(payload, 'w', zipfile.ZIP_DEFLATED) as archive:
    for name in ['config.sh', 'bootstrap.sh', 'container.def', 'scripts/launcher.sh',
                 'pi-wrapper/guard.py', 'pi-wrapper/request.ts', 'pi-wrapper/herdr_bridge.py']:
        archive.write(root / name, name)
data = payload.getvalue()
version = hashlib.sha256(data).hexdigest()[:16]
header = r'''#!/usr/bin/env bash
set -euo pipefail
command -v python3 >/dev/null || { echo 'a4a requires Python 3 to extract its ZIP payload' >&2; exit 1; }
CONFIG=${XDG_CONFIG_HOME:-$HOME/.config}/apptainer4agents
ASSETS=$CONFIG/bundles/@VERSION@
# ZIP offsets are relative to the payload, so strip the shell header first.
python3 - "$0" "$CONFIG" "$ASSETS" <<'PY'
import io, os, pathlib, sys, zipfile
source, config, assets = sys.argv[1:]
config, assets = pathlib.Path(config), pathlib.Path(assets)
config.mkdir(parents=True, exist_ok=True)
os.chmod(config, 0o700)
blob = pathlib.Path(source).read_bytes().split(b'\n__A4A_ZIP__\n', 1)[1]
with zipfile.ZipFile(io.BytesIO(blob)) as archive:
    for name in archive.namelist():
        target = assets / name
        target.parent.mkdir(parents=True, exist_ok=True)
        content = archive.read(name)
        if not target.exists():
            with target.open('xb') as f:
                f.write(content)
    settings = config / 'config.sh'
    if not settings.exists():
        with settings.open('xb') as f:
            f.write(archive.read('config.sh'))
        settings.chmod(0o600)
PY
export A4A_ASSETS="$ASSETS" A4A_CONFIG="$CONFIG"
exec bash "$ASSETS/scripts/launcher.sh" "$@"
exit 1
__A4A_ZIP__
'''.replace('@VERSION@', version)
(root / 'a4a').write_bytes(header.encode() + data)
(root / 'a4a').chmod(0o755)
print('Built a4a: self-extracting ZIP')
