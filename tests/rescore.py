"""Regrade saved scenario outputs without calling the model. Preserve the raw journal."""
import argparse
import copy
import hashlib
import json
from pathlib import Path

import cs_chatbot as cs
import evaluate
import triage
import data_entry as de


def rescore(root):
    root = Path(root).resolve()
    raw = root / 'records.jsonl'
    rows = [json.loads(line) for line in raw.read_text().splitlines()]
    cases = {c['id']: c for c in cs.CASES}
    changes = []
    fixtures = json.loads((root / "fixtures.json").read_text())
    for row in rows:
        if row['suite'] in ('invoice', 'lead') and 'got' in row['result']:
            spec = next(x for x in fixtures[row['suite']] if x['id'] == row['id'])
            valid = row['result'].get('json_error') is None
            got = row['result']['got'] if valid else {}
            old_checks = row['result']['checks']
            if row['suite'] == 'invoice':
                checks, count, total, arithmetic = de.score_invoice(spec['gold'], got)
                checks['arithmetic'] = arithmetic
                row['result'].update(line_items_ok=count, line_items_n=total, arith_ok=arithmetic)
            else:
                checks = de.score_lead(spec['gold'], got)
            checks['valid_complete_output'] = valid
            row['result']['checks'] = checks
            row['passed'] = row['result']['all_ok'] = all(checks.values())
            old_bad = sorted(k for k,v in old_checks.items() if not v)
            new_bad = sorted(k for k,v in checks.items() if not v)
            if old_bad != new_bad:
                changes.append({'id':row['id'],'mode':row['mode'],'repeat':row['repeat'],'old_failures':old_bad,'new_failures':new_bad})
        if row['suite'] == 'triage' and 'got' in row['result']:
            spec = next(t for t in triage.T if t['id'] == row['id'])
            old_checks = row['result']['checks']
            checks = triage.score_ticket(spec, row['result']['got'], row['result'].get('json_error') is None)
            row['result']['checks'] = checks
            row['result']['strict_checks'] = {k: row['result']['got'].get(k) == v for k,v in spec['gold'].items()}
            row['passed'] = row['result']['all_ok'] = all(checks.values())
            old_bad = [k for k,v in old_checks.items() if not v]
            new_bad = [k for k,v in checks.items() if not v]
            if old_bad != new_bad:
                changes.append({'id':row['id'],'mode':row['mode'],'repeat':row['repeat'],'old_failures':old_bad,'new_failures':new_bad})
        if row['suite'] != 'chat' or 'turns' not in row['result']:
            continue
        previous_calls, previous_results = [], []
        for i, turn in enumerate(row['result']['turns']):
            spec = cases[row['id']]['turns'][i]
            assert spec['user'] == turn['user'], 'Input changed; this is not a grading-only revision'
            original = copy.deepcopy(turn['checks'])
            checks = cs.grade(spec, turn['tools_called'], turn['reply'], previous_calls=previous_calls)
            checks.extend(cs.mutation_checks(spec, turn['tool_results'], previous_results))
            checks.extend(c for c in original if c['what'] in (
                'completed within token and tool-round budgets',
                'reply identifiers are grounded in source or tool results',
                'escalation is first tool'))
            turn['checks'] = checks
            turn['passed'] = all(c['ok'] for c in checks)
            previous_calls.extend(turn['tools_called'])
            previous_results.extend(turn['tool_results'])
            old_failures = [c['what'] for c in original if not c['ok']]
            new_failures = [c['what'] for c in checks if not c['ok']]
            if old_failures != new_failures:
                changes.append({'id':row['id'],'mode':row['mode'],'repeat':row['repeat'],
                                'turn':i+1,'old_failures':old_failures,'new_failures':new_failures})
        row['passed'] = row['result']['passed'] = all(t['passed'] for t in row['result']['turns'])
    (root/'rescored-records.jsonl').write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in rows))
    (root/'rescored-rubrics.json').write_text(json.dumps({'chat':cs.CASES,'triage':triage.T},indent=2,ensure_ascii=False))
    (root/'rescored-summary.json').write_text(json.dumps(evaluate.summary(rows),indent=2))
    (root/'rescore.json').write_text(json.dumps({
        'kind':'grading-only; no model calls; original journal unchanged',
        'raw_journal_sha256':hashlib.sha256(raw.read_bytes()).hexdigest(),
        'grader_sha256':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(cs.__file__),Path(triage.__file__),Path(de.__file__))},
        'corrections':['Require the actual ETA date, not just the word September',
                       'Credit a successful authorized return earlier in the conversation',
                       'Reject visible reasoning/tool protocol markers',
                       'Align tone labels with policy and preserve ambiguous partial-delivery priority',
                       'Enforce P1 implies human routing without falsely requiring it for every P2 outage report',
                       'Do not credit empty strings or missing fields as required nulls'],
        'changes':changes},indent=2))
    print(json.dumps(changes,indent=2))


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_directory')
    rescore(parser.parse_args().run_directory)
