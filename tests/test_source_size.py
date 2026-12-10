"""The src size metric: comments and docstrings excluded, shipped data counted.

`scripts/count_source.py` is the only accepted measurement, so a reported
number can be reproduced with `python3 scripts/count_source.py`. The recorded
budget below is the current size; it exists to stop silent growth.

The 1000-line goal is not met: src/ was already 1090 lines at HEAD, before the
host editor existed, so reaching 1000 would require deleting verified behaviour
as well as adding that feature for free. See .planning/progress.md.
"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import count_source  # noqa: E402  (path set above on purpose)

BUDGET = 1360


class CountingRules(unittest.TestCase):
    """Pin the counting rules, so the number cannot be tuned by accident."""

    def count(self, name, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / name
            path.write_text(text)
            return count_source.code_lines(path)

    def test_python_comments_and_docstrings_do_not_count(self):
        text = ('"""Module docstring\n'
                'spanning lines."""\n'
                '\n'
                'import os  # trailing comment\n'
                '\n'
                '\n'
                'def function():\n'
                '    """Doc."""\n'
                '    return 1\n')
        self.assertEqual(self.count('sample.py', text), 3)

    def test_shell_script_comments_do_not_count(self):
        self.assertEqual(self.count('sample.sh', '#!/usr/bin/env bash\n'
                                                   '# a comment\n\n'
                                                   'echo hello\n'), 1)

    def test_typescript_comments_do_not_count(self):
        text = ('import thing from "other";\n'
                '// line comment\n'
                '/* block\n'
                '   comment */\n'
                'const value = 1;\n')
        self.assertEqual(self.count('sample.ts', text), 2)

    def test_multiline_payload_counts_as_code(self):
        text = 'INSTRUCTIONS = """first\nsecond\n"""\n'
        self.assertEqual(self.count('payload.py', text), 3)


class RecordedSize(unittest.TestCase):
    def test_src_stays_within_the_recorded_budget(self):
        total = sum(count_source.code_lines(path)
                    for path in count_source.source_files())
        self.assertLessEqual(total, BUDGET, f'src grew to {total} code lines')


if __name__ == '__main__':
    unittest.main()
