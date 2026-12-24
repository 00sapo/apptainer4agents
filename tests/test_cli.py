"""Check argv with a fake runtime: no downloads or host changes."""
import json
import os
import re
from unittest.mock import patch
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'src/a4a/assets'
CONSOLE = 'import sys; from a4a.cli import main; sys.exit(main())'


class CLIArgs(unittest.TestCase):
    """Run the real CLI so config.toml parsing and the launcher are both covered."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.config_home = self.base / 'config'
        self.state = self.base / 'state con spazi'
        self.project = self.base / 'project con spazi'
        self.project.mkdir()
        self.make_state(self.state)
        self.fake_pi = self.base / 'fake-pi'
        (self.fake_pi / 'dist').mkdir(parents=True)
        (self.fake_pi / 'package.json').write_text('{}')
        self.pi_entry = self.fake_pi / 'dist/cli.js'
        self.pi_entry.write_text('#!/bin/sh\n')
        self.pi_entry.chmod(0o755)
        self.pi_bin = self.base / 'bin'
        self.pi_bin.mkdir()
        (self.pi_bin / 'pi').symlink_to(self.pi_entry)

    def make_state(self, state):
        """Fake runtime plus sandbox, so no download or build happens."""
        (state / 'rootfs').mkdir(parents=True, exist_ok=True)
        bin_dir = state / 'runtime/bin'
        bin_dir.mkdir(parents=True, exist_ok=True)
        stub = bin_dir / 'apptainer'
        stub.write_text('#!/usr/bin/env python3\nimport sys,json\nprint(json.dumps(sys.argv[1:]))\n')
        stub.chmod(0o755)

    def run_cli(self, *args, env=None, settings=None, state=True):
        self.write_settings(settings)
        overrides = dict(os.environ)
        # Keep any inherited PYTHONPATH, so release tests can add built metadata.
        overrides.update({'XDG_CONFIG_HOME': str(self.config_home),
                          'PYTHONPATH': os.pathsep.join(
                              filter(None, [str(ROOT / 'src'), os.environ.get('PYTHONPATH')]))})
        for name, value in (env or {}).items():
            if value is None:
                overrides.pop(name, None)
            else:
                overrides[name] = value
        lead = ['--state', str(self.state)] if state else []
        overrides['PATH'] = os.pathsep.join([str(self.pi_bin), overrides.get('PATH', '')])
        return subprocess.run([sys.executable, '-c', CONSOLE, *lead, '--project',
                               str(self.project), '--gui', 'none', *args],
                              capture_output=True, text=True, env=overrides)

    def write_settings(self, settings):
        """Write config.toml; None means no file, so defaults apply."""
        if settings is None:
            return
        target = self.config_home / 'apptainer4agents'
        target.mkdir(parents=True, exist_ok=True)
        (target / 'config.toml').write_text(settings)

    def argv(self, *args, **kwargs):
        result = self.run_cli(*args, **kwargs)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_recipe_uses_bubblewrap_not_deltabox(self):
        recipe = (ASSETS / 'container.def').read_text()
        self.assertIn('From: node:24-trixie', recipe)
        self.assertIn(' bubblewrap ', recipe)
        self.assertNotIn('deltabox', recipe)
        self.assertNotIn('fuse3', recipe)

    def test_mounted_pi_wrapper_uses_python(self):
        # Package data may not retain executable permissions.
        self.assertEqual(self.argv('run')[-2:],
                         ['/usr/bin/python3', '/opt/a4a/pi-wrapper/guard.py'])

    def test_fish_preinstalled(self):
        recipe = (ASSETS / 'container.def').read_text()
        install = next(line for line in recipe.splitlines()
                       if 'apt-get install ' in line)
        self.assertIn(' fish ', install)
        self.assertLess(recipe.index(install),
                        recipe.index('rm -rf /var/lib/apt/lists/*'))
        self.assertNotIn('apt install -y fish', recipe)

    def test_fd_preinstalled(self):
        recipe = (ASSETS / 'container.def').read_text()
        self.assertIn(' fd-find ', recipe)
        self.assertIn('ln -s /usr/bin/fdfind /usr/local/bin/fd', recipe)
        self.assertIn('    fd --version', recipe)

    def test_agent_forwarding_removed(self):
        for option in ('--ssh-agent', '--gpg-agent'):
            result = self.run_cli(option, 'run')
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('unknown option', result.stderr)

    def test_privacy_config_is_forwarded(self):
        args = self.argv('run', settings='denied_home_paths = ["private", ".config/secrets"]\nsecret_scan = false\n')
        self.assertIn('A4A_SECRET_SCAN=no', args)
        self.assertIn('A4A_SECRET_SCAN_DEPTH=12', args)
        self.assertIn('A4A_DENIED_HOME_PATHS=["private", ".config/secrets"]', args)
        args = self.argv('run', settings='secret_scan_depth = 3\n')
        self.assertIn('A4A_SECRET_SCAN_DEPTH=3', args)

    def test_billion_context_config_is_forwarded(self):
        args = self.argv('run')
        self.assertIn('A4A_BILLION_CONTEXT=no', args)
        args = self.argv('run', settings='billion_context = true\n')
        self.assertIn('A4A_BILLION_CONTEXT=yes', args)

    def test_editor_and_visual_forwarded(self):
        args = self.argv('run', env={'EDITOR': '/usr/bin/nvim', 'VISUAL': 'nvim'})
        self.assertIn('VISUAL=/usr/bin/python3 /opt/a4a/pi-wrapper/host_editor.py', args)
        # A host value with spaces is still one argv element on the shell path.
        args = self.argv('shell', env={'EDITOR': '/opt/my editor/vi'})
        self.assertIn('EDITOR=/opt/my editor/vi', args)

    def test_editor_and_visual_unset_not_forwarded(self):
        args = self.argv('run', env={'EDITOR': None, 'VISUAL': None})
        self.assertFalse([arg for arg in args
                          if arg.startswith(('EDITOR=', 'VISUAL='))])

    def test_run_points_pi_at_the_host_editor_bridge(self):
        args = self.argv('run', env={'EDITOR': '/usr/bin/nvim', 'VISUAL': 'nvim'})
        bridge = 'EDITOR=/usr/bin/python3 /opt/a4a/pi-wrapper/host_editor.py'
        self.assertIn(bridge, args)
        self.assertIn(bridge.replace('EDITOR=', 'VISUAL='), args)
        # The sandbox never receives a host binary it could run by itself.
        self.assertNotIn('EDITOR=/usr/bin/nvim', args)
        self.assertNotIn('VISUAL=nvim', args)

    def test_shell_keeps_the_host_editor_choice(self):
        # a4a shell has no host broker, so it keeps the user's own value.
        args = self.argv('shell', env={'EDITOR': '/opt/my editor/vi', 'VISUAL': None})
        self.assertIn('EDITOR=/opt/my editor/vi', args)
        self.assertFalse([arg for arg in args if 'host_editor.py' in arg])

    def test_run_reuses_host_pi(self):
        args = self.argv('run')
        self.assertIn(f'A4A_PI_REAL={self.pi_entry}', args)
        self.assertIn(f'{self.fake_pi}:{self.fake_pi}:ro', args)
        self.assertTrue((self.state / 'rootfs' / str(self.fake_pi).lstrip('/')).is_dir())

    def test_no_scan_overrides_config_for_one_launch(self):
        settings = 'secret_scan = true\ndenied_home_paths = ["private"]\n'
        args = self.argv('--no-scan', settings=settings)
        self.assertIn('A4A_SECRET_SCAN=no', args)
        self.assertIn('A4A_DENIED_HOME_PATHS=["private"]', args)
        self.assertIn('A4A_SECRET_SCAN=yes', self.argv('run', settings=settings))

    def test_run_default(self):
        args = self.argv('run', '--', '--help')
        self.assertIn('--writable', args)
        self.assertIn('--fakeroot', args)
        self.assertEqual(args[-3:], ['/usr/bin/python3',
                                     '/opt/a4a/pi-wrapper/guard.py', '--help'])
        self.assertFalse((self.state / 'home/.pi/agent/deltabox.json').exists())

    def test_saved_gpu(self):
        for saved in ('nvidia\n', 'pi\nnvidia\n', 'pi\nnvidia', 'nvidia\n\n\n'):
            with self.subTest(saved=saved):
                (self.state / 'build-defaults').write_text(saved)
                args = self.argv('run')
                self.assertEqual(args[-2:], ['/usr/bin/python3', '/opt/a4a/pi-wrapper/guard.py'])
                self.assertIn('--nv', args)
                self.assertNotIn('--nv', self.argv('--gpu', 'none', 'run'))

    def test_saved_gpu_rejects_unknown_value(self):
        (self.state / 'build-defaults').write_text('pi\nbogus\n')
        result = self.run_cli('run')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('invalid saved GPU choice', result.stderr)

    def test_build_saves_choices(self):
        (self.state / 'rootfs').rmdir()
        args = self.argv('--gpu', 'amd', 'build')
        self.assertNotIn('--build-arg', args)
        self.assertEqual((self.state / 'build-defaults').read_text(), 'amd\n')

    def test_no_root(self):
        args = self.argv('--no-root', 'shell', '--', '-c', 'pi --version')
        self.assertNotIn('--fakeroot', args)
        self.assertEqual(args[-3:], ['bash', '-c', 'pi --version'])

    def test_readonly_gpu(self):
        args = self.argv('--read-only', '--gpu', 'amd', 'run')
        self.assertNotIn('--writable', args)
        self.assertIn('--rocm', args)
        self.assertEqual(args[-2:], ['/usr/bin/python3', '/opt/a4a/pi-wrapper/guard.py'])

    def test_removed_interfaces(self):
        for args in [('--agent', 'pi'), ('root',)]:
            self.assertNotEqual(self.run_cli(*args).returncode, 0)

    def test_shell(self):
        self.assertEqual(self.argv('shell')[-1], 'bash')

    def test_no_overwrite(self):
        self.assertNotEqual(self.run_cli('build').returncode, 0)

    def test_bad_options(self):
        for args in [('--agent', 'claude'), ('--gpu', 'bad'), ('--state',), ('unknown',)]:
            self.assertNotEqual(self.run_cli(*args).returncode, 0)

    def test_no_host_root_project(self):
        self.assertNotEqual(self.run_cli('--project', '/', 'run').returncode, 0)

    def test_mount_targets(self):
        self.argv('run')
        self.assertTrue((self.state / 'tmp/a4a-xauthority').is_file())
        self.assertTrue((self.state / 'tmp/a4a-wayland').is_file())
        self.assertTrue((self.state / 'tmp/.X11-unix').is_dir())

    def test_home_mount(self):
        args = self.argv('shell')
        home = os.path.realpath(os.environ['HOME'])
        self.assertIn(home + ':/home/agent', args)
        self.assertIn(home + ':' + home, args)
        self.assertTrue((self.state / 'rootfs' / home.lstrip('/')).is_dir())
        self.assertFalse((self.state / 'home').exists())
        self.assertNotIn('HOME=/home/agent', args)
        disabled = args[args.index('--no-mount') + 1].split(',')
        self.assertNotIn('home', disabled)

    def test_host_home_without_fakeroot(self):
        home = self.base / 'host home'
        home.mkdir()
        (home / '.pi').mkdir()
        args = self.argv('--no-root', 'run', env={'HOME': str(home)})
        self.assertIn(str(home) + ':/home/agent', args)
        self.assertNotIn('--fakeroot', args)
        self.assertTrue((home / '.pi').is_dir())

    def test_bubblewrap_device_available(self):
        self.assertIn('/dev/full:/dev/full', self.argv('shell'))

    def test_no_fuse_device_binding(self):
        self.assertNotIn('/dev/fuse:/dev/fuse', self.argv('shell'))

    def test_xauthority(self):
        auth = self.base / 'xauth'
        auth.write_text('cookie')
        args = self.argv('--gui', 'x11', 'shell',
                         env={'DISPLAY': ':1', 'XAUTHORITY': str(auth)})
        self.assertIn(str(auth) + ':/tmp/a4a-xauthority:ro', args)
        self.assertIn('XAUTHORITY=/tmp/a4a-xauthority', args)
        self.assertTrue((self.state / 'tmp/a4a-xauthority').is_file())

    def test_state_inside_home_project(self):
        args = self.argv('--project', str(self.base), 'run',
                         env={'HOME': str(self.base)})
        self.assertIn(f'{self.base}:/workspace', args)
        self.assertIn(f'A4A_STATE={self.state}', args)

    def test_version_comes_from_package_metadata(self):
        overrides = dict(os.environ, XDG_CONFIG_HOME=str(self.config_home),
                         PYTHONPATH=os.pathsep.join(
                             filter(None, [str(ROOT / 'src'), os.environ.get('PYTHONPATH')])))
        result = subprocess.run([sys.executable, '-c', CONSOLE, '--version'],
                                capture_output=True, text=True, env=overrides)
        self.assertEqual(result.returncode, 0, result.stderr)
        # pyproject.toml is the only place a release bumps the number.
        declared = re.search(r'^version = "([^"]+)"', (ROOT / 'pyproject.toml').read_text(), re.M)[1]
        self.assertEqual(result.stdout.strip(), f'a4a {declared}')

    def test_shipped_config_uses_auto(self):
        shipped = (ASSETS / 'config.toml').read_text()
        self.assertIn('\ngui = "auto"', shipped)
        self.assertNotIn('gui = "both"', shipped)

    def test_toml_settings_reach_launcher(self):
        args = self.argv('run', settings='gpu = "amd"\nwritable = false\n')
        self.assertIn('--rocm', args)
        self.assertNotIn('--writable', args)

    def test_toml_state_is_used(self):
        other = self.base / 'other state'
        self.make_state(other)
        args = self.argv('run', settings=f'state = {json.dumps(str(other))}\n', state=False)
        self.assertIn(str(other / 'rootfs'), args)
        self.assertIn(str(other / 'pi'), ' '.join(args))

    def test_toml_extra_arguments(self):
        args = self.argv('run', settings='extra = ["--bind", "/data:/data"]\n')
        index = args.index('--bind')
        self.assertIn('/data:/data', args)
        self.assertEqual(args[-2:], ['/usr/bin/python3', '/opt/a4a/pi-wrapper/guard.py'])
        self.assertLess(index, args.index(str(self.state / 'rootfs')))

    def test_toml_rejects_bad_values(self):
        for text in ('gpu = "bad"\n', 'gui = 1\n', 'root = "yes"\n',
                     'extra = "--bind"\n', 'nonsense = true\n', 'gpu = \n'):
            result = self.run_cli('run', settings=text)
            self.assertNotEqual(result.returncode, 0, text)
            self.assertIn('a4a:', result.stderr, text)

    def test_config_installed_once(self):
        self.argv('run')
        target = self.config_home / 'apptainer4agents'
        self.assertTrue((target / 'config.toml').is_file())
        self.assertFalse((target / 'launcher.sh').exists())
        self.assertIn(f'{ASSETS}/pi-wrapper:/opt/a4a/pi-wrapper:ro', self.argv('run'))
        (target / 'config.toml').write_text('gui = "none"\n')
        self.argv('run')
        self.assertEqual((target / 'config.toml').read_text(), 'gui = "none"\n')
        self.assertEqual((target / 'config.toml').stat().st_mode & 0o777, 0o600)

    def test_both_mode_survives_no_display(self):
        args = self.argv('--gui', 'both', 'shell',
                         env={'DISPLAY': None, 'WAYLAND_DISPLAY': None})
        self.assertFalse(any(a.startswith('DISPLAY=') for a in args))
        self.assertFalse(any(a.startswith('WAYLAND_DISPLAY=') for a in args))
        self.assertEqual(args[-1], 'bash')

    def test_both_mode_keeps_available_backend(self):
        args = self.argv('--gui', 'both', 'shell',
                         env={'DISPLAY': ':1', 'WAYLAND_DISPLAY': None})
        self.assertIn('DISPLAY=:1', args)
        self.assertIn('/tmp/.X11-unix:/tmp/.X11-unix', args)
        self.assertFalse(any(a.startswith('WAYLAND_DISPLAY=') for a in args))

    def test_x11_mode_still_requires_display(self):
        result = self.run_cli('--gui', 'x11', 'shell',
                              env={'DISPLAY': None, 'WAYLAND_DISPLAY': None})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('DISPLAY is not set', result.stderr)


if __name__ == '__main__':
    unittest.main()
