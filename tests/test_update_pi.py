"""Run update-pi.sh against a temporary root and a stub npm: no downloads."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'src/a4a/assets/update-pi.sh'
PACKAGE = '@earendil-works/pi-coding-agent'
OLD = '0.0.1'
NEW = '9.0.0'

WORKING_BIN = '''printf '{"bin":{"pi":"dist/index.js"}}' > "$package/package.json"
printf '#!/bin/sh\\necho 9.0.0\\n' > "$package/dist/index.js"
chmod +x "$package/dist/index.js"
'''


class UpdatePi(unittest.TestCase):
    """The npm stub only writes files; the real pi package is never fetched."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / 'root'
        for path in ('opt/a4a/pi', 'usr/local/bin'):
            (self.root / path).mkdir(parents=True)
        (self.base / 'bin').mkdir()
        self.guard = self.root / 'opt/a4a/pi-wrapper/guard.py'
        self.guard.parent.mkdir(parents=True)
        self.guard.write_text('')
        self.guard_link = self.root / 'usr/local/bin/pi'
        self.guard_link.symlink_to(self.guard)
        self.old_bin = self.install(self.root / 'opt/a4a/pi' / OLD, OLD)
        self.pi_real = self.root / 'usr/local/bin/pi-real'
        self.pi_real.symlink_to(self.old_bin)
        self.log = self.base / 'npm.log'

    def install(self, version_root, version):
        """A package tree shaped like an npm-installed pi."""
        package = version_root / 'node_modules' / PACKAGE
        (package / 'dist').mkdir(parents=True)
        (package / 'package.json').write_text(json.dumps({'bin': {'pi': 'dist/index.js'}}))
        entry = package / 'dist/index.js'
        entry.write_text(f'#!/bin/sh\necho {version}\n')
        entry.chmod(0o755)
        return entry

    def write_npm(self, body='', view=NEW):
        """A stub npm: answers `view` metadata and fakes an install into --prefix."""
        stub = self.base / 'bin/npm'
        if view is None:
            answer = 'printf "npm error code E404\\n" >&2\nexit 1\n'
        else:
            answer = f'printf "%s\\n" "{view}"\nexit 0\n'
        stub.write_text(
            '#!/usr/bin/env bash\n'
            'set -euo pipefail\n'
            f'printf "%s\\n" "$*" >> "{self.log}"\n'
            'if [[ ${1:-} == view ]]; then\n'
            + answer +
            'fi\n'
            'prefix=\n'
            'while (($#)); do\n'
            '    case $1 in\n'
            '        --prefix) prefix=$2; shift 2;;\n'
            '        *) shift;;\n'
            '    esac\n'
            'done\n'
            f'package=$prefix/node_modules/{PACKAGE}\n'
            'mkdir -p -- "$package/dist"\n'
            + body)
        stub.chmod(0o755)

    def run_update(self, *args):
        env = dict(os.environ, A4A_UPDATE_ROOT=str(self.root),
                   PATH=os.pathsep.join([str(self.base / 'bin'), os.environ['PATH']]))
        return subprocess.run(['bash', str(SCRIPT), *args],
                              capture_output=True, text=True, env=env)

    def assert_old_pi_intact(self):
        self.assertEqual(os.readlink(self.pi_real), str(self.old_bin))
        self.assertTrue(self.old_bin.exists())
        self.assertFalse((self.root / 'opt/a4a/pi' / NEW).exists())
        self.assertEqual([p.name for p in (self.root / 'opt/a4a/pi').iterdir()
                          if p.name.startswith('.staging-')], [])
        self.assertEqual(os.readlink(self.guard_link), str(self.guard))
        # Installed container software outside /opt/a4a/pi is never touched.
        self.assertFalse((self.root / 'usr/local/lib').exists())
        self.assertEqual(sorted(p.name for p in (self.root / 'usr/local/bin').iterdir()),
                         ['pi', 'pi-real'])

    def test_success_swaps_only_pi_real(self):
        self.write_npm(WORKING_BIN)
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = (self.root / 'opt/a4a/pi' / NEW / 'node_modules' / PACKAGE / 'dist/index.js')
        self.assertEqual(os.readlink(self.pi_real), str(expected))
        self.assertTrue(expected.exists())
        self.assertTrue(self.old_bin.exists())
        self.assertEqual(sorted(p.name for p in (self.root / 'opt/a4a/pi').iterdir()), [OLD, NEW])
        self.assertEqual(sorted(p.name for p in (self.root / 'usr/local/bin').iterdir()),
                         ['pi', 'pi-real'])
        self.assertEqual(os.readlink(self.guard_link), str(self.guard))
        self.assertFalse((self.root / 'usr/local/lib').exists())
        arguments = self.log.read_text()
        self.assertTrue(arguments.startswith(f'view {PACKAGE} version'), arguments)
        for expected_argument in ('--prefix', '--no-bin-links', '--ignore-scripts',
                                  f'{PACKAGE}@{NEW}'):
            self.assertIn(expected_argument, arguments)
        self.assertIn(f'{self.pi_real} -> {expected}', result.stdout)

    def test_same_version_twice_is_safe(self):
        self.write_npm(WORKING_BIN)
        self.assertEqual(self.run_update().returncode, 0)
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.readlink(self.pi_real),
                         str(self.root / 'opt/a4a/pi' / NEW / 'node_modules' / PACKAGE / 'dist/index.js'))

    def test_npm_failure_keeps_installed_pi(self):
        self.write_npm('exit 9\n')
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('a4a update: npm install failed', result.stderr)
        self.assert_old_pi_intact()

    def test_missing_package_metadata_keeps_installed_pi(self):
        self.write_npm('')
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing package metadata', result.stderr)
        self.assertIn('staged pi failed verification', result.stderr)
        self.assert_old_pi_intact()

    def test_bad_entry_point_keeps_installed_pi(self):
        self.write_npm('''printf '{"bin":{"pi":"dist/missing.js"}}' > "$package/package.json"\n''')
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pi entry point missing', result.stderr)
        self.assert_old_pi_intact()

    def test_entry_point_that_does_not_start_keeps_installed_pi(self):
        self.write_npm('''printf '{"bin":{"pi":"dist/index.js"}}' > "$package/package.json"
printf '#!/bin/sh\\nexit 4\\n' > "$package/dist/index.js"
chmod +x "$package/dist/index.js"
''')
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('pi does not start', result.stderr)
        self.assert_old_pi_intact()

    def test_damaged_existing_version_is_not_activated(self):
        # A previous run left /opt/a4a/pi/NEW behind without its package tree.
        damaged = self.root / 'opt/a4a/pi' / NEW
        damaged.mkdir()
        self.write_npm(WORKING_BIN)
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f'existing {damaged} failed verification', result.stderr)
        self.assertIn('missing package metadata', result.stderr)
        self.assertTrue(damaged.is_dir())
        self.assertEqual(os.readlink(self.pi_real), str(self.old_bin))
        self.assertEqual([p.name for p in (self.root / 'opt/a4a/pi').iterdir()
                          if p.name.startswith('.staging-')], [])
        self.assertEqual(sorted(p.name for p in (self.root / 'usr/local/bin').iterdir()),
                         ['pi', 'pi-real'])

    def test_rerun_after_losing_package_tree_fails_loudly(self):
        # Reviewer reproduction: successful install, package tree deleted, rerun.
        self.write_npm(WORKING_BIN)
        self.assertEqual(self.run_update().returncode, 0)
        active = os.readlink(self.pi_real)
        shutil.rmtree(self.root / 'opt/a4a/pi' / NEW / 'node_modules')
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('failed verification; remove it with no session running', result.stderr)
        self.assertEqual(os.readlink(self.pi_real), active)
        self.assertTrue(self.old_bin.exists())

    def test_working_existing_version_is_reused(self):
        # The already installed tree is what gets activated, not the fresh copy.
        installed = self.install(self.root / 'opt/a4a/pi' / NEW, NEW)
        installed.write_text('#!/bin/sh\necho existing\n')
        self.write_npm(WORKING_BIN)
        result = self.run_update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.readlink(self.pi_real), str(installed))
        self.assertIn('existing', installed.read_text())
        self.assertEqual(sorted(p.name for p in (self.root / 'opt/a4a/pi').iterdir()), [OLD, NEW])

    def test_reports_missing_npm(self):
        tools = self.base / 'no-npm'
        tools.mkdir()
        (tools / 'python3').symlink_to(shutil.which('python3'))
        env = dict(os.environ, A4A_UPDATE_ROOT=str(self.root), PATH=str(tools))
        result = subprocess.run([shutil.which("bash"), str(SCRIPT)],
                               capture_output=True, text=True, env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('npm is missing from the container', result.stderr)
        self.assertEqual(os.readlink(self.pi_real), str(self.old_bin))

    def test_rejects_an_invalid_latest_version(self):
        for version in ('latest', '1.8', '^1.8.0', '1.8.0; touch /tmp/x', '', '1.8.0 1.9.0'):
            self.write_npm(WORKING_BIN, view=version)
            result = self.run_update()
            self.assertNotEqual(result.returncode, 0, version)
            self.assertIn('invalid pi version', result.stderr)
            self.assert_old_pi_intact()
        self.assertNotIn('--prefix', self.log.read_text())

    def test_latest_lookup_failure_keeps_installed_pi(self):
        self.write_npm(WORKING_BIN, view=None)
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot read the latest pi version from npm', result.stderr)
        self.assertEqual(self.log.read_text().strip(), f'view {PACKAGE} version')
        self.assert_old_pi_intact()

    def test_rejects_extra_arguments(self):
        self.write_npm(WORKING_BIN)
        for argument in ('1.8.0', '--force', 'latest'):
            result = self.run_update(argument)
            self.assertNotEqual(result.returncode, 0, argument)
            self.assertIn('takes no arguments', result.stderr)
        self.assertFalse(self.log.exists())
        self.assert_old_pi_intact()

    def test_refuses_container_without_guard_entrypoint(self):
        self.guard_link.unlink()
        self.write_npm(WORKING_BIN)
        result = self.run_update()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not an a4a image', result.stderr)
        self.assertEqual(os.readlink(self.pi_real), str(self.old_bin))
        self.assertFalse(self.log.exists())


if __name__ == '__main__':
    unittest.main()
