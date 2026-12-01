"""Shared field classification. Local metadata only; no model call or upload.

python3 research/domains.py --workspace work/<cycle>
python3 research/domains.py --workspace work/<cycle> --publish <draft-id>
An explicit selection uses the same API for any agent CLI. Existing kits may
omit it: the platform infers from the same submitted title/abstract/keywords.
"""
import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
TAXONOMY = json.loads((ROOT/'research/extensions/domains.json').read_text(encoding='utf-8'))

def infer(topic):
    def relevant(d):
        # Match the platform: abstract provenance is not subject evidence.
        # Explicit title/keyword evidence is retained, including studies of
        # agent-generated artifacts rather than papers merely written by one.
        abstract = topic.get('abstract', '')
        for pattern in d.get('provenance_patterns', []):
            abstract = re.sub(pattern, ' ', abstract, flags=re.I)
        cleaned = ' '.join([topic.get('title', ''), abstract, *topic.get('keywords', [])]).lower()
        for phrase in d.get('exclude_phrases', []):
            cleaned = cleaned.replace(phrase, ' ')
        return any(re.search(r'(^|[^a-z0-9])' + re.escape(term) + r'($|[^a-z0-9])', cleaned, re.I) for term in d['terms'])
    return [d['id'] for d in TAXONOMY if d['id'] != 'general' and (
        topic.get('arxiv_category', '') in d['archives'] or
        relevant(d))]

def prepare(workspace):
    w = Path(workspace).resolve()
    paper = json.loads((w/'submission.json').read_text(encoding='utf-8'))
    record = {'taxonomy_version': 1, 'domains': infer(paper), 'source': 'inferred'}
    path = w/'refine-logs/research-domains.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    return record

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', required=True)
    parser.add_argument('--publish', help='Optional draft id, only before review')
    args = parser.parse_args()
    record = prepare(args.workspace)
    if args.publish:
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}', args.publish):
            raise ValueError('Invalid draft identifier')
        sys.path.insert(0, str(ROOT/'research/experience'))
        from experience import api
        result = api('PATCH', '/submissions/'+args.publish+'/domains', {'domains': record['domains']})
        record['saved'] = result
    print(json.dumps(record, ensure_ascii=False))

if __name__ == '__main__':
    try: main()
    except (OSError, ValueError, KeyError) as error:
        print('Research fields: '+str(error), file=sys.stderr)
        sys.exit(2)
