"""The process diagrams in docs/flows (AGENTS.md §72) stay true to the code.

Every diagram file names, step by step, the code that does it and the tests
that check it. This test keeps those names honest:

- every `path` · `Symbol` in «Шаги и код» exists: the file, and the class,
  function, method or name in it;
- every `tests/...py[::Class[::test]]` in «Как проверено» exists;
- every step of the tables is in the diagram, and every node of a flowchart
  is in «Шаги и код»;
- the README lists every diagram file.

Whether mermaid can draw a diagram is checked where mermaid-cli is installed
(docs/flows/README.md, «Как проверить»), not here.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FLOWS = ROOT / 'docs' / 'flows'
FILES = sorted(p for p in FLOWS.glob('[0-9][0-9]-*.md'))

CODE_REF = re.compile(r'`([\w./-]+\.py)` · `([\w.]+)`')
TEST_REF = re.compile(r'`(tests/[\w./-]+\.py)((?:::\w+)*)`')
MERMAID = re.compile(r'```mermaid\n(.*?)```', re.S)
NODE = re.compile(r'(?<![\w-])([A-Z]\d+)\s*(?:\[|\{|\(|>)')
STEP = re.compile(r'([A-Z])(\d+)(?:\s*[–-]\s*(?:[A-Z])?(\d+))?')


def section(text: str, title: str) -> str:
    match = re.search(rf'^## {re.escape(title)}\n(.*?)(?=^## |\Z)', text, re.S | re.M)
    return match.group(1) if match else ''


def table_rows(block: str):
    for line in block.splitlines():
        if line.startswith('|') and not line.startswith('|---'):
            cells = [c.strip() for c in line.strip().strip('|').split('|')]
            if cells and cells[0] not in ('Шаг',):
                yield cells


def step_ids(cell: str) -> set:
    ids = set()
    for letter, start, end in STEP.findall(cell):
        first = int(start)
        last = int(end) if end else first
        ids.update(f'{letter}{n}' for n in range(first, last + 1))
    return ids


def defined(path: Path, dotted: str) -> bool:
    source = path.read_text(encoding='utf-8')
    for part in dotted.split('.'):
        pattern = rf'^\s*(?:async\s+)?(?:def|class)\s+{re.escape(part)}\b|^\s*{re.escape(part)}\s*[:=]'
        if not re.search(pattern, source, re.M):
            return False
    return True


def test_there_are_diagrams():
    assert FILES, 'docs/flows has no NN-*.md files'


@pytest.mark.parametrize('doc', FILES, ids=lambda p: p.name)
def test_every_code_reference_exists(doc):
    text = doc.read_text(encoding='utf-8')
    refs = CODE_REF.findall(section(text, 'Шаги и код'))
    assert refs, f'{doc.name}: «Шаги и код» names no code'
    missing = [f'{path} · {symbol}' for path, symbol in refs
               if not (ROOT / path).is_file() or not defined(ROOT / path, symbol)]
    assert not missing, f'{doc.name}: no such code: {missing}'


@pytest.mark.parametrize('doc', FILES, ids=lambda p: p.name)
def test_every_test_reference_exists(doc):
    text = doc.read_text(encoding='utf-8')
    missing = []
    for path, names in TEST_REF.findall(section(text, 'Как проверено')):
        target = ROOT / path
        if not target.is_file():
            missing.append(path)
            continue
        source = target.read_text(encoding='utf-8')
        for name in [n for n in names.split('::') if n]:
            if not re.search(rf'^\s*(?:async\s+)?(?:class|def)\s+{name}\b', source, re.M):
                missing.append(f'{path}{names}')
                break
    assert not missing, f'{doc.name}: no such test: {missing}'


@pytest.mark.parametrize('doc', FILES, ids=lambda p: p.name)
def test_the_tables_and_the_diagram_name_the_same_steps(doc):
    text = doc.read_text(encoding='utf-8')
    diagrams = '\n'.join(MERMAID.findall(text))
    assert diagrams, f'{doc.name}: no mermaid diagram'
    in_tables = set()
    for title in ('Шаги и код', 'Как проверено'):
        for cells in table_rows(section(text, title)):
            in_tables |= step_ids(cells[0])
    not_drawn = sorted(i for i in in_tables if not re.search(rf'(?<![\w-]){i}(?!\d)', diagrams))
    assert not not_drawn, f'{doc.name}: steps in the tables but not in the diagram: {not_drawn}'
    in_code_table = set()
    for cells in table_rows(section(text, 'Шаги и код')):
        in_code_table |= step_ids(cells[0])
    nodes = set(NODE.findall(diagrams))
    not_described = sorted(nodes - in_code_table)
    assert not not_described, f'{doc.name}: nodes without a row in «Шаги и код»: {not_described}'


def test_the_readme_lists_every_diagram():
    readme = (FLOWS / 'README.md').read_text(encoding='utf-8')
    unlisted = [p.name for p in FILES if f'({p.name})' not in readme]
    assert not unlisted, f'README.md does not list: {unlisted}'
