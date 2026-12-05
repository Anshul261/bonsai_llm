"""Sequential, resumable production-shaped benchmark; python3 tests/evaluate.py --help."""
import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import time
import urllib.request

import common
import cs_chatbot as cs
import data_entry as de
import triage


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def summary(rows):
    groups = collections.defaultdict(list)
    for row in rows:
        groups[(row['suite'], row['mode'])].append(row)
    result = {}
    for (suite, mode), records in sorted(groups.items()):
        requests = [t['response'] for r in records for t in r['trace']]
        field_counts = collections.defaultdict(lambda: [0, 0])
        for r in records:
            checks = r['result'].get('checks', {})
            for k, v in checks.items():
                field_counts[k][0] += bool(v)
                field_counts[k][1] += 1
        result[f'{suite}/{mode}'] = {
            'passed': sum(r['passed'] for r in records), 'n': len(records),
            'unique_cases': len({r['id'] for r in records}),
            'pass_rate': sum(r['passed'] for r in records) / len(records),
            'case_latency_p50_s': common.pct([r['elapsed_s'] for r in records], 50),
            'case_latency_p95_s': common.pct([r['elapsed_s'] for r in records], 95),
            'request_latency': common.latency_summary(requests),
            'request_visible_ttft_p50_s': common.pct([r['visible_ttft'] for r in requests], 50),
            'errors': sum(bool(r['error']) for r in requests),
            'truncations': sum(r['finish'] == 'length' for r in requests),
            'tokens': sum(r['usage'].get('completion_tokens', 0) for r in requests),
            'fields': dict(field_counts),
            'failed_cases': [{'id': r['id'], 'repeat': r['repeat']} for r in records if not r['passed']],
        }
        if suite == 'chat':
            turns = [t for r in records for t in r['result'].get('turns', [])]
            result[f'{suite}/{mode}'].update(
                turns_passed=sum(t['passed'] for t in turns), turns=len(turns),
                turn_latency_p50_s=common.pct([t['latency'] for t in turns], 50),
                turn_latency_p95_s=common.pct([t['latency'] for t in turns], 95),
                turn_visible_ttft_p50_s=common.pct([t['visible_ttft'] for t in turns], 50))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='tests/results/production-' + time.strftime('%Y%m%d-%H%M%S'))
    parser.add_argument('--repeats', type=int, default=2)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--modes', nargs='+', choices=['medium', 'xhigh'], default=['medium', 'xhigh'])
    parser.add_argument('--suites', nargs='+', choices=['chat', 'invoice', 'lead', 'triage'], default=['chat', 'invoice', 'lead', 'triage'])
    parser.add_argument('--limit', type=int, help='Smoke-test cap per suite; omitted for full corpus')
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be positive')
    if len(set(args.modes)) != len(args.modes) or len(set(args.suites)) != len(args.suites):
        parser.error('Duplicate modes or suites would duplicate observations')
    out = Path(args.output).resolve()
    manifest = out / 'manifest.json'
    previous = json.loads(manifest.read_text()) if manifest.exists() else None
    identity = {'args': vars(args), 'base': common.BASE, 'model': common.MODEL,
                'max_tokens': int(os.environ.get('BONSAI_MAX_TOKENS', '8192')),
                'source_sha256': {p.name: digest(p) for p in Path(__file__).parent.glob('*.py')}}
    # Reject incompatible resumes before overwriting any evidence or contacting the server.
    if previous and any(previous.get(k) != v for k, v in identity.items()):
        raise SystemExit('Refusing to resume with different configuration or source; use a new output directory')
    props = json.load(urllib.request.urlopen(common.BASE + '/props', timeout=10))
    if previous:
        stable_props = ('model_alias', 'model_path', 'model_ftype', 'chat_template',
                        'build_info', 'default_generation_settings', 'modalities', 'total_slots')
        if any(previous['props'].get(k) != props.get(k) for k in stable_props):
            raise SystemExit('Refusing to mix different server configurations in one run')
        datasets = json.loads((out / 'fixtures.json').read_text())
        invoices = datasets['invoice']
        if {i['id']: digest(i['path']) for i in invoices} != previous['images_sha256']:
            raise SystemExit('Saved invoice images changed; refusing to resume')
    else:
        out.mkdir(parents=True, exist_ok=True)
        common.RESULTS = str(out)
        de.OUT = str(out / 'invoices')
        Path(de.OUT).mkdir(exist_ok=True)
        random.seed(args.seed)
        invoices = [de.make_invoice(i) for i in range(12)]
        datasets = {'chat': cs.CASES, 'invoice': invoices, 'lead': de.LEADS, 'triage': triage.T}
        # Evaluator-only data: never appended to inference requests.
        common.save('fixtures.json', datasets)
    common.RESULTS = str(out)
    if not previous:
        metadata = {**identity, 'workers': 1, 'props': props,
                    'gpu': subprocess.run(['nvidia-smi', '--query-gpu=name,memory.used,memory.total,driver_version', '--format=csv,noheader'], capture_output=True, text=True).stdout,
                    'images_sha256': {i['id']: digest(i['path']) for i in invoices},
                    'fixtures_sha256': digest(out / 'fixtures.json')}
        common.save('manifest.json', metadata)
    elif previous.get('fixtures_sha256') and digest(out / 'fixtures.json') != previous['fixtures_sha256']:
        raise SystemExit('Saved fixture data changed; refusing to resume')
    journal = out / 'records.jsonl'
    rows = [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []
    finished = {(r['suite'], r['id'], r['mode'], r['repeat']) for r in rows}
    jobs = []
    for repeat in range(args.repeats):
        cases = [(suite, item) for suite in args.suites for item in datasets[suite][:args.limit]]
        random.Random(args.seed + repeat).shuffle(cases)
        for index, (suite, item) in enumerate(cases):
            modes = args.modes if (index + repeat) % 2 == 0 else args.modes[::-1]
            for mode in modes:
                jobs.append((suite, item, mode, repeat))
    print(f'{len(jobs)} sequential case runs; output={out}', flush=True)
    runners = {'chat': cs.run_case, 'invoice': de.run_invoice, 'lead': de.run_lead, 'triage': triage.run_ticket}
    for suite, item, mode, repeat in jobs:
        if (suite, item['id'], mode, repeat) in finished:
            continue
        common.local.trace = []
        common.local.seed = args.seed + repeat
        t0 = time.perf_counter()
        try:
            result = runners[suite](item, mode)
            passed = result.get('passed', result.get('all_ok', False))
        except Exception as exc:
            result, passed = {'harness_error': f'{type(exc).__name__}: {exc}'}, False
        row = {'suite': suite, 'id': item['id'], 'mode': mode, 'repeat': repeat,
               'elapsed_s': time.perf_counter() - t0, 'passed': bool(passed),
               'result': result, 'trace': common.local.trace}
        with journal.open('a') as f:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
            f.flush()
            os.fsync(f.fileno())
        rows.append(row)
        common.save('summary.json', summary(rows))
        print(f'PROGRESS {len(rows)}/{len(jobs)} {suite}/{item["id"]}/{mode} repeat={repeat} passed={passed} {row["elapsed_s"]:.1f}s', flush=True)
    common.save('completion.json', {'completed': True, 'case_runs': len(rows), 'expected': len(jobs)})
    print(json.dumps(summary(rows), indent=2), flush=True)


if __name__ == '__main__':
    main()
