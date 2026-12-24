import importlib.util
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location('guard', Path(__file__).resolve().parents[1] / 'src/a4a/assets/pi-wrapper/guard.py')

class GuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = importlib.util.module_from_spec(SPEC)
        SPEC.loader.exec_module(cls.g)

    def test_supervisor_advertises_pi_and_store_at_exec(self):
        from unittest.mock import patch
        import os
        import sys
        control = Path('/private/project')
        with patch.object(sys, 'orig_argv', ['python3', '/usr/local/bin/pi']), \
             patch.object(sys, 'argv', ['/usr/local/bin/pi', '-c']), \
             patch.dict(os.environ, {'PI_CODING_AGENT_DIR': '/original/agent', 'A4A_SOURCE_AGENT_DIR': '/original/agent'}), \
             patch.object(os, 'execve') as execute:
            self.g.advertise_supervisor(control)
        executable, argv, env = execute.call_args.args
        self.assertEqual(executable, sys.executable)
        self.assertEqual(argv[0], 'pi')
        self.assertEqual(argv[2:], ['-c'])
        self.assertEqual(env['PI_CODING_AGENT_DIR'], '/private/project/agent')
        self.assertEqual(env['A4A_SOURCE_AGENT_DIR'], '/original/agent')
        self.assertNotIn('--session-dir', argv)
        with patch.object(sys, 'orig_argv', ['pi', '/wrapper/guard.py']), \
             patch.dict(os.environ, {'PI_CODING_AGENT_DIR': '/private/project/agent'}), \
             patch.object(os, 'execve') as execute:
            self.g.advertise_supervisor(control)
            execute.assert_not_called()

    def test_advertisement_visible_in_proc_after_real_exec(self):
        import json
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as d:
            probe = Path(d) / 'probe.py'
            probe.write_text(
                'import importlib.util,json,sys\n'
                'from pathlib import Path\n'
                f'spec=importlib.util.spec_from_file_location("guard", {str(SPEC.origin)!r})\n'
                'guard=importlib.util.module_from_spec(spec); spec.loader.exec_module(guard)\n'
                'guard.__file__=__file__\n'
                'guard.advertise_supervisor(Path("/private/project"))\n'
                'print(json.dumps({"argv":Path("/proc/self/cmdline").read_bytes().decode().split("\\0"),'
                '"env":Path("/proc/self/environ").read_bytes().decode().split("\\0")}))\n')
            result = subprocess.run([sys.executable, str(probe)], capture_output=True, text=True, timeout=5, check=True)
            observed = json.loads(result.stdout)
            self.assertEqual(observed['argv'][0], 'pi')
            self.assertIn('PI_CODING_AGENT_DIR=/private/project/agent', observed['env'])

    def test_concurrent_controls_share_only_transcripts(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            project = Path(d)
            with patch.object(self.g.sys, 'orig_argv', ['python3', '/usr/local/bin/pi']):
                first = self.g.session_control(project)
                second = self.g.session_control(project)
            self.assertNotEqual(first, second)
            self.assertEqual(first.parent, project / 'runs')
            import fcntl
            with open(first / 'supervisor.lock', 'w') as one, open(second / 'supervisor.lock', 'w') as two:
                fcntl.flock(one, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(two, fcntl.LOCK_EX | fcntl.LOCK_NB)
            (project / 'sessions').mkdir()
            (project / 'sessions/old.jsonl').write_text('legacy conversation')
            for control in (first, second):
                self.g.seed_agent(project / 'missing', control / 'agent')
                self.g.link_sessions(project, control)
            (first / 'request.json').write_text('first')
            self.assertFalse((second / 'request.json').exists())
            self.assertEqual((second / 'agent/sessions/old.jsonl').read_text(), 'legacy conversation')
            self.assertEqual((first / 'agent/sessions').resolve(), (second / 'agent/sessions').resolve())
            args = self.g.command('/real/pi', [], first, [])
            shared = str((project / 'sessions').resolve())
            self.assertIn(['--bind', shared, shared], [args[i:i+3] for i in range(len(args)-2)])
            with patch.object(self.g.sys, 'orig_argv', ['pi', '/wrapper/guard.py']), \
                 patch.dict(self.g.os.environ, {'A4A_RUN_ID': first.name}):
                self.assertEqual(self.g.session_control(project), first)

    def test_dead_run_scratch_removed_on_new_run(self):
        from unittest.mock import patch
        import fcntl
        with tempfile.TemporaryDirectory() as d:
            project = Path(d)
            runs = project / 'runs'
            dead = runs / 'run-dead'
            live = runs / 'run-live'
            for item in (dead, live):
                (item / 'tmp').mkdir(parents=True)
                (item / 'tmp/old.txt').write_text('stale')
                (item / 'supervisor.lock').write_text('')
            with open(live / 'supervisor.lock', 'w') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with patch.object(self.g.sys, 'orig_argv', ['python3', '/usr/local/bin/pi']), \
                     patch.dict(self.g.os.environ, {'A4A_RUN_ID': ''}):
                    control = self.g.session_control(project)
            self.assertFalse(dead.exists())
            self.assertTrue((live / 'tmp/old.txt').exists())
            self.assertTrue(control.is_dir())

    def test_identity_without_forwarding(self):
        args = self.g.credential_args(Path('/user'))
        self.assertNotIn('--bind', args)
        self.assertIn('/user/.gitconfig', args)
        self.assertIn('HOME', args)

    def test_validate_directory(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'project').mkdir()
            self.assertEqual(self.g.validate(str(root / 'project'), [root]), root / 'project')
            with self.assertRaises(ValueError):
                self.g.validate('/', [root])
            (root / 'escape').symlink_to('/etc')
            with self.assertRaises(ValueError):
                self.g.validate(str(root / 'escape'), [root])

    def test_persisted_write_grants_validate_and_revoke(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            valid = root / 'valid'
            outside = root / 'outside'
            valid.mkdir()
            outside.mkdir()
            store = root / 'state/project/write-grants.json'
            store.parent.mkdir(parents=True)
            store.write_text(json.dumps([str(valid)]))
            grants = self.g.load_grants(store, [valid])
            self.assertEqual(grants, [valid])
            grants = self.g.revoke(grants, valid)
            store.write_text(json.dumps([str(g) for g in grants]))
            self.assertEqual(json.loads(store.read_text()), [])
            store.write_text(json.dumps([str(valid), str(outside), None, '/missing']))
            self.assertEqual(self.g.load_grants(store, [valid]), [])
            store.write_text('{corrupt')
            self.assertEqual(self.g.load_grants(store, [valid]), [])

    def test_sandbox_readonly_and_private_namespaces(self):
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [])
        self.assertIn('--ro-bind', args)
        for flag in ['--unshare-pid', '--unshare-user', '--cap-drop', '--new-session']:
            self.assertIn(flag, args)
        self.assertIn(['--ro-bind', str(Path.cwd()), '/workspace'],
                      [args[i:i+3] for i in range(len(args)-2)])
        self.assertNotIn('--session-dir', args)

    def test_root_writable_home_readonly(self):
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [Path('/home/agent/project')])
        self.assertIn('--bind', args[:args.index('--proc')])
        self.assertIn('/', args[args.index('--bind') + 1:args.index('--proc')])
        self.assertNotIn('--ro-bind', ' '.join(args[:args.index('--proc')]))
        self.assertIn('--ro-bind', args)

    def test_private_state_mounts_after_readonly_home(self):
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [])
        home = next(i for i in range(len(args)) if args[i] == '--ro-bind' and args[i + 1] != '/dev/null')
        state = max(i for i in range(len(args)) if args[i] == '--bind' and args[i + 1] == '/tmp/control')
        self.assertGreater(state, home)

    def test_runtime_state_hidden_after_grants_before_control_restore(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            state = home / 'state'
            state.mkdir()
            control = state / 'pi/project/runs/run-one'
            with patch.dict(self.g.os.environ, {'A4A_HOST_HOME': str(home), 'A4A_STATE': str(state)}), \
                 patch.object(self.g.Path, 'cwd', return_value=home):
                args = self.g.command('/real/pi', [], control, [home])
            triples = [args[i:i+3] for i in range(len(args)-2)]
            grant = next(i for i in range(len(args)-2)
                         if args[i:i+3] == ['--bind', str(home), str(home)])
            for alias in (state, Path('/home/agent/state'), Path('/workspace/state')):
                mask = next(
                    i for i in range(len(args)-1) if args[i:i+2] == ['--tmpfs', str(alias)])
                self.assertGreater(mask, grant)
                self.assertLess(mask, next(i for i in range(len(args)-2)
                    if args[i:i+3] == ['--bind', str(control), str(control)]))

    def test_saved_session_must_stay_in_shared_store(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            project = root / 'project'
            project.mkdir()
            control = project / 'runs/run-one'
            control.mkdir(parents=True)
            (control / 'agent').mkdir()
            self.g.link_sessions(project, control)
            link = control / 'agent/sessions'
            store = (project / 'sessions').resolve()
            saved = str(store / 'saved.jsonl')
            self.assertTrue(link.is_symlink())
            self.assertEqual(self.g.session_file(saved, store), saved)
            self.assertEqual(self.g.session_file(str(store / 'nested/../saved.jsonl'), store), saved)
            # Pi reports the same-path control directory, which links to the store.
            self.assertEqual(self.g.session_file(str(link / 'saved.jsonl'), store), saved)
            outside = root / 'other-run/agent/sessions'
            outside.mkdir(parents=True)
            (root / 'alias').symlink_to(outside, target_is_directory=True)
            for value in (str(outside / 'saved.jsonl'),
                          str(root / 'alias/saved.jsonl'),
                          str(root / 'project/sessions-evil/saved.jsonl'),
                          str(root / 'project/sessions'),
                          '/run/a4a-pi/agent/sessions/saved.jsonl',
                          str(store / 'saved.txt'), '', None, 42):
                with self.assertRaises(ValueError, msg=value):
                    self.g.session_file(value, store)

    def test_herdr_socket_masked_through_every_alias(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            with patch.dict(self.g.os.environ, {'A4A_HOST_HOME': str(home),
                                                'HERDR_SOCKET_PATH': str(home / 'herdr.sock')}), \
                 patch.object(self.g.Path, 'cwd', return_value=home):
                args = self.g.command('/real/pi', [], Path('/tmp/control'), [])
            triples = [args[i:i+3] for i in range(len(args)-2)]
            for alias in (home / 'herdr.sock', Path('/home/agent/herdr.sock'),
                          Path('/workspace/herdr.sock')):
                self.assertIn(['--ro-bind', '/dev/null', str(alias)], triples)
        outside = '/run/user/1000/herdr/socket'
        with patch.dict(self.g.os.environ, {'A4A_HOST_HOME': '/home/user',
                                            'HERDR_SOCKET_PATH': outside}), \
             patch.object(self.g.Path, 'cwd', return_value=Path('/project')):
            args = self.g.command('/real/pi', [], Path('/tmp/control'), [])
        triples = [args[i:i+3] for i in range(len(args)-2)]
        self.assertIn(['--ro-bind', '/dev/null', outside], triples)
        self.assertNotIn(['--ro-bind', '/dev/null', '/home/agent' + outside], triples)
        self.assertNotIn(['--ro-bind', '/dev/null', '/workspace' + outside], triples)

    def test_prompt_tmpdir_reachable_at_identical_host_path(self):
        import stat
        with tempfile.TemporaryDirectory() as d:
            control = Path(d) / 'runs/run-one'
            control.mkdir(parents=True)
            tmp = self.g.prompt_scratch(control)
            self.assertEqual(tmp, control / 'tmp')
            self.assertEqual(stat.S_IMODE(tmp.stat().st_mode), 0o1777)
            args = self.g.command('/real/pi', [], control, [])
            triples = [args[i:i+3] for i in range(len(args)-2)]
            pairs = [args[i:i+2] for i in range(len(args)-1)]
            # Host editors can reach the file: the temporary directory is the
            # same absolute path inside the sandbox and on the host.
            self.assertTrue(tmp.is_relative_to(control))
            self.assertIn(['--bind', str(control), str(control)], triples)
            setenv = args[args.index('TMPDIR')-1:args.index('TMPDIR')+2]
            self.assertEqual(setenv, ['--setenv', 'TMPDIR', str(tmp)])
            # /tmp is the same private directory on the host side, so ordinary
            # temporary files stay private and therefore survive restarts.
            self.assertIn(['--bind', str(tmp), '/tmp'], triples)
            self.assertNotIn(['--tmpfs', '/tmp'], pairs)
            self.assertNotEqual(setenv[2], '/tmp')
            (tmp / 'prompt.md').write_text('typed by the user')
            self.assertEqual((Path(d) / 'runs/run-one/tmp/prompt.md').read_text(),
                             'typed by the user')
            # A restart reuses the same private directory.
            (tmp / 'kept.txt').write_text('survives approval restart')
            restart_args = self.g.command('/real/pi', [], control, [])
            restart_triples = [restart_args[i:i+3] for i in range(len(restart_args)-2)]
            self.assertIn(['--bind', str(tmp), '/tmp'], restart_triples)
            self.assertTrue((tmp / 'kept.txt').exists())
            self.assertEqual(self.g.prompt_scratch(control), tmp)
            self.assertEqual(stat.S_IMODE(tmp.stat().st_mode), 0o1777)

    def test_private_agent_state(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'host-agent'
            source.mkdir()
            (source / 'settings.json').write_text('{}')
            (source / 'trust.json.lock').mkdir()
            (source / 'npm').mkdir()
            target = root / 'private-agent'
            self.g.seed_agent(source, target)
            self.assertEqual((target / 'settings.json').read_text(), '{}')
            self.assertFalse((target / 'trust.json.lock').exists())
            self.assertTrue((target / 'npm').is_symlink())
            (target / 'settings.json').write_text('private')
            self.assertEqual((source / 'settings.json').read_text(), '{}')
            self.g.seed_agent(source, target)
            self.assertEqual((target / 'settings.json').read_text(), 'private')
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [])
        self.assertIn('PI_CODING_AGENT_DIR', args)
        self.assertIn('/tmp/control/agent', args)

    def test_seed_agent_adds_agents_to_existing_target(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'host-agent'
            source.mkdir()
            (source / 'settings.json').write_text('host')
            (source / 'agents').mkdir()
            (source / 'agents/custom.md').write_text('agent')
            target = root / 'private-agent'
            self.g.seed_agent(source, target)
            self.assertEqual((target / 'settings.json').read_text(), 'host')
            self.assertTrue((target / 'agents').is_symlink())
            self.assertEqual((target / 'agents/custom.md').read_text(), 'agent')
            legacy = root / 'legacy-agent'
            legacy.mkdir()
            (legacy / 'settings.json').write_text('private')
            self.g.seed_agent(source, legacy)
            self.assertTrue((legacy / 'agents').is_symlink())
            self.assertEqual((legacy / 'settings.json').read_text(), 'private')
            self.g.seed_agent(source, legacy)
            self.assertEqual((legacy / 'agents').resolve(), (source / 'agents').resolve())

    def test_seed_agent_loads_whole_tree_preserving_symlinks(self):
        import stat
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'host-agent'
            source.mkdir()
            (source / 'settings.json').write_text('{}')
            (source / 'custom-dir').mkdir()
            (source / 'custom-dir/file.txt').write_text('dir')
            (source / 'arbitrary.conf').write_text('conf')
            (root / 'linked-file.txt').write_text('linked')
            (source / 'link-to-file').symlink_to(root / 'linked-file.txt')
            (source / 'dangling').symlink_to('/nonexistent/target')
            target = root / 'private-agent'
            self.g.seed_agent(source, target)
            self.assertTrue((target / 'custom-dir').is_symlink())
            self.assertEqual((target / 'custom-dir').resolve(), (source / 'custom-dir').resolve())
            self.assertEqual((target / 'arbitrary.conf').read_text(), 'conf')
            self.assertEqual(stat.S_IMODE((target / 'arbitrary.conf').stat().st_mode), 0o600)
            for name in ('link-to-file', 'dangling'):
                self.assertTrue((target / name).is_symlink())
                self.assertEqual(self.g.os.readlink(target / name), self.g.os.readlink(source / name))
            self.assertEqual((target / 'link-to-file').read_text(), 'linked')
            self.assertFalse((target / 'dangling').exists())
            (target / 'settings.json').write_text('private')
            (source / 'added.txt').write_text('new')
            (source / 'added-link').symlink_to(root / 'linked-file.txt')
            self.g.seed_agent(source, target)
            self.assertEqual((target / 'settings.json').read_text(), 'private')
            self.assertEqual((target / 'added.txt').read_text(), 'new')
            self.assertTrue((target / 'added-link').is_symlink())
            self.assertEqual(self.g.os.readlink(target / 'added-link'), self.g.os.readlink(source / 'added-link'))

    def test_grant_is_explicit(self):
        args = self.g.command('/real/pi', [], Path('/tmp/control'), [Path('/home/agent/project')])
        i = args.index('/home/agent/project')
        self.assertEqual(args[i-1:i+2], ['--bind', '/home/agent/project', '/home/agent/project'])

    def test_billion_context_directories_writable(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d) / 'home'
            dirs = self.g.billion_context_dirs(home)
            expected = {home / '.config/billion-context', home / '.cache/billion-context',
                        home / '.local/state/billion-context',
                        home / '.local/share/billion-context'}
            self.assertEqual({p.resolve() for p in dirs}, expected)
            for path in expected:
                self.assertTrue(path.is_dir())
            args = self.g.command('/real/pi', [], Path('/tmp/control'), [], extension_dirs=dirs)
            triples = [args[i:i+3] for i in range(len(args)-2)]
            home_ro = triples.index(['--ro-bind', str(Path.cwd()), str(Path.cwd())])
            for path in expected:
                bind = ['--bind', str(path.resolve()), str(path.resolve())]
                self.assertIn(bind, triples)
                self.assertGreater(triples.index(bind), home_ro)

    def test_revoke_parent_and_child_grants(self):
        grants = [Path('/home/agent'), Path('/home/agent/project'), Path('/workspace')]
        kept = self.g.revoke(grants, Path('/home/agent/project'))
        self.assertEqual(kept, [Path('/workspace')])

    def test_startup_permissions_text_lists_saved_grants(self):
        import json
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            project = root / 'project'
            project.mkdir()
            grants = {'exact': [{'identity': ['/usr/bin/bash'], 'args': ['deploy.sh'], 'directory': '/work', 'timeout_seconds': 30}],
                      'broad': [{'identity': ['/usr/bin/git']}]}
            (project / 'host-grants.json').write_text(json.dumps(grants))
            text = self.g.permissions_text([root / 'writable'], project)
            self.assertIn('Writable real directories (no approval prompt): ' + str(root / 'writable'), text)
            self.assertIn("Exact host command (same executable, arguments, directory and timeout): /usr/bin/bash ['deploy.sh'] in /work (timeout 30s)", text)
            self.assertIn('Any-argument host command: /usr/bin/git', text)
            (project / 'host-grants.json').write_text('{broken')
            text = self.g.permissions_text([], project)
            self.assertIn('No real directory is writable yet', text)
            self.assertIn('No host command is approved yet', text)

    def test_reason_required(self):
        for reason in [None, '', '  \n', 42]:
            with self.assertRaises(ValueError):
                self.g.reason_from({'reason': reason})
        with self.assertRaises(ValueError):
            self.g.reason_from({})
        self.assertEqual(self.g.reason_from({'reason': '  Run tests  '}), 'Run tests')
