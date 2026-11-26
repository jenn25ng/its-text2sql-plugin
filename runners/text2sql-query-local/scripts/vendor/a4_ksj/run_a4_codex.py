"""A4 v0.3: three independent Codex SQL candidates, strict result voting, and replay scoring.

Generation writes one durable JSONL record immediately after every candidate.  It uses
the answer-free model input file.  ``score`` is a separate command which then loads the
study file and applies the repository's official ``run_baseline.compare`` function.
"""

import argparse
import copy
import csv
import datetime as dt
import hashlib
import json
import math
import os
import sys
import time
from decimal import Decimal
from pathlib import Path

# Also support Windows embeddable Python, whose ._pth file may omit the script directory.
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import run_baseline as baseline
import a4_selection_policy
from codex_provider import CodexGenerator


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path('evals/combined/manifest.v0.3.json')
MODEL_INPUTS = Path('evals/combined/model_inputs.v0.3.json')
STUDY = Path('evals/combined/study-v0.3.json')
SCHEMA = Path('evals/combined/schema.snapshot.json')
DATABASE = Path('data/olist.db')
DEFAULT_RUN_DIR = Path('experiments/results/a4-codex-v0.3-conditions-fixed')
EXPECTED_QUESTIONS = 49
CANDIDATE_COUNT = 3
COMPLETE_STATUSES = {'valid', 'sql_error', 'sql_timeout', 'truncated'}
SELECTION_POLICIES = ('baseline', 'validated')
GENERATION_MODES = ('full', 'early-exit')


class GenerationStopped(RuntimeError):
    """A provider/process failure was saved and the run must stop for later resume."""


def now_iso():
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec='seconds')


def sha256(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def sha256_text_lf(path):
    """Manifest text hashes are made from Git LF bytes; tolerate Windows CRLF checkout."""
    content = path.read_bytes().replace(b'\r\n', b'\n')
    return hashlib.sha256(content).hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write_json_atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def append_jsonl(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8', newline='\n') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, separators=(',', ':')) + '\n')
        stream.flush()
        os.fsync(stream.fileno())


def validate_assets(include_answers=False, root=ROOT):
    paths = {name: root / rel for name, rel in {
        'manifest': MANIFEST, 'model_inputs': MODEL_INPUTS, 'study': STUDY,
        'schema': SCHEMA, 'db': DATABASE,
    }.items()}
    missing = [str(path) for path in paths.values() if not path.is_file()]
    if missing:
        raise ValueError('필수 v0.3 파일이 없습니다: ' + ', '.join(missing))

    manifest = read_json(paths['manifest'])
    inputs_doc = read_json(paths['model_inputs'])
    inputs = inputs_doc.get('items') or []
    expected_ids = manifest.get('ids') or []
    if manifest.get('sql_count') != EXPECTED_QUESTIONS or len(expected_ids) != EXPECTED_QUESTIONS:
        raise ValueError('manifest.v0.3.json이 49문항 확정본이 아닙니다.')
    if len(inputs) != EXPECTED_QUESTIONS or [item.get('id') for item in inputs] != expected_ids:
        raise ValueError('model_inputs.v0.3.json의 49개 ID가 manifest와 다릅니다.')

    hashes = {
        'dataset': sha256_text_lf(paths['study']),
        'model_inputs': sha256_text_lf(paths['model_inputs']),
        'schema': sha256_text_lf(paths['schema']),
        'db': sha256(paths['db']),
    }
    expected_hashes = {
        'dataset': manifest.get('dataset_sha256'),
        'model_inputs': manifest.get('model_inputs_sha256'),
        'schema': manifest.get('schema_sha256'),
        'db': manifest.get('db_sha256'),
    }
    if hashes != expected_hashes:
        mismatches = [name for name in hashes if hashes[name] != expected_hashes[name]]
        raise ValueError('v0.3 고정 파일 해시가 manifest와 다릅니다: ' + ', '.join(mismatches))

    study = None
    if include_answers:
        study = read_json(paths['study'])
        if not isinstance(study, list) or len(study) != EXPECTED_QUESTIONS:
            raise ValueError('study-v0.3.json이 없거나 정확히 49문항이 아닙니다.')
        if [item.get('id') for item in study] != expected_ids:
            raise ValueError('study-v0.3.json의 문항 ID/순서가 manifest와 다릅니다.')
    return {'manifest': manifest, 'inputs': inputs, 'study': study, 'hashes': hashes}


def select_items(items, question_ids=None, limit=None):
    by_id = {item['id']: item for item in items}
    if question_ids:
        missing = [qid for qid in question_ids if qid not in by_id]
        if missing:
            raise ValueError('없는 문항 ID: ' + ', '.join(missing))
        selected = [by_id[qid] for qid in question_ids]
    else:
        selected = list(items)
    if limit is not None:
        selected = selected[:limit]
    if not selected:
        raise ValueError('실행할 문항이 없습니다.')
    return selected


def to_e0_prompt_item(item):
    """Adapt answer-free v0.3 inputs to the nested shape used by official E0."""
    adapted = dict(item)
    adapted['model_input'] = {
        'question': item['question'],
        'task_conditions': list(item.get('task_conditions') or []),
    }
    return adapted


def build_candidate_prompt(item):
    """Build exactly the same user prompt as E0 without adding answer fields."""
    return baseline.build_prompt(to_e0_prompt_item(item))


def load_records(path):
    if not path.exists():
        return []
    records = []
    with path.open(encoding='utf-8') as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f'{path} {line_number}행 JSON이 손상됐습니다.') from exc
    return records


def completed_by_key(records):
    completed = {}
    for record in records:
        key = (record.get('question_id'), record.get('candidate_index'))
        if record.get('status') in COMPLETE_STATUSES:
            completed[key] = record
    return completed


def next_attempt(records, question_id, candidate_index):
    return 1 + max((int(record.get('attempt', 0)) for record in records
                    if record.get('question_id') == question_id
                    and record.get('candidate_index') == candidate_index), default=0)


def sql_status(error):
    if error is None:
        return 'valid'
    if error.startswith('결과가 ') and error.endswith('행을 넘음'):
        return 'truncated'
    if 'interrupted' in error.lower():
        return 'sql_timeout'
    return 'sql_error'


def early_exit_can_omit_c3(records_by_index):
    """Return true only when C1/C2 are valid and have identical strict results."""
    c1, c2 = records_by_index.get(1), records_by_index.get(2)
    key1 = strict_result_key(c1) if c1 else None
    return key1 is not None and c2 is not None and key1 == strict_result_key(c2)


def aggregate_execution_metrics(selected, records, generation_mode='full',
                                active_wall_seconds=None):
    """Aggregate actual calls and measured resource use from durable records."""
    selected_ids = {item['id'] for item in selected}
    calls = [row for row in records if row.get('question_id') in selected_ids
             and row.get('type', 'candidate') == 'candidate']
    token_fields = ('input_tokens', 'cached_input_tokens', 'output_tokens', 'total_tokens')
    tokens = {name: 0 for name in token_fields}
    calls_with_usage = 0
    for record in calls:
        usage = record.get('usage')
        if not isinstance(usage, dict):
            continue
        measured = False
        for name in token_fields:
            value = usage.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                tokens[name] += value
                measured = True
        calls_with_usage += measured

    completed = completed_by_key(records)
    omissions = []
    selection_outcomes = []
    for item in selected:
        question_id = item['id']
        by_index = {index: completed[(question_id, index)] for index in (1, 2, 3)
                    if (question_id, index) in completed}
        omitted = (generation_mode == 'early-exit' and 3 not in by_index
                   and early_exit_can_omit_c3(by_index))
        if omitted:
            omissions.append(question_id)
        if omitted or len(by_index) == CANDIDATE_COUNT:
            choice = choose_early_exit(list(by_index.values()))
            selection_outcomes.append({
                'question_id': question_id,
                'selected_candidate_index': choice['selected_candidate_index'],
                'selection_reason': choice['reason'],
                'c3_omitted': omitted,
                'model_calls': len([
                    row for row in calls if row.get('question_id') == question_id
                ]),
            })

    metrics = {
        'actual_model_calls': len(calls),
        'omitted_c3_count': len(omissions),
        'omitted_c3_question_ids': omissions,
        'token_usage': tokens,
        'calls_with_token_usage': calls_with_usage,
        'calls_without_token_usage': len(calls) - calls_with_usage,
        'generation_seconds': round(sum(
            float(row.get('generation_seconds') or 0) for row in calls
        ), 6),
        'db_seconds': round(sum(float(row.get('db_seconds') or 0) for row in calls), 6),
        'selection_outcomes': selection_outcomes,
    }
    if active_wall_seconds is not None:
        measured_wall = round(float(active_wall_seconds), 6)
        metrics['wall_seconds'] = measured_wall
        metrics['active_wall_seconds'] = measured_wall
    return metrics


def progress_snapshot(selected, records, last_record=None, generation_mode='full',
                      active_wall_seconds=None):
    completed = completed_by_key(records)
    complete_questions = 0
    for item in selected:
        question_id = item['id']
        by_index = {index: completed[(question_id, index)] for index in (1, 2, 3)
                    if (question_id, index) in completed}
        if len(by_index) == CANDIDATE_COUNT or (
                generation_mode == 'early-exit' and 3 not in by_index
                and early_exit_can_omit_c3(by_index)):
            complete_questions += 1
    snapshot = {
        'updated_at': now_iso(),
        'selected_questions': len(selected),
        'candidate_target': len(selected) * CANDIDATE_COUNT,
        'completed_candidates': len([key for key in completed if key[0] in {x['id'] for x in selected}]),
        'completed_questions': complete_questions,
        'last_record': ({'question_id': last_record.get('question_id'),
                         'candidate_index': last_record.get('candidate_index'),
                         'status': last_record.get('status')}
                        if last_record else None),
    }
    if generation_mode == 'early-exit':
        snapshot['generation_mode'] = generation_mode
        snapshot['execution_metrics'] = aggregate_execution_metrics(
            selected, records, generation_mode, active_wall_seconds
        )
    return snapshot


def generate_candidates(selected, generator, db, records_path, progress_path,
                        sql_timeout=10.0, max_rows=1000, run_id='a4-v0.3',
                        generation_mode='full', events_path=None,
                        wall_started=None, wall_seconds_before=0.0):
    """Core resumable loop. Provider failures stop; SQL failures are saved and continue."""
    if generation_mode not in GENERATION_MODES:
        raise ValueError('알 수 없는 생성 모드: ' + str(generation_mode))
    wall_started = time.monotonic() if wall_started is None else wall_started
    events_path = events_path or progress_path.with_name('events.jsonl')
    records = load_records(records_path)
    completed = completed_by_key(records)
    recorded_candidate_omissions = {
        (row.get('question_id'), row.get('candidate_index')) for row in records
        if row.get('type') == 'candidate_omission' and row.get('status') == 'not_called'
    }
    existing_events = load_records(events_path)
    recorded_omissions = {
        row.get('question_id') for row in existing_events
        if row.get('type') == 'early_exit_c3_omitted'
    }

    def active_wall_seconds():
        return wall_seconds_before + (time.monotonic() - wall_started)

    def save_progress(last_record=None):
        write_json_atomic(
            progress_path,
            progress_snapshot(selected, records, last_record, generation_mode,
                              active_wall_seconds()),
        )

    connection = baseline.connect(str(db))
    try:
        for question_position, item in enumerate(selected, 1):
            prompt = build_candidate_prompt(item)
            prompt_hash = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
            system_hash = hashlib.sha256(baseline.SYSTEM_PROMPT.encode('utf-8')).hexdigest()
            for candidate_index in range(1, CANDIDATE_COUNT + 1):
                key = (item['id'], candidate_index)
                if key in completed:
                    print(f'[{question_position}/{len(selected)} {item["id"]}] '
                          f'C{candidate_index}/{CANDIDATE_COUNT} 저장됨 - 건너뜀', flush=True)
                    continue
                if candidate_index == 3 and generation_mode == 'early-exit':
                    by_index = {index: completed[(item['id'], index)] for index in (1, 2)
                                if (item['id'], index) in completed}
                    if early_exit_can_omit_c3(by_index):
                        omission = next((
                            row for row in records
                            if row.get('type') == 'candidate_omission'
                            and row.get('question_id') == item['id']
                            and row.get('candidate_index') == 3
                        ), None)
                        if key not in recorded_candidate_omissions:
                            omission = {
                                'type': 'candidate_omission', 'run_id': run_id,
                                'recorded_at': now_iso(), 'question_id': item['id'],
                                'question_position': question_position,
                                'candidate_index': 3, 'attempt': 0,
                                'status': 'not_called', 'error': None,
                                'raw_response': None, 'sql': None,
                                'columns': None, 'rows': None, 'row_count': None,
                                'result_complete': False, 'generation_seconds': None,
                                'db_seconds': None, 'usage': None,
                                'selected_candidate_index': 1,
                                'selection_reason': 'C1_C2_agree',
                            }
                            append_jsonl(records_path, omission)
                            records.append(omission)
                            recorded_candidate_omissions.add(key)
                        if item['id'] not in recorded_omissions:
                            append_jsonl(events_path, {
                                'type': 'early_exit_c3_omitted',
                                'recorded_at': now_iso(), 'run_id': run_id,
                                'question_id': item['id'], 'candidate_index': 3,
                                'status': 'not_called',
                                'selected_candidate_index': 1,
                                'selection_reason': 'C1_C2_agree',
                            })
                            recorded_omissions.add(item['id'])
                        save_progress(omission)
                        print(f'[{question_position}/{len(selected)} {item["id"]}] '
                              'C3/3 실제 호출 생략 - C1/C2 실행 결과 일치', flush=True)
                        break
                attempt = next_attempt(records, item['id'], candidate_index)
                record = {
                    'type': 'candidate', 'run_id': run_id, 'recorded_at': now_iso(),
                    'question_id': item['id'], 'question_position': question_position,
                    'candidate_index': candidate_index, 'attempt': attempt,
                    'prompt_sha256': prompt_hash, 'system_sha256': system_hash,
                    'raw_response': None, 'sql': None, 'columns': None, 'rows': None,
                    'row_count': None, 'result_complete': False,
                    'generation_seconds': None, 'db_seconds': None, 'usage': None,
                }
                generation_started = time.monotonic()
                try:
                    # Deliberately omit temperature. CodexGenerator starts a fresh ephemeral process.
                    raw, usage = generator(prompt, system=baseline.SYSTEM_PROMPT)
                    record.update(raw_response=raw, sql=baseline.extract_sql(raw), usage=usage or {},
                                  generation_seconds=round(time.monotonic() - generation_started, 6))
                except Exception as exc:
                    record.update(status='generation_error', error_type=type(exc).__name__,
                                  error=str(exc), usage_unknown=True,
                                  generation_seconds=round(time.monotonic() - generation_started, 6))
                    if getattr(generator, 'calls', None):
                        record['provider_audit'] = generator.calls[-1]
                    append_jsonl(records_path, record)
                    records.append(record)
                    save_progress(record)
                    print(f'[{question_position}/{len(selected)} {item["id"]}] '
                          f'C{candidate_index}/{CANDIDATE_COUNT} 생성 오류 저장 - 실행 중단', flush=True)
                    raise GenerationStopped(
                        f'{item["id"]} C{candidate_index} 생성/프로세스 오류. 저장 후 중단했으며 --resume으로 재시도할 수 있습니다.'
                    ) from exc

                db_started = time.monotonic()
                columns, rows, error = baseline.execute(
                    connection, record['sql'], timeout_s=sql_timeout, max_rows=max_rows)
                status = sql_status(error)
                record.update(
                    status=status, error=error, columns=columns, rows=rows,
                    row_count=len(rows) if rows is not None else None,
                    result_complete=status == 'valid',
                    db_seconds=round(time.monotonic() - db_started, 6),
                )
                if getattr(generator, 'calls', None):
                    record['provider_audit'] = generator.calls[-1]
                append_jsonl(records_path, record)
                records.append(record)
                completed[key] = record
                save_progress(record)
                print(f'[{question_position}/{len(selected)} {item["id"]}] '
                      f'C{candidate_index}/{CANDIDATE_COUNT} {status} 저장', flush=True)
    finally:
        # Release the Python authorizer callback before close (notably avoids a
        # lingering read-only file handle on Windows' sqlite3 build).
        connection.set_authorizer(None)
        connection.close()
    if generation_mode == 'early-exit':
        latest = next((row for row in reversed(records)
                       if row.get('question_id') in {item['id'] for item in selected}), None)
        save_progress(latest)
    return records


def canonical_number(value):
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if not math.isfinite(value):
        return repr(value)
    number = Decimal(str(value))
    if number == 0:
        return '0'
    return format(number.normalize(), 'f')


def canonical_value(value):
    if value is None:
        return ['null']
    if isinstance(value, bool):
        return ['bool', value]
    if isinstance(value, (int, float)):
        return ['number', canonical_number(value)]
    if isinstance(value, str):
        return ['string', value]
    if isinstance(value, bytes):
        return ['bytes', value.hex()]
    return [type(value).__name__, repr(value)]


def strict_result_key(record):
    """Aliases ignored; column count, row count/order, positions, and exact values retained."""
    if record.get('status') != 'valid':
        return None
    columns = record.get('columns') or []
    rows = record.get('rows')
    if rows is None:
        return None
    value = {
        'column_count': len(columns),
        'row_count': len(rows),
        'rows': [[canonical_value(cell) for cell in row] for row in rows],
    }
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def choose_single(records):
    c1 = next((record for record in records if record['candidate_index'] == 1), None)
    if c1 and c1.get('status') == 'valid':
        return {'selected_candidate_index': 1, 'selection_status': 'selected',
                'agreement': None, 'agreeing': 1, 'reason': 'C1'}
    return {'selected_candidate_index': None, 'selection_status': 'failed',
            'agreement': None, 'agreeing': 0, 'reason': 'C1_invalid'}


def choose_majority(records):
    groups = {}
    valid = []
    for record in sorted(records, key=lambda row: row['candidate_index']):
        key = strict_result_key(record)
        if key is not None:
            valid.append(record)
            groups.setdefault(key, []).append(record)
    if not valid:
        return {'selected_candidate_index': None, 'selection_status': 'failed',
                'agreement': False, 'agreeing': 0, 'reason': 'no_valid_candidate'}
    best = max(groups.values(), key=lambda group: (len(group), -group[0]['candidate_index']))
    agreeing = len(best)
    return {
        'selected_candidate_index': best[0]['candidate_index'],
        'selection_status': 'selected',
        'agreement': agreeing >= 2,
        'agreeing': agreeing,
        'reason': 'majority' if agreeing >= 2 else 'all_valid_results_different',
    }


def choose_early_exit(records):
    by_index = {record['candidate_index']: record for record in records}
    c1, c2 = by_index.get(1), by_index.get(2)
    if c1 and c2 and strict_result_key(c1) is not None and strict_result_key(c1) == strict_result_key(c2):
        return {'selected_candidate_index': 1, 'selection_status': 'selected',
                'agreement': True, 'agreeing': 2, 'reason': 'C1_C2_agree',
                'calls_needed': 2, 'c3_omittable': True}
    choice = choose_majority(records)
    choice.update(calls_needed=3, c3_omittable=False)
    return choice


def grade_choice(item, records_by_index, choice):
    index = choice['selected_candidate_index']
    if index is None:
        return {'status': 'selection_failed', 'reason': '유효한 선택 후보 없음'}
    record = records_by_index[index]
    passed, reason = baseline.compare(item, record['columns'], record['rows'])
    return {'status': 'pass' if passed else 'fail', 'reason': reason}


def prepare_question_selection(answer_free_item, records, selection_policy='baseline',
                               schema=None, policy_selector=None,
                               generation_mode='full'):
    """Freeze baseline and optional validated choices before official grading."""
    ordered = sorted(records, key=lambda row: row['candidate_index'])
    choices = {
        'single_c1': choose_single(ordered),
        'majority': choose_majority(ordered),
        'early_exit': choose_early_exit(ordered),
    }
    prepared = {'selection_policy': selection_policy, 'choices': choices}
    actual_early_exit = (
        generation_mode == 'early-exit' and len(ordered) == 2
        and early_exit_can_omit_c3({row['candidate_index']: row for row in ordered})
    )
    if generation_mode == 'early-exit':
        prepared['actual_generation'] = {
            'mode': generation_mode,
            'actual_model_calls': len(ordered),
            'c3_omitted': actual_early_exit,
            'selected_candidate_index': choices['early_exit']['selected_candidate_index'],
            'selection_reason': choices['early_exit']['reason'],
        }
    if selection_policy == 'baseline':
        return prepared
    if selection_policy != 'validated':
        raise ValueError('알 수 없는 선택 정책: ' + str(selection_policy))
    if answer_free_item is None or schema is None:
        raise ValueError('validated 선택에는 answer-free 문항과 schema가 필요합니다.')
    by_index = {record['candidate_index']: record for record in ordered}
    if actual_early_exit:
        prepared['validated'] = {
            'policy': 'validated', 'validator_status': 'not_run_early_exit',
            'existing_selected_candidate_index': choices['majority']['selected_candidate_index'],
            'selected_candidate_index': choices['majority']['selected_candidate_index'],
            'selection_changed': False,
            'selection_reason': 'EARLY_EXIT_C3_NOT_CALLED',
            'candidate_validations': [], 'validator_error': None,
        }
        return prepared
    if tuple(sorted(by_index)) != tuple(range(1, CANDIDATE_COUNT + 1)):
        raise ValueError('validated 선택에는 C1/C2/C3가 정확히 하나씩 필요합니다.')
    policy_selector = policy_selector or a4_selection_policy.select_candidate
    # Deliberately pass SQL only. Execution status, rows, errors, and grades do
    # not cross this boundary. The existing majority index is the sole result
    # of execution-time voting visible to the validator policy.
    prepared['validated'] = policy_selector(
        answer_free_item['id'], answer_free_item['question'],
        list(answer_free_item.get('task_conditions') or []), schema,
        {index: by_index[index].get('sql') for index in range(1, CANDIDATE_COUNT + 1)},
        choices['majority']['selected_candidate_index'],
    )
    return prepared


def grade_prepared_question(item, records, prepared):
    """Attach official grades after every selection in ``prepared`` is frozen."""
    ordered = sorted(records, key=lambda row: row['candidate_index'])
    by_index = {record['candidate_index']: record for record in ordered}
    candidate_grades = {}
    for index, record in by_index.items():
        if record.get('status') == 'valid':
            passed, reason = baseline.compare(item, record['columns'], record['rows'])
            candidate_grades[f'C{index}'] = {'status': 'pass' if passed else 'fail', 'reason': reason}
        else:
            candidate_grades[f'C{index}'] = {'status': 'candidate_failed', 'reason': record.get('status')}
    actual_generation = prepared.get('actual_generation')
    if actual_generation and actual_generation['c3_omitted']:
        candidate_grades['C3'] = {'status': 'not_called', 'reason': 'early_exit_omitted'}
    output = {'id': item['id'], 'candidate_grades': candidate_grades}
    for name in ('single_c1', 'majority', 'early_exit'):
        choice = copy.deepcopy(prepared['choices'][name])
        choice['grade'] = grade_choice(item, by_index, choice)
        output[name] = choice
    output['majority_effect_vs_c1'] = (
        'recovered' if output['single_c1']['grade']['status'] != 'pass'
        and output['majority']['grade']['status'] == 'pass'
        else 'worsened' if output['single_c1']['grade']['status'] == 'pass'
        and output['majority']['grade']['status'] != 'pass'
        else 'unchanged'
    )
    if actual_generation is not None:
        output['actual_generation'] = copy.deepcopy(actual_generation)
    if prepared['selection_policy'] == 'validated':
        validated = copy.deepcopy(prepared['validated'])
        selected = validated['selected_candidate_index']
        validated['selection_status'] = 'selected' if selected is not None else 'failed'
        validated['grade'] = grade_choice(item, by_index, validated)
        baseline_status = output['majority']['grade']['status']
        validated_status = validated['grade']['status']
        validated['effect_vs_majority'] = (
            'improved' if baseline_status != 'pass' and validated_status == 'pass'
            else 'regressed' if baseline_status == 'pass' and validated_status != 'pass'
            else 'unchanged'
        )
        output['validated'] = validated
        output['final_selection'] = {
            'policy': 'validated',
            'selected_candidate_index': selected,
            'selection_status': validated['selection_status'],
            'selection_reason': validated['selection_reason'],
            'grade': copy.deepcopy(validated['grade']),
        }
    return output


def score_question(item, records, selection_policy='baseline', answer_free_item=None,
                   schema=None, policy_selector=None, generation_mode='full'):
    prepared = prepare_question_selection(
        answer_free_item, records, selection_policy, schema, policy_selector,
        generation_mode,
    )
    return grade_prepared_question(item, records, prepared)


def score_run(run_dir, root=ROOT, selection_policy='baseline'):
    if selection_policy not in SELECTION_POLICIES:
        raise ValueError('알 수 없는 선택 정책: ' + str(selection_policy))
    # Phase 1 is answer-free. Candidate choices and validation signals are fully
    # frozen before study-v0.3.json is loaded for official grading.
    assets = validate_assets(include_answers=False, root=root)
    metadata_path = run_dir / 'run.json'
    if not metadata_path.is_file():
        raise ValueError(f'{metadata_path}가 없습니다.')
    metadata = read_json(metadata_path)
    if metadata.get('fingerprints') != assets['hashes']:
        raise ValueError('실행 기록과 현재 v0.3 평가 자료/DB의 해시가 다릅니다.')
    records = load_records(run_dir / 'candidates.jsonl')
    completed = completed_by_key(records)
    generation_mode = metadata.get('generation_mode', 'full')
    if generation_mode not in GENERATION_MODES:
        raise ValueError('run.json의 generation_mode이 유효하지 않습니다.')
    input_by_id = {item['id']: item for item in assets['inputs']}
    schema = read_json(root / SCHEMA) if selection_policy == 'validated' else None
    selected_ids = metadata.get('selected_question_ids') or []
    prepared_rows, incomplete = [], []
    for qid in selected_ids:
        by_index = {index: completed[(qid, index)] for index in (1, 2, 3)
                    if (qid, index) in completed}
        complete = len(by_index) == CANDIDATE_COUNT
        if (generation_mode == 'early-exit' and 3 not in by_index
                and early_exit_can_omit_c3(by_index)):
            complete = True
        if not complete:
            incomplete.append(qid)
            continue
        question_records = [by_index[index] for index in sorted(by_index)]
        prepared = prepare_question_selection(
            input_by_id[qid], question_records, selection_policy, schema,
            generation_mode=generation_mode,
        )
        prepared_rows.append((qid, question_records, prepared))

    frozen = json.dumps(
        [{'id': qid, 'prepared': prepared} for qid, _, prepared in prepared_rows],
        ensure_ascii=False, sort_keys=True,
    )
    graded_assets = validate_assets(include_answers=True, root=root)
    study_by_id = {item['id']: item for item in graded_assets['study']}
    results = [
        grade_prepared_question(study_by_id[qid], question_records, prepared)
        for qid, question_records, prepared in prepared_rows
    ]
    after_grading = json.dumps(
        [{'id': qid, 'prepared': prepared} for qid, _, prepared in prepared_rows],
        ensure_ascii=False, sort_keys=True,
    )
    if frozen != after_grading:
        raise ValueError('공식 채점 단계가 이미 고정된 후보 선택을 변경했습니다.')

    summary = {'questions_selected': len(selected_ids), 'questions_scored': len(results),
               'incomplete_question_ids': incomplete}
    for strategy in ('single_c1', 'majority', 'early_exit'):
        summary[strategy] = {
            status: sum(result[strategy]['grade']['status'] == status for result in results)
            for status in ('pass', 'fail', 'selection_failed')
        }
    summary['majority_effect_vs_c1'] = {
        effect: sum(result['majority_effect_vs_c1'] == effect for result in results)
        for effect in ('recovered', 'worsened', 'unchanged')
    }
    summary['early_exit'] = {
        'c3_omittable_calls': sum(result['early_exit']['c3_omittable'] for result in results),
        'actual_candidates_stored': (
            sum(len(question_records) for _, question_records, _ in prepared_rows)
            if generation_mode == 'early-exit' else len(results) * CANDIDATE_COUNT
        ),
    }
    if generation_mode == 'early-exit':
        progress_path = run_dir / 'progress.json'
        progress = read_json(progress_path) if progress_path.is_file() else {}
        wall_seconds = (progress.get('execution_metrics') or {}).get('active_wall_seconds')
        execution_metrics = aggregate_execution_metrics(
            [input_by_id[qid] for qid in selected_ids], records,
            generation_mode, wall_seconds,
        )
        summary['actual_execution'] = {
            'actual_model_calls': execution_metrics['actual_model_calls'],
            'omitted_c3_count': execution_metrics['omitted_c3_count'],
            'input_tokens': execution_metrics['token_usage']['input_tokens'],
            'output_tokens': execution_metrics['token_usage']['output_tokens'],
            'total_tokens': execution_metrics['token_usage']['total_tokens'],
            'generation_seconds': execution_metrics['generation_seconds'],
            'db_seconds': execution_metrics['db_seconds'],
            'wall_seconds': execution_metrics.get('wall_seconds'),
            'active_wall_seconds': execution_metrics.get('active_wall_seconds'),
        }
    if selection_policy == 'validated':
        summary['validated'] = {
            status: sum(result['validated']['grade']['status'] == status for result in results)
            for status in ('pass', 'fail', 'selection_failed')
        }
        summary['validated_effect_vs_majority'] = {
            effect: sum(result['validated']['effect_vs_majority'] == effect for result in results)
            for effect in ('improved', 'regressed', 'unchanged')
        }
        summary['validated_selection_changes'] = sum(
            result['validated']['selection_changed'] for result in results
        )
        summary['validator_error_fallbacks'] = sum(
            result['validated']['validator_status'] == 'error_fallback' for result in results
        )
        summary['validator_not_run_early_exit'] = sum(
            result['validated']['validator_status'] == 'not_run_early_exit'
            for result in results
        )
    scored = {
        'experiment': 'A4-codex-v0.3-three-candidate', 'scored_at': now_iso(),
        'cli_version': metadata.get('cli_version') or
                       (metadata.get('provider_metadata') or {}).get('cli_version'),
        'comparison_baseline': {
            'type': 'same_run_C1',
            'description': '공식 과거 E0 점수와 직접 비교하지 않고 같은 후보 묶음의 C1을 단일 생성 기준으로 사용',
        },
        'scorer': 'scripts.run_baseline.compare',
        'vote_rule': ('same column count, row count/order, column-position values; aliases ignored; '
                      'numeric 1 equals 1.0; no rounding; invalid/timeout/truncated excluded'),
        'source_run': str(run_dir), 'fingerprints': assets['hashes'],
        'summary': summary, 'results': results,
    }
    if generation_mode == 'early-exit':
        scored['generation_mode'] = generation_mode
        scored['execution_metrics'] = execution_metrics
    if selection_policy == 'baseline':
        write_json_atomic(run_dir / 'scoring.json', scored)
        write_comparison_csv(run_dir / 'comparison.csv', results)
    else:
        scored['selection_policy'] = 'validated'
        scored['selection_policy_rule'] = (
            'change the existing majority choice only when it has an accuracy signal and '
            'exactly one alternative has no accuracy signal; performance and feasibility '
            'signals do not affect selection'
        )
        write_json_atomic(run_dir / 'scoring-validated.json', scored)
        write_validated_comparison_csv(run_dir / 'comparison-validated.csv', results)
        (run_dir / 'selection-policy-report.md').write_text(
            build_validated_report(scored), encoding='utf-8'
        )
    return scored


def write_comparison_csv(path, results):
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ['id', 'c1_status', 'majority_status', 'majority_selected', 'majority_agreement',
              'majority_effect_vs_c1', 'early_exit_status', 'early_exit_selected',
              'c3_omittable', 'early_exit_calls_needed']
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for result in results:
            writer.writerow({
                'id': result['id'],
                'c1_status': result['single_c1']['grade']['status'],
                'majority_status': result['majority']['grade']['status'],
                'majority_selected': result['majority']['selected_candidate_index'],
                'majority_agreement': result['majority']['agreement'],
                'majority_effect_vs_c1': result['majority_effect_vs_c1'],
                'early_exit_status': result['early_exit']['grade']['status'],
                'early_exit_selected': result['early_exit']['selected_candidate_index'],
                'c3_omittable': result['early_exit']['c3_omittable'],
                'early_exit_calls_needed': result['early_exit']['calls_needed'],
            })


def write_validated_comparison_csv(path, results):
    """Write a policy comparison without changing the baseline comparison.csv schema."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        'id', 'baseline_selected', 'validated_selected', 'selection_changed',
        'selection_reason', 'validator_status', 'baseline_status', 'validated_status',
        'effect_vs_majority', 'accuracy_signals_by_candidate',
        'performance_signals_by_candidate', 'feasibility_signals_by_candidate',
    ]
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for result in results:
            validated = result['validated']
            validations = validated['candidate_validations']
            writer.writerow({
                'id': result['id'],
                'baseline_selected': result['majority']['selected_candidate_index'],
                'validated_selected': validated['selected_candidate_index'],
                'selection_changed': validated['selection_changed'],
                'selection_reason': validated['selection_reason'],
                'validator_status': validated['validator_status'],
                'baseline_status': result['majority']['grade']['status'],
                'validated_status': validated['grade']['status'],
                'effect_vs_majority': validated['effect_vs_majority'],
                'accuracy_signals_by_candidate': json.dumps({
                    f'C{row["candidate_index"]}': row['accuracy_signal_names']
                    for row in validations
                }, ensure_ascii=False, separators=(',', ':')),
                'performance_signals_by_candidate': json.dumps({
                    f'C{row["candidate_index"]}': row['performance_signal_names']
                    for row in validations
                }, ensure_ascii=False, separators=(',', ':')),
                'feasibility_signals_by_candidate': json.dumps({
                    f'C{row["candidate_index"]}': [
                        finding['signal'] for finding in row['feasibility_signals']
                    ] for row in validations
                }, ensure_ascii=False, separators=(',', ':')),
            })


def build_validated_report(scored):
    summary = scored['summary']
    majority = summary['majority']
    validated = summary['validated']
    effects = summary['validated_effect_vs_majority']
    changed = [row for row in scored['results'] if row['validated']['selection_changed']]
    regressions = [row for row in scored['results']
                   if row['validated']['effect_vs_majority'] == 'regressed']
    failures = [row for row in scored['results']
                if row['validated']['grade']['status'] != 'pass']
    lines = [
        '# A4 baseline / validated 선택 정책 비교', '',
        '동일한 저장 후보를 공유하며 후보 생성이나 SQL 실행을 다시 하지 않았다. '
        '검증과 선택은 answer-free 입력으로 먼저 고정했고, 공식 채점은 그 이후에 결합했다.', '',
        '## 결과', '',
        '| 정책 | pass | fail | selection_failed |',
        '|---|---:|---:|---:|',
        f'| baseline majority | {majority["pass"]} | {majority["fail"]} | '
        f'{majority["selection_failed"]} |',
        f'| validated | {validated["pass"]} | {validated["fail"]} | '
        f'{validated["selection_failed"]} |', '',
        f'- 선택 변경: {summary["validated_selection_changes"]}',
        f'- 개선: {effects["improved"]}',
        f'- 회귀: {effects["regressed"]}',
        f'- 변경 없음: {effects["unchanged"]}',
        f'- validator 오류 fallback: {summary["validator_error_fallbacks"]}', '',
        '## 변경 문항', '',
    ]
    if changed:
        for row in changed:
            policy = row['validated']
            lines.append(
                f'- `{row["id"]}`: C{row["majority"]["selected_candidate_index"]} → '
                f'C{policy["selected_candidate_index"]}; '
                f'{row["majority"]["grade"]["status"]} → {policy["grade"]["status"]}; '
                f'`{policy["selection_reason"]}`'
            )
    else:
        lines.append('- 없음')
    lines.extend(['', '## 회귀', ''])
    if regressions:
        lines.extend(f'- `{row["id"]}`' for row in regressions)
    else:
        lines.append('- 없음')
    lines.extend(['', '## validated 비통과 문항', ''])
    if failures:
        lines.extend(
            f'- `{row["id"]}`: {row["validated"]["grade"]["status"]}' for row in failures
        )
    else:
        lines.append('- 없음')
    lines.extend(['', 'v2 실행 가능성 신호는 기록만 했으며 이번 선택에는 사용하지 않았다.', ''])
    return '\n'.join(lines)


def run_command(args):
    wall_started = time.monotonic()
    assets = validate_assets(include_answers=False)
    selected = select_items(assets['inputs'], args.question_id, args.limit)
    run_dir = (ROOT / args.run_dir).resolve() if not args.run_dir.is_absolute() else args.run_dir
    records_path, metadata_path = run_dir / 'candidates.jsonl', run_dir / 'run.json'
    if records_path.exists() and records_path.stat().st_size and not args.resume:
        raise ValueError(f'{records_path}에 기록이 있습니다. 이어하려면 --resume을 지정하세요.')

    expected_metadata = {
        'experiment': 'A4-codex-v0.3-three-candidate',
        'candidate_count': CANDIDATE_COUNT,
        'model': args.model, 'reasoning_effort': args.reasoning_effort,
        'generation_timeout_seconds': args.generation_timeout,
        'sql_timeout_seconds': args.sql_timeout, 'max_rows': args.max_rows,
        'selected_question_ids': [item['id'] for item in selected],
        'model_inputs': str(MODEL_INPUTS), 'study_for_scoring_only': str(STUDY),
        'schema': str(SCHEMA), 'db': str(DATABASE), 'fingerprints': assets['hashes'],
        'temperature': None,
        'comparison_baseline': 'same_run_C1_not_historical_E0',
    }
    if args.generation_mode == 'early-exit':
        expected_metadata['generation_mode'] = 'early-exit'
    if metadata_path.exists():
        existing = read_json(metadata_path)
        if existing.get('generation_mode', 'full') != args.generation_mode:
            raise ValueError('--resume 설정 불일치: generation_mode')
        for key, value in expected_metadata.items():
            if existing.get(key) != value:
                raise ValueError(f'--resume 설정 불일치: {key}')

    if metadata_path.exists():
        metadata = read_json(metadata_path)
    else:
        metadata = dict(expected_metadata, created_at=now_iso(), provider='codex',
                        provider_metadata=None,
                        isolation='answer-free model input; fresh empty workdir; tools disabled')
        write_json_atomic(metadata_path, metadata)

    generator = CodexGenerator(args.model, args.reasoning_effort, timeout=args.generation_timeout)
    progress_path = run_dir / 'progress.json'
    previous_progress = read_json(progress_path) if progress_path.is_file() else {}
    wall_seconds_before = float(
        (previous_progress.get('execution_metrics') or {}).get('active_wall_seconds') or 0
    )
    try:
        provider_metadata = generator.preflight()
    except Exception as exc:
        event = {'type': 'run_error', 'recorded_at': now_iso(), 'stage': 'provider_preflight',
                 'status': 'generation_error', 'error_type': type(exc).__name__, 'error': str(exc)}
        append_jsonl(run_dir / 'events.jsonl', event)
        write_json_atomic(progress_path,
                          dict(progress_snapshot(
                              selected, load_records(records_path),
                              generation_mode=args.generation_mode,
                              active_wall_seconds=(wall_seconds_before
                                                   + time.monotonic() - wall_started)),
                               halted=True, halt_reason='provider_preflight'))
        raise GenerationStopped(
            'Codex 로그인/버전/프로세스 사전 확인 오류를 events.jsonl에 저장했습니다. '
            '--resume으로 다시 시도할 수 있습니다.'
        ) from exc
    old_version = (metadata.get('provider_metadata') or {}).get('cli_version')
    if old_version and old_version != provider_metadata.get('cli_version'):
        raise ValueError('Codex CLI 버전이 최초 실행과 달라 재개하지 않습니다.')
    metadata['provider_metadata'] = provider_metadata
    metadata['cli_version'] = provider_metadata.get('cli_version')
    write_json_atomic(metadata_path, metadata)
    records = generate_candidates(
        selected, generator, DATABASE, records_path, progress_path,
        args.sql_timeout, args.max_rows, run_id=metadata['created_at'],
        generation_mode=args.generation_mode, events_path=run_dir / 'events.jsonl',
        wall_started=wall_started, wall_seconds_before=wall_seconds_before,
    )
    if args.generation_mode == 'early-exit':
        final_progress = read_json(progress_path)
        metadata['execution_metrics'] = aggregate_execution_metrics(
            selected, records, args.generation_mode,
            (final_progress.get('execution_metrics') or {}).get('active_wall_seconds'),
        )
        metadata['generation_completed_at'] = now_iso()
        write_json_atomic(metadata_path, metadata)
    print('후보 생성 완료:', records_path)
    print('baseline 채점/비교표:',
          f'python scripts/run_a4_codex.py score --selection-policy baseline --run-dir "{args.run_dir}"')
    print('validated 채점/정책 비교:',
          f'python scripts/run_a4_codex.py score --selection-policy validated --run-dir "{args.run_dir}"')


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest='command', required=True)
    run = subparsers.add_parser(
        'run', help='정답 없는 입력으로 후보를 생성·실행·즉시 저장'
    )
    run.add_argument('--run-dir', type=Path, default=DEFAULT_RUN_DIR)
    run.add_argument('--model', default='gpt-6-luna')
    run.add_argument('--reasoning-effort', choices=['low', 'medium', 'high'], default='medium')
    run.add_argument('--question-id', action='append', help='실제 v0.3 문항 ID; 여러 번 지정 가능')
    run.add_argument('--limit', type=int, help='manifest 순서의 앞 N문항')
    run.add_argument('--resume', action='store_true')
    run.add_argument('--generation-mode', choices=GENERATION_MODES, default='full',
                     help='기본 full은 C1~C3 모두 호출; early-exit은 C1/C2 일치 시 C3 생략')
    run.add_argument('--generation-timeout', type=float, default=180.0)
    run.add_argument('--sql-timeout', type=float, default=10.0)
    run.add_argument('--max-rows', type=int, default=1000)
    score = subparsers.add_parser(
        'score', help='저장 후보를 baseline 또는 validated 정책으로 공식 채점'
    )
    score.add_argument('--run-dir', type=Path, default=DEFAULT_RUN_DIR)
    score.add_argument('--selection-policy', choices=SELECTION_POLICIES, default='baseline',
                       help='기본 baseline은 기존 출력 유지; validated는 별도 비교 파일 생성')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        if args.command == 'run':
            if args.limit is not None and args.limit < 1:
                raise ValueError('--limit은 1 이상이어야 합니다.')
            if args.generation_timeout <= 0 or args.sql_timeout <= 0 or args.max_rows < 1:
                raise ValueError('생성/SQL 제한은 양수여야 합니다.')
            run_command(args)
        else:
            run_dir = (ROOT / args.run_dir).resolve() if not args.run_dir.is_absolute() else args.run_dir
            scored = score_run(run_dir, selection_policy=args.selection_policy)
            print(json.dumps(scored['summary'], ensure_ascii=False, indent=2))
            if args.selection_policy == 'baseline':
                print('재채점 결과:', run_dir / 'scoring.json')
                print('비교표:', run_dir / 'comparison.csv')
            else:
                print('validated 재채점 결과:', run_dir / 'scoring-validated.json')
                print('정책 비교표:', run_dir / 'comparison-validated.csv')
                print('정책 보고서:', run_dir / 'selection-policy-report.md')
    except GenerationStopped as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f'오류: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
