#!/usr/bin/env python3
"""Count non-comment source lines that ship from src/.

Fair, reproducible metric used to track the source-size target:

* Files: every tracked or untracked file under src/ with a code extension
  (py, sh, ts, def, toml). Generated directories (__pycache__, *.egg-info)
  and caches are skipped.
* Blank lines never count.
* Comments never count: Python via tokenize, shell/`def`/`toml` via a leading
  `#`, TypeScript via `//` and `/* */`.
* Python module, class and function docstrings (real AST docstrings) never
  count. Other strings, including multi-line payloads such as the Pi system
  prompt, do count: they are data the program ships and the program would not
  work without them.
"""
import ast
import sys
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP = {'__pycache__', 'node_modules'}
SUFFIXES = {'.py', '.sh', '.ts', '.def', '.toml'}
SKIP_TOKENS = {tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
               tokenize.DEDENT, tokenize.ENDMARKER, tokenize.ENCODING}


def python_lines(text):
    """Lines holding code tokens, minus real module/class/function docstrings."""
    docstrings = set()
    try:
        tree = ast.parse(text)
    except SyntaxError as error:
        raise SystemExit(f'cannot parse Python source: {error}')
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                docstrings.update(range(body[0].lineno, body[0].end_lineno + 1))
    code = set()
    for token in tokenize.generate_tokens(iter(text.splitlines(True)).__next__):
        if token.type in SKIP_TOKENS:
            continue
        code.update(range(token.start[0], token.end[0] + 1))
    return len(code - docstrings)


def typescript_lines(text):
    counted, in_block = set(), False
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if in_block:
            in_block = '*/' not in stripped
            continue
        if stripped.startswith('/*'):
            in_block = '*/' not in stripped
            continue
        if stripped and not stripped.startswith('//'):
            counted.add(number)
    return len(counted)


def hash_comment_lines(text):
    return sum(1 for line in text.splitlines()
               if line.strip() and not line.strip().startswith('#'))


def code_lines(path):
    text = path.read_text(encoding='utf-8')
    if path.suffix == '.py':
        return python_lines(text)
    if path.suffix == '.ts':
        return typescript_lines(text)
    return hash_comment_lines(text)


def source_files(root=ROOT / 'src'):
    for path in sorted(Path(root).rglob('*')):
        if not path.is_file() or path.suffix not in SUFFIXES:
            continue
        if SKIP & set(path.parts) or 'egg-info' in str(path):
            continue
        yield path


def main():
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'src'
    total = 0
    for path in source_files(root):
        count = code_lines(path)
        total += count
        print(f'{count:6d}  {path.relative_to(root)}')
    print(f'{total:6d}  TOTAL ({root})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
