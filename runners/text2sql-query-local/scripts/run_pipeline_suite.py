"""Run compositional candidates beside a fresh E0; never modify historical runs."""
import argparse
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import datetime as dt
import hashlib
import json
import os
import platform
import sqlite3
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import run_baseline as base
from common_pipeline import Pipeline, PipelineConfig, ROOT, answer_free
from codex_provider import CodexGenerator

INPUT = 'evals/combined/model_inputs.v0.3.json'
GOLD = 'evals/combined/study-v0.3.json'
CONFIGS = 'experiments/pipeline/configs.json'


def write(path, value):
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    temp.replace(path)


def hash_file(path):
    data = Path(path).read_bytes()
    if Path(path).suffix in ('.py', '.md', '.txt', '.json', '.yaml', '.yml'):
        data = data.replace(b'\r\n', b'\n').replace(b'\r', b'\n')
    return hashlib.sha256(data).hexdigest()


def load_configs(names, baseline_id='E0'):
    raw = json.loads((ROOT / CONFIGS).read_text())['configs']
    configs = {x['id']: PipelineConfig(**x) for x in raw}
    if len(configs) != len(raw) or len(set(names)) != len(names):
        raise ValueError('Configuration IDs must be unique')
    if baseline_id not in names or set(names) - configs.keys():
        raise ValueError('Include selected baseline and only registered configuration IDs')
    return [configs[name] for name in names]


def select_inputs(ids):
    manifest = json.loads((ROOT / 'evals/combined/manifest.v0.3.json').read_text())
    if hash_file(ROOT / INPUT) != manifest['model_inputs_sha256']:
        raise ValueError('Frozen model input hash changed')
    items = json.loads((ROOT / INPUT).read_text())['items']
    if [x['id'] for x in items] != manifest['ids']:
        raise ValueError('Frozen question IDs changed')
    if ids:
        if len(ids) != len(set(ids)) or set(ids) - {x['id'] for x in items}:
            raise ValueError('Unknown or duplicate question ID')
        items = [x for x in items if x['id'] in ids]
    for item in items:
        answer_free(item)
    return items


def fingerprints(db):
    manifest = json.loads((ROOT / 'evals/combined/manifest.v0.3.json').read_text())
    result = {'db': hash_file(db)}
    if result['db'] != manifest['db_sha256']:
        raise ValueError('Olist DB differs from frozen v0.3')
    for key, file in [('input', INPUT), ('schema', base.SCHEMA_FILE)]:
        result[key] = hash_file(ROOT / file)
    if result['schema'] != manifest['schema_sha256']:
        raise ValueError('Frozen schema changed')
    files = [ROOT / CONFIGS, ROOT / 'scripts/common_pipeline.py', ROOT / 'scripts/run_pipeline_suite.py',
             ROOT / 'scripts/codex_provider.py', ROOT / 'scripts/run_baseline.py', ROOT / 'scripts/ossie_context.py', ROOT / 'scripts/graph_mcp.py', ROOT / 'scripts/hybrid_context.py']
    files += sorted((ROOT / 'experiments/inputs').rglob('*'))
    files += sorted((ROOT / 'scripts/vendor/a4_ksj').glob('*.py'))
    result['code_and_inputs'] = {str(p.relative_to(ROOT)): hash_file(p) for p in files if p.is_file() and '__pycache__' not in str(p)}
    return result


def grade_records(records, gold_items):
    gold = {x['id']: x for x in gold_items}
    graded = []
    for record in records:
        if record['status'] in ('generation_error', 'retrieval_error'):
            raise ValueError('Infrastructure failure: this suite is not a valid performance run')
        item = gold[record['id']]
        ok, reason = (base.compare(item, record.get('columns'), record.get('rows'))
                      if record['executed'] else (False, record.get('error') or 'execution failed'))
        graded.append({**record, 'status': 'pass' if ok else 'fail', 'reason': reason,
                       'difficulty': item.get('difficulty', '')})
    return graded


def comparisons(graded, config_ids, repeats, item_ids, baseline_id='E0'):
    out = []
    for repetition in range(1, repeats + 1):
        baseline = [r for r in graded if r['config_id'] == baseline_id and r['repeat'] == repetition]
        for name in config_ids:
            rows = [r for r in graded if r['config_id'] == name and r['repeat'] == repetition]
            if {r['id'] for r in rows} != set(item_ids) or len(rows) != len(item_ids):
                raise ValueError('Incomplete or duplicate result coverage')
            out.append({'config_id': name, 'repeat': repetition, 'metrics': base.metrics(rows),
                        ('vs_fresh_E0' if baseline_id == 'E0' else 'vs_fresh_baseline'): base.compare_to_baseline(rows, {'results': baseline})})
    return out


def score(folder):
    manifest = json.loads((folder / 'manifest.json').read_text())
    if manifest['status'] != 'complete':
        raise ValueError('Cannot grade an incomplete suite')
    records = [json.loads(line) for line in (folder / 'records.jsonl').read_text().splitlines()]
    if len(records) != manifest['expected_records']:
        raise ValueError('Result count mismatch')
    if hash_file(folder / 'records.jsonl') != manifest['records_sha256']:
        raise ValueError('Frozen query records changed')
    # Only here is answer-bearing data loaded, after all configurations freeze.
    fixed = json.loads((ROOT / 'evals/combined/manifest.v0.3.json').read_text())
    if hash_file(ROOT / GOLD) != fixed['dataset_sha256']:
        raise ValueError('Frozen gold dataset changed')
    gold = json.loads((ROOT / GOLD).read_text())
    gold = gold.get('items', gold) if isinstance(gold, dict) else gold
    graded = grade_records(records, gold)
    result = {'format': 'pipeline-suite-v1', 'scope': 'full49' if len(manifest['item_ids']) == 49 else 'smoke_subset',
              'question_count': len(manifest['item_ids']), 'repeats': manifest['repeats'],
              'note': 'Compared only with fresh '+manifest.get('baseline_id','E0')+' in this suite; no historical baseline replaced.',
              'manifest': manifest, 'records_sha256': manifest['records_sha256'],
              'comparisons': comparisons(graded, manifest['config_ids'], manifest['repeats'], manifest['item_ids'], manifest.get('baseline_id','E0')),
              'results': [{'id': x['id'], 'config_id': x['config_id'], 'repeat': x['repeat'],
                           'status': x['status'], 'reason': x['reason'], 'executed': x['executed']} for x in graded]}
    attempts = folder / 'attempts.jsonl'
    failed = [json.loads(line) for line in attempts.read_text().splitlines()] if attempts.exists() else []
    result['failed_generation_attempts'] = {'count': len(failed), 'usage_unknown': bool(failed),
                                             'seconds': sum(x['seconds'] for x in failed)}
    write(folder / 'summary.json', result)
    lines = ['# Common pipeline comparison', '', 'Scope: ' + result['scope'], '',
             '| Configuration | Repeat | EX | Executed | Calls | Tokens | Seconds | Newly correct | Newly wrong |',
             '|---|---:|---:|---:|---:|---:|---:|---|---|']
    for row in result['comparisons']:
        m, v = row['metrics'], row.get('vs_fresh_E0', row.get('vs_fresh_baseline'))
        lines.append(f"| {row['config_id']} | {row['repeat']} | {m['ex_passed']}/{m['sql_total']} | {m['executed']} | {m['calls']} | {m['total_tokens']} | {m['seconds']} | {', '.join(v['new_pass']) or '-'} | {', '.join(v['new_fail']) or '-'} |")
    lines += ['', 'Smoke subsets are wiring checks, not full 49-question accuracy claims.',
              'No statistically significant improvement is claimed from a small or single run.']
    (folder / 'report.md').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines))
    return result


def run_jobs(jobs, work, workers=1):
    """Bound in-flight questions; stop refilling after an infrastructure failure.

    Already running questions finish and can be checkpointed. Each worker owns
    its model generator and SQLite connection. Only the parent writes results.
    """
    jobs = iter(jobs)
    if workers == 1:
        for job in jobs:
            result = work(job)
            yield result
            if result['status'] == 'generation_error':
                return
        return
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = set()
        for _ in range(workers):
            job = next(jobs, None)
            if job is not None:
                pending.add(pool.submit(work, job))
        stopped = False
        while pending:
            finished, pending = wait(pending, return_when=FIRST_COMPLETED)
            completed = [future.result() for future in finished]
            stopped = stopped or any(r['status'] == 'generation_error' for r in completed)
            for result in completed:
                yield result
            if not stopped:
                for _ in completed:
                    job = next(jobs, None)
                    if job is not None:
                        pending.add(pool.submit(work, job))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['preview', 'run', 'score'])
    parser.add_argument('--baseline', default='E0', help='Fresh reference configuration included in this suite')
    parser.add_argument('--configs', default='E0,B1_corrected,B3,A3_B,C1,C2,C3')
    parser.add_argument('--ids', help='Comma separated frozen model-input IDs; omit for all 49')
    parser.add_argument('--repeat', type=int, default=1)
    parser.add_argument('--workers', type=int, choices=range(1, 5), default=1, help='Fixed concurrent questions, recorded in the environment')
    parser.add_argument('--out-dir')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--model', default='gpt-6-luna')
    parser.add_argument('--effort', default='medium', choices=['low', 'medium', 'high', 'xhigh'])
    parser.add_argument('--db', default='data/olist.db')
    parser.add_argument('--sql-timeout', type=float, default=10)
    parser.add_argument('--max-rows', type=int, default=1000)
    args = parser.parse_args(argv)
    if args.mode == 'score':
        if not args.out_dir:
            parser.error('--out-dir required')
        score(Path(args.out_dir))
        return
    if args.repeat < 1 or args.sql_timeout <= 0 or args.max_rows < 1:
        parser.error('Positive repeat, timeout and row bound required')
    configs = load_configs(args.configs.split(','), baseline_id=args.baseline)
    items = select_inputs(args.ids.split(',') if args.ids else None)
    pipes = {c.id: Pipeline(c) for c in configs}  # Validate all dependencies before model calls.
    count = len(items) * args.repeat
    bounds = {c.id: {'min_calls': count * (2 if c.early_exit else c.candidates) + count * (c.plan != 'none'),
                     'max_calls': count * (c.candidates + (c.plan != 'none') + c.repair)} for c in configs}
    if args.mode == 'preview':
        print(json.dumps({'question_count': len(items), 'repeats': args.repeat, 'call_bounds': bounds,
                          'preview_question': items[0]['id'],
                          'prompts': {c.id: pipes[c.id].prompt(items[0])[0] for c in configs}}, ensure_ascii=False, indent=2))
        return
    if not args.out_dir:
        parser.error('--out-dir required; use a new directory for every new experiment')
    db = str((ROOT / args.db).resolve())
    hashes = fingerprints(db)
    generator = CodexGenerator(args.model, args.effort)
    metadata = generator.preflight()
    compatibility = {'baseline_id':args.baseline, 'configurations': [asdict(c) for c in configs], 'item_ids': [x['id'] for x in items],
                     'repeats': args.repeat, 'fingerprints': hashes, 'provider': metadata,
                     'sql_timeout': args.sql_timeout, 'max_rows': args.max_rows,
                     'python': platform.python_version(), 'sqlite': sqlite3.sqlite_version,
                     'workers': args.workers, 'schedule': 'repeat/question/config; bounded completion-order checkpoints'}
    # Canonical JSON representation (tuples become lists) also matches resume files.
    compatibility = json.loads(json.dumps(compatibility))
    folder = Path(args.out_dir)
    manifest_path = folder / 'manifest.json'
    if folder.exists():
        if not args.resume or not manifest_path.exists():
            raise ValueError('Output exists; use a new directory or --resume')
        manifest = json.loads(manifest_path.read_text())
        prior_compatibility = dict(manifest['compatibility'])
        prior_compatibility.setdefault('baseline_id','E0')
        if prior_compatibility != compatibility:
            raise ValueError('Resume blocked: environment, code, inputs or options changed')
        if manifest['status'] == 'complete':
            score(folder)
            return
    else:
        folder.mkdir(parents=True)
        manifest = {'format': 'pipeline-suite-v1', 'status': 'running', 'started_at': dt.datetime.now(dt.timezone.utc).isoformat(),
                    'baseline_id': args.baseline,
                    'source_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                    'compatibility': compatibility, 'config_ids': [c.id for c in configs],
                    'item_ids': [x['id'] for x in items], 'repeats': args.repeat,
                    'expected_records': len(configs) * count, 'call_bounds': bounds}
    manifest['status'] = 'running'
    write(manifest_path, manifest)
    records_path = folder / 'records.jsonl'
    prior = [json.loads(line) for line in records_path.read_text().splitlines()] if records_path.exists() else []
    # Failed model calls are retained in attempts.jsonl, never silently graded or reused.
    done = {(r['repeat'], r['config_id'], r['id']) for r in prior}
    expected_keys = {(r, c.id, i['id']) for r in range(1, args.repeat + 1) for c in configs for i in items}
    if len(done) != len(prior) or done - expected_keys:
        raise ValueError('Duplicate or out-of-scope checkpoint record')
    jobs = [(rep, config, item) for rep in range(1, args.repeat + 1) for item in items for config in configs
            if (rep, config.id, item['id']) not in done]

    def work(job):
        rep, config, item = job
        # Never share a generator's call audit or a SQLite connection across threads.
        local_generator = CodexGenerator(args.model, args.effort)
        result = pipes[config.id].query(item, local_generator, db, args.sql_timeout, args.max_rows)
        result.update(config_id=config.id, repeat=rep)
        return result

    failed = False
    with records_path.open('a', encoding='utf-8') as stream:
        for result in run_jobs(jobs, work, args.workers):
            if result['status'] == 'generation_error':
                with (folder / 'attempts.jsonl').open('a') as attempts:
                    attempts.write(json.dumps(result, ensure_ascii=False) + '\n')
                failed = True
                manifest['status'] = 'interrupted'
                write(manifest_path, manifest)
                continue
            stream.write(json.dumps(result, ensure_ascii=False, allow_nan=False) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
            print(f"r{result['repeat']} {result['config_id']} {result['id']}: {result['status']}, {result['calls']} calls, {result['seconds']:.2f}s", flush=True)
    if failed:
        raise RuntimeError('Generation failed; suite paused, no performance score. See attempts.jsonl.')
    manifest.update(status='complete', records_sha256=hash_file(records_path),
                    completed_at=dt.datetime.now(dt.timezone.utc).isoformat())
    write(manifest_path, manifest)
    score(folder)


if __name__ == '__main__':
    main()
