"""Retain native build diagnostics and expose failed-command details to checks."""
import os
from pathlib import Path
import re
import subprocess
import sys

label, *command = sys.argv[1:]
if not re.fullmatch(r'[a-z0-9-]+', label) or not command:
    raise SystemExit('Pass a diagnostic label and command')
root = Path(__file__).resolve().parents[1]
report = root / 'test-results' / ('ci-' + label + '.log')
report.parent.mkdir(parents=True, exist_ok=True)


def failure_excerpt(text):
    """Put actionable test failures before the GitHub annotation size limit."""
    lines = text.splitlines()
    markers = re.compile(
        r'^(?:not ok\b|FAIL:|ERROR:|FAILED\b|Traceback \(most recent call last\):|'
        r'AssertionError:|Error:)', re.IGNORECASE,
    )
    selected = []
    used = set()
    for index, line in enumerate(lines):
        if not markers.search(line.strip()):
            continue
        start, end = max(0, index - 2), min(len(lines), index + 9)
        for row in range(start, end):
            if row not in used:
                selected.append(lines[row])
                used.add(row)
        if sum(len(row) + 1 for row in selected) >= 3400:
            break
    excerpt = '\n'.join(selected) if selected else '\n'.join(lines[-80:])
    return excerpt[-3400:]


if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
with report.open('w', encoding='utf-8') as log:
    child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding='utf-8', errors='replace')
    for line in child.stdout:
        log.write(line)
        print(line, end='', flush=True)
    code = child.wait()
if code and os.getenv('GITHUB_ACTIONS') == 'true':
    details = failure_excerpt(report.read_text(encoding='utf-8'))
    details = details.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
    print('::error title=Native preview check failed::' + label + '%0A' + details)
sys.exit(code)
