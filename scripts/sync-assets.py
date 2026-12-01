"""Build packaged assets, without copying files into the source tree."""
import shutil
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / 'src/a4a'
ASSETS = PACKAGE / 'assets'

shutil.copy2(Path('container.def'), ASSETS / 'container.def')
shutil.copy2(Path('bootstrap.sh'), ASSETS / 'bootstrap.sh')
for name in ('guard.py', 'herdr_bridge.py', 'request.ts'):
    shutil.copy2(Path('pi-wrapper') / name, ASSETS / 'pi-wrapper' / name)
print('assets synced')
