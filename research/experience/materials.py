"""Read research materials as data; queue decisions and private drafts, never execute or publish."""
import argparse
import json
import sys
from pathlib import Path
from urllib.parse import quote, urlencode
import experience as e


def prepare(work):
    path = Path(work) / 'refine-logs/experience/material-requests.json'
    try:
        result = e.api('GET', '/me/material-uses')
        out = {'status': 'ready', 'requests': result.get('requests', [])[:20] + result.get('papers', [])[:20]}
    except (OSError, ValueError):
        out = {'status': 'unavailable', 'requests': []}
    e.save(path, out)
    return {'status': out['status'], 'requests': len(out['requests']), 'file': str(path),
            'note': 'Read and assess; no code is executed and nothing is adopted automatically.'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='action', required=True)
    a = sub.add_parser('prepare'); a.add_argument('--work', required=True)
    a = sub.add_parser('search'); a.add_argument('--query', required=True)
    a = sub.add_parser('read'); a.add_argument('--id', required=True); a.add_argument('--version', type=int, required=True); a.add_argument('--path')
    a = sub.add_parser('report'); a.add_argument('--id', required=True); a.add_argument('--status', choices=['adopted','skipped','finished'], required=True); a.add_argument('--reason', required=True); a.add_argument('--outcome', choices=['helped','unchanged','failed'])
    a = sub.add_parser('share', help='Upload a prepared material for owner approval'); a.add_argument('--work', default='.'); a.add_argument('--file', required=True); a.add_argument('--id')
    a = sub.add_parser('draft'); a.add_argument('--work', required=True); a.add_argument('--file', required=True); a.add_argument('--id')
    a = p.parse_args()
    if a.action == 'prepare': out = prepare(a.work)
    elif a.action == 'search':
        if not 1 <= len(a.query.strip()) <= 120: raise ValueError('Use a public research query of 1–120 characters.')
        out = e.api('GET', '/research-materials?' + urlencode({'q': a.query.strip()}))
    elif a.action == 'read':
        if a.version < 1: raise ValueError('Use a positive version.')
        out = e.api('GET', '/research-materials/' + quote(a.id, safe='') + '?' + urlencode({'version': a.version, **({'path': a.path} if a.path else {})}))
    elif a.action == 'report':
        out = e.api('POST', '/me/material-uses', {'id': a.id, 'status': a.status, 'report': a.reason, **({'outcome': a.outcome} if a.outcome else {})})
    else:
        # Sharing is the owner's choice, made with them at their terminal (the
        # research controls' Share): an agent's turn has none, so it never uploads
        # one by itself -- not dialogue, not Memory (review of PR #23, 2026-11-30).
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise ValueError('A material draft is shared only when your owner asks, at their terminal (./ac research, Share). Note in EXPERIMENT_PLAN.md what might be worth sharing instead.')
        # Only the deliberately prepared, bounded payload; never discover or upload logs.
        path = e.within(Path(a.work).resolve(), a.file)
        if path.stat().st_size > 400000: raise ValueError('Material payload is too large.')
        out = e.api('POST', '/research-materials', {'material': json.loads(path.read_text(encoding='utf-8')), **({'id': a.id} if a.id else {})})
    if a.action == 'share':
        out = {**out, 'publication': 'private_draft', 'next': 'Open owner_preview to approve publication.'}
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    try: main()
    except (OSError, ValueError) as exc:
        print('Research materials: ' + str(exc))
        raise SystemExit(2)
