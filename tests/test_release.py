"""Release tests: never upload, tag or change the real project version."""
from contextlib import redirect_stdout
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release', ROOT / 'scripts/release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleasePreparation(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.project = self.directory / 'pyproject.toml'
        self.original = b'[project]\nname = "apptainer4agents"\nversion = "0.1.1"\n'
        self.project.write_bytes(self.original)
        self.project_patch = patch.object(release, 'PROJECT', self.project)
        self.project_patch.start()
        self.addCleanup(self.project_patch.stop)

    def fake_run(self, *args, env=None):
        if args[1:3] == ('-m', 'build'):
            artifacts = Path(args[-1])
            artifacts.mkdir()
            wheel = artifacts / 'apptainer4agents-0.1.2-py3-none-any.whl'
            with zipfile.ZipFile(wheel, 'w') as archive:
                archive.writestr('apptainer4agents-0.1.2.dist-info/METADATA',
                                 'Metadata-Version: 2.1\nName: apptainer4agents\nVersion: 0.1.2\n')
            (artifacts / 'apptainer4agents-0.1.2.tar.gz').touch()

    def test_build_then_unpack_before_tests(self):
        with patch.object(release, 'run', side_effect=self.fake_run) as run:
            artifacts = release.prepare_release('0.1.2', self.directory)
        calls = [call.args for call in run.call_args_list]
        self.assertEqual(calls[0][:3], (sys.executable, '-m', 'build'))
        self.assertEqual(calls[1], (sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'))
        self.assertEqual(calls[2], ('node', 'tests/test_request.mjs'))
        # Tests must see the new metadata through PYTHONPATH, not an install.
        environment = run.call_args_list[1].kwargs['env']
        site = str(self.directory / 'site')
        self.assertEqual(environment['PYTHONPATH'].split(os.pathsep)[0], site)
        self.assertTrue((self.directory / 'site/apptainer4agents-0.1.2.dist-info/METADATA').is_file())
        self.assertEqual(len(artifacts), 2)
        self.assertIn('version = "0.1.2"', self.project.read_text())

    def test_original_pythonpath_is_preserved(self):
        with patch.dict(os.environ, {'PYTHONPATH': '/existing/path'}):
            environment = release.test_environment(self.directory / 'site')
        self.assertEqual(environment['PYTHONPATH'].split(os.pathsep),
                         [str(self.directory / 'site'), '/existing/path'])

    def test_preparation_failures_restore_exact_original(self):
        for stage in ('build', 'unittest', 'node'):
            with self.subTest(stage=stage), TemporaryDirectory(dir=self.directory) as work:
                def fail(*args, env=None):
                    if stage in args:
                        raise subprocess.CalledProcessError(1, args)
                    self.fake_run(*args)
                with patch.object(release, 'run', side_effect=fail):
                    with self.assertRaises(subprocess.CalledProcessError):
                        release.prepare_release('0.1.2', Path(work))
                self.assertEqual(self.project.read_bytes(), self.original)

    def test_keyboard_interrupt_restores_original(self):
        with patch.object(release, 'run', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                release.prepare_release('0.1.2', self.directory)
        self.assertEqual(self.project.read_bytes(), self.original)


class ConventionalCommits(unittest.TestCase):
    """Only real Conventional Commits qualify; prose must not be misread."""

    def test_breaking_header_forms_are_major(self):
        for header in ('feat!: drop the old flag', 'feat(api)!: drop the old flag',
                       'fix!: repair the socket', 'fix(guard)!: repair the socket',
                       'chore(deps)!: raise the minimum Python', 'refactor!: split the module'):
            with self.subTest(header=header):
                self.assertEqual(release.commit_level(header), 'major')

    def test_breaking_footer_is_major(self):
        message = 'fix(core): keep the socket\n\nBREAKING CHANGE: the socket moved\n'
        self.assertEqual(release.commit_level(message), 'major')
        self.assertEqual(release.commit_level(message.replace('BREAKING CHANGE', 'BREAKING-CHANGE')),
                         'major')
        # Body text is read, not just the subject line.
        self.assertEqual(release.commit_level('fix: keep it\n\nbody\n\nBREAKING CHANGE: moved'),
                         'major')

    def test_scoped_and_unscoped_feat_and_fix(self):
        for header, level in (('feat: add a flag', 'minor'), ('feat(cli): add a flag', 'minor'),
                              ('fix: repair it', 'patch'), ('fix(cli): repair it', 'patch')):
            with self.subTest(header=header):
                self.assertEqual(release.commit_level(header), level)

    def test_other_types_prose_and_merges_do_not_qualify(self):
        for message in ('docs: explain releases', 'chore(scripts): count lines',
                        'refactor: fold the loop', 'updated readme',
                        'add feat: prefixes to the docs',
                        'problems with breaking change: wording in prose',
                        'Merge branch fix/x into main', 'feat:no space after the colon',
                        'release 0.4.1'):
            with self.subTest(message=message):
                self.assertIsNone(release.commit_level(message))

    def test_breaking_wording_in_a_sentence_is_not_a_footer(self):
        message = 'fix(cli): keep reading\n\nThis is not a breaking change: nothing moved\n'
        self.assertEqual(release.commit_level(message), 'patch')

    def test_major_outranks_minor_outranks_patch(self):
        self.assertEqual(release.release_level(['feat: a', 'fix: b', 'chore: c']), 'minor')
        self.assertEqual(release.release_level(['fix: b', 'chore: c', 'docs: d']), 'patch')
        self.assertEqual(release.release_level(['feat: a', 'fix(guard)!: b']), 'major')
        self.assertIsNone(release.release_level(['docs: c', 'chore: d']))
        self.assertIsNone(release.release_level([]))


class ReleaseDecision(unittest.TestCase):
    """main() chooses the level from an isolated git history, never the real one."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / 'pyproject.toml'
        self.project.write_text('[project]\nname = "apptainer4agents"\nversion = "1.2.3"\n')
        self.original = self.project.read_bytes()
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.email', 'release@example.invalid')
        self.git('config', 'user.name', 'Release Test')
        for name, value in (('ROOT', self.root), ('PROJECT', self.project)):
            patcher = patch.object(release, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.root, check=True,
                              capture_output=True, text=True).stdout

    def commit(self, message):
        self.git('commit', '-q', '--allow-empty', '-m', message)

    def released(self, tag='v1.2.3'):
        self.git('tag', '-a', tag, '-m', f'Release {tag[1:]}')

    def decision(self):
        """The level main() would use, through the same range and helpers."""
        released = release.last_tag()
        return release.release_level(
            release.messages(f'{released}..HEAD' if released else 'HEAD'))

    def run_main(self, *arguments):
        """Run main() with uploads, edits and prompts forbidden."""
        output = io.StringIO()
        with patch.object(sys, 'argv', ['release.py', *arguments]), \
                patch.object(release, 'run', side_effect=AssertionError('must not run')), \
                patch('builtins.input', side_effect=AssertionError('must not ask')), \
                redirect_stdout(output):
            result = release.main()
        self.assertEqual(self.project.read_bytes(), self.original)
        return result, output.getvalue()

    def test_commits_before_the_last_tag_are_excluded(self):
        self.commit('feat(cli): released already')
        self.released()
        self.commit('fix(cli): after the release')
        self.assertEqual(self.decision(), 'patch')

    def test_breaking_change_after_the_tag_is_major(self):
        self.commit('fix: released already')
        self.released()
        self.commit('chore(deps)!: raise the minimum Python')
        self.assertEqual(self.decision(), 'major')

    def test_no_qualifying_commits_exit_without_touching_anything(self):
        self.commit('feat(cli): released already')
        self.released()
        self.commit('docs: describe the release flow')
        result, output = self.run_main()
        self.assertIsNone(result)
        self.assertIn('nothing to release', output)
        self.assertEqual(self.git('tag').split(), ['v1.2.3'])

    def test_dry_run_reports_the_level_and_changes_nothing(self):
        self.commit('feat(cli): add --dry-run')
        self.commit('fix(cli): keep the output stable')
        result, output = self.run_main('--dry-run')
        self.assertIsNone(result)
        self.assertIn('minor release 1.2.3 -> 1.3.0', output)
        self.assertIn('Dry run', output)
        self.assertEqual(self.git('tag').split(), [])

    def test_manual_level_is_refused(self):
        for argument in ('patch', 'minor', 'major'):
            with self.subTest(argument=argument), \
                    patch.object(sys, 'argv', ['release.py', argument]), \
                    self.assertRaisesRegex(SystemExit, 'Usage: scripts/release.py'):
                release.main()

    def test_first_release_reads_the_whole_history(self):
        self.commit('chore: initial import')
        self.commit('feat: add the CLI')
        self.assertIsNone(release.last_tag())
        result, output = self.run_main('--dry-run')
        self.assertIsNone(result)
        self.assertIn('minor release 1.2.3 -> 1.3.0', output)

    def test_latest_tag_must_match_the_project_version(self):
        self.commit('feat: something')
        self.released('v1.2.4')
        with patch.object(sys, 'argv', ['release.py', '--dry-run']), \
                self.assertRaisesRegex(SystemExit, 'does not match project version'):
            release.main()

    def test_eof_cancels_without_changing_project(self):
        self.commit('fix(cli): repair it')
        with patch.object(sys, 'argv', ['release.py']), \
                patch.object(release, 'run', side_effect=AssertionError('must not run')), \
                patch('builtins.input', side_effect=EOFError), \
                redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(SystemExit, 'interactive terminal'):
            release.main()
        self.assertEqual(self.project.read_bytes(), self.original)


if __name__ == '__main__':
    unittest.main()
