"""Check argv with a fake runtime: no downloads or host changes."""
import json
import os
from unittest.mock import patch
from pathlib import Path
import subprocess
import tempfile
import unittest

LAUNCHER = Path(__file__).resolve().parents[1] / 'src/a4a/assets/launcher.sh'
ASSETS = LAUNCHER.parent


class CLIArgs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / 'config'
        (self.config / 'pi-wrapper').mkdir(parents=True)
        for name in ('config.sh', 'container.def', 'bootstrap.sh'):
            (self.config / name).write_bytes((ASSETS / name).read_bytes())
        self.env_patch = patch.dict(os.environ, {'XDG_CONFIG_HOME': str(Path(self.tmp.name) / 'config'), 'A4A_ASSETS': str(ASSETS), 'A4A_CONFIG': str(self.config)})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.base = Path(self.tmp.name)
        self.state = self.base / 'state con spazi'
        self.project = self.base / 'project con spazi'
        self.project.mkdir()
        (self.state / 'rootfs').mkdir(parents=True)
        bin_dir = self.state / 'runtime/bin'
        bin_dir.mkdir(parents=True)
        stub = bin_dir / 'apptainer'
        stub.write_text('#!/usr/bin/env python3\nimport sys,json\nprint(json.dumps(sys.argv[1:]))\n')
        stub.chmod(0o755)

    def run_cli(self, *args):
        return subprocess.run(['bash', str(LAUNCHER), '--state', str(self.state),
                               '--project', str(self.project), '--gui', 'none', *args],
                              capture_output=True, text=True)

    def argv(self, *args):
        result = self.run_cli(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_recipe_uses_bubblewrap_not_deltabox(self):
        recipe = (ASSETS / 'container.def').read_text()
        self.assertIn('From: node:24-trixie', recipe)
        self.assertIn(' bubblewrap ', recipe)
        self.assertNotIn('deltabox', recipe)
        self.assertNotIn('fuse3', recipe)

    def test_fish_preinstalled(self):
        recipe = (ASSETS / 'container.def').read_text()
        self.assertTrue(' fish ' in recipe or 'apt install -y fish' in recipe)

    def test_fd_preinstalled(self):
        recipe = (ASSETS / 'container.def').read_text()
        self.assertIn(' fd-find ', recipe)
        self.assertIn('ln -s /usr/bin/fdfind /usr/local/bin/fd', recipe)
        self.assertIn('    fd --version', recipe)

    def test_run_default(self):
        args = self.argv('run', '--', '--help')
        self.assertIn('--writable', args)
        self.assertIn('--fakeroot', args)
        self.assertEqual(args[-2:], ['pi', '--help'])
        self.assertFalse((self.state / 'home/.pi/agent/deltabox.json').exists())

    def test_saved_desktop_and_gpu(self):
        (self.state / 'build-defaults').write_text('herdr-app\nnvidia\n')
        args = self.argv('run')
        self.assertEqual(args[-1], 'pi')
        self.assertIn('--nv', args)
        self.assertNotIn('--nv', self.argv('--gpu', 'none', 'run'))

    def test_build_saves_choices(self):
        (self.state / 'rootfs').rmdir()
        args = self.argv('--gpu', 'amd', 'build')
        self.assertNotIn('--build-arg', args)
        self.assertEqual((self.state / 'build-defaults').read_text(), 'pi\namd\n')

    def test_no_root(self):
        args = self.argv('--no-root', 'shell', '--', '-c', 'pi --version')
        self.assertNotIn('--fakeroot', args)
        self.assertEqual(args[-3:], ['bash', '-c', 'pi --version'])

    def test_readonly_gpu(self):
        args = self.argv('--read-only', '--gpu', 'amd', 'run')
        self.assertNotIn('--writable', args)
        self.assertIn('--rocm', args)
        self.assertEqual(args[-1], 'pi')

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
        with patch.dict(os.environ, {'HOME': str(home)}):
            args = self.argv('--no-root', 'run')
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
        with patch.dict(os.environ, {'DISPLAY': ':1', 'XAUTHORITY': str(auth)}):
            args = self.argv('--gui', 'x11', 'shell')
        self.assertIn(str(auth) + ':/tmp/a4a-xauthority:ro', args)
        self.assertIn('XAUTHORITY=/tmp/a4a-xauthority', args)
        self.assertTrue((self.state / 'tmp/a4a-xauthority').is_file())

    def test_state_inside_project(self):
        result = self.run_cli('--project', str(self.base), 'run')
        self.assertNotEqual(result.returncode, 0)

    def test_shipped_config_uses_auto(self):
        shipped = (ASSETS / 'config.sh').read_text()
        self.assertIn('\nGUI=auto ', shipped)
        self.assertNotIn('\nGUI=both\n', shipped)

    def test_both_mode_survives_no_display(self):
        for name in ('DISPLAY', 'WAYLAND_DISPLAY'):
            os.environ.pop(name, None)
        args = self.argv('--gui', 'both', 'shell')
        self.assertFalse(any(a.startswith('DISPLAY=') for a in args))
        self.assertFalse(any(a.startswith('WAYLAND_DISPLAY=') for a in args))
        self.assertEqual(args[-1], 'bash')

    def test_both_mode_keeps_available_backend(self):
        os.environ.pop('WAYLAND_DISPLAY', None)
        with patch.dict(os.environ, {'DISPLAY': ':1'}):
            args = self.argv('--gui', 'both', 'shell')
        self.assertIn('DISPLAY=:1', args)
        self.assertIn('/tmp/.X11-unix:/tmp/.X11-unix', args)
        self.assertFalse(any(a.startswith('WAYLAND_DISPLAY=') for a in args))

    def test_x11_mode_still_requires_display(self):
        os.environ.pop('DISPLAY', None)
        os.environ.pop('WAYLAND_DISPLAY', None)
        result = self.run_cli('--gui', 'x11', 'shell')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('DISPLAY is not set', result.stderr)


if __name__ == '__main__':
    unittest.main()
