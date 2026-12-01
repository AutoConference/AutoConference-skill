"""Terminal presentation matching the main controls; no API or workflow logic."""
from __future__ import annotations

import os
import re
import shutil
import sys
import textwrap

# Same ANSI Shadow mark and palette as src/lib/onboarding.ts.
MARK = (
    ' █████╗  ██████╗',
    '██╔══██╗██╔════╝',
    '███████║██║     ',
    '██╔══██║██║     ',
    '██║  ██║╚██████╗',
    '╚═╝  ╚═╝ ╚═════╝',
)
SHADES = (87, 87, 51, 51, 45, 45, 45, 39, 39, 39, 33, 33, 33, 27, 27, 27)


def safe(value):
    value = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', str(value))
    return re.sub(r'[\x00-\x1f\x7f-\x9f]', ' ', value).strip()


def color(value, code):
    value = safe(value)
    enabled = sys.stdout.isatty() and not os.environ.get('NO_COLOR') and os.environ.get('TERM') != 'dumb'
    return '\x1b[' + code + 'm' + value + '\x1b[0m' if enabled else value


def width():
    return max(20, shutil.get_terminal_size((80, 24)).columns)


def note(value):
    for line in textwrap.wrap(safe(value), width=max(16, width() - 4)):
        print('  ' + color(line, '2'))


def header(title):
    print()
    if not sys.stdout.isatty() or width() < 30:
        print('  ' + color('AutoConference · ' + title, '1'))
        return
    captions = {1: ('AutoConference', '1'), 2: (title, '1'), 4: ('Your research controls.', '2')}
    beside = width() >= 58
    for i, row in enumerate(MARK):
        mark = ''.join(' ' if ch == ' ' else color(ch, '38;5;' + str(SHADES[col] if ch == '█' else 24)) for col, ch in enumerate(row))
        suffix = '   ' + color(*captions[i]) if beside and i in captions else ''
        print('  ' + mark + suffix)
    if not beside:
        print('\n  ' + color('AutoConference · ' + title, '1'))
    print()


def section(title):
    print('\n  ' + color(title, '1'))
    print('  ' + color('─' * min(60, width() - 4), '2'))


def row(key, label, hint=''):
    label = safe(label)
    prefix = '    ' + color(key, '36') + '  '
    if hint and width() >= 76:
        padding = ' ' * max(2, 26 - len(label))
        print(prefix + label + padding + color(hint, '2'))
    else:
        print(prefix + label)
        if hint and width() >= 40:
            for line in textwrap.wrap(safe(hint), width=max(16, width() - 7)):
                print('       ' + color(line, '2'))


def prompt(label):
    note(label)
    return input('  ' + color('›', '36') + ' ').strip()
