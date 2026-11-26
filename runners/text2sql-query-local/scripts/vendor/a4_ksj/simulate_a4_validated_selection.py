"""Offline conservative candidate-selection simulation for stored A4 results.

Selection uses only the existing selected candidate and validator signal names.
Grades, execution status, and answer data are joined only after all 49 simulated
selections have been frozen. No model or SQL execution occurs.
"""

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUN_DIR = Path('experiments/results/a4-codex-v0.3-conditions-fixed-49q')
INPUT_NAMES = (
    'candidate-validation.csv',
    'validator-shadow-summary.json',
    'validator-shadow-report.md',
    'scoring.json',
    'candidates.jsonl',
)
OUTPUT_NAMES = (
    'selection-simulation.csv',
    'selection-simulation-summary.json',
    'selection-simulation-report.md',
)

ACCURACY_SIGNALS = frozenset({
    'UNKNOWN_COLUMN_OR_CTE_SCOPE',
    'REQUIRED_PREDICATE_MISSING',
    'REQUIRED_ENTITY_NOT_PROJECTED',
    'JOIN_ROW_PRESERVATION_RISK',
    'AGGREGATION_GRAIN_RISK',
    'OUTPUT_CONTRACT_RISK',
})
PERFORMANCE_SIGNALS = frozenset({'CORRELATED_SUBQUERY_RISK'})
EXPECTED_CANDIDATES = (1, 2, 3)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def read_jsonl(path):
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


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def input_hashes(paths):
    return {path.name: {'sha256': sha256(path), 'bytes': path.stat().st_size} for path in paths}


def load_validation_csv(path):
    required = {
        'question_id', 'candidate_index', 'execution_status', 'evaluation_status',
        'current_majority_selected', 'signals',
    }
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError('candidate-validation.csv 필드 누락: ' + ', '.join(sorted(missing)))
        rows = []
        for line_number, row in enumerate(reader, 2):
            try:
                candidate_index = int(row['candidate_index'])
                parsed_signals = json.loads(row['signals'])
            except (ValueError, json.JSONDecodeError) as exc:
                raise ValueError(f'candidate-validation.csv {line_number}행 파싱 오류') from exc
            if not isinstance(parsed_signals, list):
                raise ValueError(f'candidate-validation.csv {line_number}행 signals가 배열이 아닙니다.')
            names = []
            for item in parsed_signals:
                if not isinstance(item, dict) or not isinstance(item.get('signal'), str):
                    raise ValueError(f'candidate-validation.csv {line_number}행 signal 구조 오류')
                names.append(item['signal'])
            rows.append({
                'question_id': row['question_id'],
                'candidate_index': candidate_index,
                'signal_names': sorted(set(names)),
                # These are retained only for preflight/post-hoc consistency checks.
                'csv_execution_status': row['execution_status'],
                'csv_evaluation_status': row['evaluation_status'],
                'csv_current_selected': row['current_majority_selected'].strip().lower() == 'true',
            })
    return rows


def scoring_maps(scoring):
    results = scoring.get('results')
    if not isinstance(results, list):
        raise ValueError('scoring.json results가 배열이 아닙니다.')
    by_id = {}
    selections = {}
    for result in results:
        question_id = result.get('id')
        if not question_id or question_id in by_id:
            raise ValueError('scoring.json 문항 ID가 비어 있거나 중복입니다.')
        grades = result.get('candidate_grades')
        if not isinstance(grades, dict) or set(grades) != {'C1', 'C2', 'C3'}:
            raise ValueError(f'{question_id}: candidate_grades C1/C2/C3 구조가 아닙니다.')
        majority = result.get('majority')
        if not isinstance(majority, dict) or 'selected_candidate_index' not in majority:
            raise ValueError(f'{question_id}: majority.selected_candidate_index가 없습니다.')
        selected = majority['selected_candidate_index']
        if selected is not None and selected not in EXPECTED_CANDIDATES:
            raise ValueError(f'{question_id}: 기존 선택 후보 번호가 유효하지 않습니다.')
        by_id[question_id] = result
        selections[question_id] = selected
    return by_id, selections


def preflight(validation_rows, candidates, scoring, validator_summary, validator_report_text):
    if len(validation_rows) != 147:
        raise ValueError(f'candidate-validation.csv가 147행이 아닙니다: {len(validation_rows)}')
    if len(candidates) != 147:
        raise ValueError(f'candidates.jsonl이 147행이 아닙니다: {len(candidates)}')
    if not validator_report_text.strip():
        raise ValueError('validator-shadow-report.md가 비어 있습니다.')
    if validator_summary.get('candidate_count') != 147 or validator_summary.get('question_count') != 49:
        raise ValueError('validator-shadow-summary.json의 147후보/49문항 집계가 다릅니다.')

    validation_keys = [(row['question_id'], row['candidate_index']) for row in validation_rows]
    candidate_keys = [(row.get('question_id'), row.get('candidate_index')) for row in candidates]
    if len(set(validation_keys)) != len(validation_keys):
        raise ValueError('candidate-validation.csv 연결 키가 중복됩니다.')
    if len(set(candidate_keys)) != len(candidate_keys):
        raise ValueError('candidates.jsonl 연결 키가 중복됩니다.')
    if set(validation_keys) != set(candidate_keys):
        raise ValueError('candidate-validation.csv와 candidates.jsonl 연결 키 집합이 다릅니다.')

    scored_by_id, selections = scoring_maps(scoring)
    validation_ids = {question_id for question_id, _ in validation_keys}
    if validation_ids != set(scored_by_id) or len(validation_ids) != 49:
        raise ValueError('후보 검증과 scoring.json 문항 ID 집합이 다릅니다.')
    grouped = defaultdict(list)
    candidate_by_key = {(row['question_id'], row['candidate_index']): row for row in candidates}
    for row in validation_rows:
        grouped[row['question_id']].append(row['candidate_index'])
        key = (row['question_id'], row['candidate_index'])
        source = candidate_by_key[key]
        grade = scored_by_id[row['question_id']]['candidate_grades'][f'C{row["candidate_index"]}']['status']
        if row['csv_execution_status'] != source.get('status'):
            raise ValueError(f'{row["question_id"]} C{row["candidate_index"]}: 실행 상태 연결 불일치')
        if row['csv_evaluation_status'] != grade:
            raise ValueError(f'{row["question_id"]} C{row["candidate_index"]}: 채점 연결 불일치')
        expected_selected = selections[row['question_id']] == row['candidate_index']
        if row['csv_current_selected'] != expected_selected:
            raise ValueError(f'{row["question_id"]} C{row["candidate_index"]}: 기존 선택 연결 불일치')
    for question_id, indices in grouped.items():
        if tuple(sorted(indices)) != EXPECTED_CANDIDATES:
            raise ValueError(f'{question_id}: C1/C2/C3가 정확히 하나씩 있지 않습니다.')
    return scored_by_id, selections


def policy_records(validation_rows):
    """Drop grades/execution metadata before the selection phase."""
    return [
        {
            'question_id': row['question_id'],
            'candidate_index': row['candidate_index'],
            'accuracy_signals': sorted(ACCURACY_SIGNALS.intersection(row['signal_names'])),
            'performance_signals': sorted(PERFORMANCE_SIGNALS.intersection(row['signal_names'])),
        }
        for row in validation_rows
    ]


def simulate_selection(existing_selections, candidates):
    """Freeze conservative choices without grades, execution status, or answers."""
    by_question = defaultdict(list)
    for candidate in candidates:
        by_question[candidate['question_id']].append(candidate)
    if set(by_question) != set(existing_selections):
        raise ValueError('기존 선택과 정책 후보의 문항 집합이 다릅니다.')

    decisions = []
    for question_id in existing_selections:
        rows = sorted(by_question[question_id], key=lambda row: row['candidate_index'])
        if tuple(row['candidate_index'] for row in rows) != EXPECTED_CANDIDATES:
            raise ValueError(f'{question_id}: 정책 입력 C1/C2/C3 구조 오류')
        by_index = {row['candidate_index']: row for row in rows}
        existing = existing_selections[question_id]
        simulated = existing
        changed = False
        if existing is None:
            reason = 'NO_EXISTING_SELECTION'
            signal_free_alternatives = []
            current_accuracy_signals = []
        else:
            current_accuracy_signals = by_index[existing]['accuracy_signals']
            signal_free_alternatives = [
                row['candidate_index'] for row in rows
                if row['candidate_index'] != existing and not row['accuracy_signals']
            ]
            if not current_accuracy_signals:
                reason = 'CURRENT_SELECTION_HAS_NO_ACCURACY_SIGNAL'
            elif len(signal_free_alternatives) == 1:
                simulated = signal_free_alternatives[0]
                changed = True
                reason = 'EXACTLY_ONE_SIGNAL_FREE_ALTERNATIVE'
            elif len(signal_free_alternatives) > 1:
                reason = 'MULTIPLE_SIGNAL_FREE_ALTERNATIVES'
            else:
                reason = 'NO_SIGNAL_FREE_ALTERNATIVE'
        decisions.append({
            'question_id': question_id,
            'existing_selected_candidate_index': existing,
            'simulated_selected_candidate_index': simulated,
            'selection_changed': changed,
            'selection_reason': reason,
            'current_accuracy_signals': current_accuracy_signals,
            'signal_free_alternative_indices': signal_free_alternatives,
            'candidate_accuracy_signals': {
                f'C{row["candidate_index"]}': row['accuracy_signals'] for row in rows
            },
            'candidate_performance_signals': {
                f'C{row["candidate_index"]}': row['performance_signals'] for row in rows
            },
        })
    return decisions


def selected_grade(scored_result, candidate_index):
    if candidate_index is None:
        return 'selection_failed'
    return scored_result['candidate_grades'][f'C{candidate_index}']['status']


def attach_evaluation(decisions, scored_by_id, candidate_by_key):
    """Post-hoc only: attach grades/status after every simulated choice is frozen."""
    for decision in decisions:
        question_id = decision['question_id']
        existing = decision['existing_selected_candidate_index']
        simulated = decision['simulated_selected_candidate_index']
        scored = scored_by_id[question_id]
        existing_grade = selected_grade(scored, existing)
        simulated_grade = selected_grade(scored, simulated)
        if existing_grade != scored['majority']['grade']['status']:
            raise ValueError(f'{question_id}: 기존 majority grade와 후보 grade 연결이 다릅니다.')
        decision['existing_evaluation'] = existing_grade
        decision['simulated_evaluation'] = simulated_grade
        decision['existing_execution_status'] = (
            candidate_by_key[(question_id, existing)].get('status') if existing is not None else None
        )
        decision['simulated_execution_status'] = (
            candidate_by_key[(question_id, simulated)].get('status') if simulated is not None else None
        )
        decision['effect'] = (
            'improved' if existing_grade != 'pass' and simulated_grade == 'pass'
            else 'regressed' if existing_grade == 'pass' and simulated_grade != 'pass'
            else 'unchanged'
        )
        decision['transition'] = f'{existing_grade}_to_{simulated_grade}'
    return decisions


def status_counts(decisions, field):
    return {status: sum(row[field] == status for row in decisions)
            for status in ('pass', 'fail', 'candidate_failed', 'selection_failed')}


def percentage(count, total):
    return round(100.0 * count / total, 6) if total else None


def build_summary(decisions, validator_summary, focus_ids):
    total = len(decisions)
    existing = status_counts(decisions, 'existing_evaluation')
    simulated = status_counts(decisions, 'simulated_evaluation')
    changed = [row for row in decisions if row['selection_changed']]
    improvements = [row for row in decisions if row['effect'] == 'improved']
    regressions = [row for row in decisions if row['effect'] == 'regressed']
    correctness_false_positive_pass = [
        row for row in decisions
        if row['existing_evaluation'] == 'pass' and row['current_accuracy_signals']
    ]
    selected_performance_only = [
        row for row in decisions
        if not row['current_accuracy_signals']
        and row['existing_selected_candidate_index'] is not None
        and row['candidate_performance_signals'].get(
            f'C{row["existing_selected_candidate_index"]}', [])
    ]
    common_signal_hold = [
        row for row in decisions if row['selection_reason'] == 'NO_SIGNAL_FREE_ALTERNATIVE'
    ]
    focus_set = set(focus_ids)
    focus_details = [row for row in decisions if row['question_id'] in focus_set]
    return {
        'analysis': 'offline conservative selection simulation using validator signal names only',
        'selection_inputs': ['existing_selected_candidate_index', 'candidate_accuracy_signals',
                             'candidate_performance_signals'],
        'selection_excluded_inputs': ['candidate_grade', 'pass_fail', 'evaluation_status',
                                      'execution_status', 'gold_sql', 'answer'],
        'policy': {
            'accuracy_signals': sorted(ACCURACY_SIGNALS),
            'performance_signals_excluded_from_score': sorted(PERFORMANCE_SIGNALS),
            'change_rule': ('change only when current has an accuracy signal and exactly one '
                            'other candidate has no accuracy signal'),
            'tie_or_unknown': 'keep existing selection',
        },
        'question_count': total,
        'existing': {
            'status_counts': existing,
            'accuracy_percent': percentage(existing['pass'], total),
        },
        'simulated': {
            'status_counts': simulated,
            'accuracy_percent': percentage(simulated['pass'], total),
        },
        'accuracy_change': {
            'pass_count_delta': simulated['pass'] - existing['pass'],
            'percentage_point_delta': round(
                percentage(simulated['pass'], total) - percentage(existing['pass'], total), 6),
        },
        'selection_changed_count': len(changed),
        'changed_questions': [
            {
                'question_id': row['question_id'],
                'from_candidate': row['existing_selected_candidate_index'],
                'to_candidate': row['simulated_selected_candidate_index'],
                'existing_evaluation': row['existing_evaluation'],
                'simulated_evaluation': row['simulated_evaluation'],
                'effect': row['effect'],
            }
            for row in changed
        ],
        'effect_counts': {
            'improved': len(improvements),
            'regressed': len(regressions),
            'unchanged': total - len(improvements) - len(regressions),
        },
        'improved_question_ids': [row['question_id'] for row in improvements],
        'regressed_question_ids': [row['question_id'] for row in regressions],
        'transition_counts': dict(sorted(Counter(row['transition'] for row in decisions).items())),
        'selection_reason_counts': dict(sorted(Counter(
            row['selection_reason'] for row in decisions).items())),
        'correctness_false_positive_on_current_pass': [
            {
                'question_id': row['question_id'],
                'candidate_index': row['existing_selected_candidate_index'],
                'signals': row['current_accuracy_signals'],
                'selection_reason': row['selection_reason'],
                'changed': row['selection_changed'],
            }
            for row in correctness_false_positive_pass
        ],
        'selected_performance_warning_only': [
            {
                'question_id': row['question_id'],
                'candidate_index': row['existing_selected_candidate_index'],
                'signals': row['candidate_performance_signals'][
                    f'C{row["existing_selected_candidate_index"]}'],
                'changed': row['selection_changed'],
            }
            for row in selected_performance_only
        ],
        'common_accuracy_signal_no_alternative': [
            {
                'question_id': row['question_id'],
                'candidate_accuracy_signals': row['candidate_accuracy_signals'],
            }
            for row in common_signal_hold
        ],
        'changed_to_candidate_failed_count': sum(
            row['selection_changed'] and row['simulated_evaluation'] == 'candidate_failed'
            for row in decisions
        ),
        'focus_question_ids': list(focus_ids),
        'focus_details': focus_details,
        'validator_shadow_reference': {
            'candidate_count': validator_summary.get('candidate_count'),
            'questions_with_candidate_rank_could_change': len(
                validator_summary.get('candidate_rank_could_change') or []),
        },
    }


def json_cell(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def write_csv(path, decisions):
    fields = [
        'question_id', 'existing_selected_candidate_index',
        'simulated_selected_candidate_index', 'selection_changed', 'selection_reason',
        'current_accuracy_signals', 'signal_free_alternative_indices',
        'candidate_accuracy_signals', 'candidate_performance_signals',
        'existing_execution_status', 'simulated_execution_status',
        'existing_evaluation', 'simulated_evaluation', 'effect', 'transition',
    ]
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for decision in decisions:
            row = dict(decision)
            for field in ('current_accuracy_signals', 'signal_free_alternative_indices',
                          'candidate_accuracy_signals', 'candidate_performance_signals'):
                row[field] = json_cell(row[field])
            writer.writerow({field: row.get(field) for field in fields})


def display_candidate(index):
    return f'C{index}' if index is not None else '선택 없음'


def report_lines_for_questions(rows):
    if not rows:
        return ['없음']
    return [
        (f'- `{row["question_id"]}`: {display_candidate(row["existing_selected_candidate_index"])} '
         f'→ {display_candidate(row["simulated_selected_candidate_index"])}; '
         f'{row["existing_evaluation"]} → {row["simulated_evaluation"]}; '
         f'`{row["selection_reason"]}`')
        for row in rows
    ]


def build_report(summary):
    existing = summary['existing']
    simulated = summary['simulated']
    lines = [
        '# A4 검증 신호 기반 conservative 선택 시뮬레이션', '',
        '기존 147개 후보와 shadow 검증 신호만 사용한 오프라인 시뮬레이션이다. '
        '모델 호출과 SQL 실행은 하지 않았고 기존 선택·라우팅·검증 파일을 변경하지 않았다.', '',
        '49문항의 가상 선택을 먼저 확정한 뒤에만 `scoring.json`의 후보 채점을 결합했다. '
        '`CORRELATED_SUBQUERY_RISK`는 성능 경고로만 보존하고 선택에 사용하지 않았다.', '',
        '## 사전 점검', '',
        f'- 후보 연결 키: `{summary["preflight"]["candidate_key"]}`',
        f'- `candidate-validation.csv`: {summary["preflight"]["validation_rows"]}행, '
        f'고유 키 {summary["preflight"]["unique_validation_keys"]}개',
        f'- `candidates.jsonl`: {summary["preflight"]["candidate_rows"]}행, '
        f'고유 키 {summary["preflight"]["unique_candidate_keys"]}개',
        f'- `scoring.json`: {summary["preflight"]["scoring_questions"]}문항; '
        f'선택 필드 `{summary["preflight"]["selection_field"]}`; '
        f'채점 필드 `{summary["preflight"]["grade_field"]}`',
        f'- 문항별 후보 구조: {summary["preflight"]["candidates_per_question"]}',
        f'- 연결 누락/중복: {summary["preflight"]["link_errors"]}건', '',
        '## 결과', '',
        '| 방식 | pass | fail | candidate_failed | selection_failed | 정답률 |',
        '|---|---:|---:|---:|---:|---:|',
        (f'| 기존 3후보 선택 | {existing["status_counts"]["pass"]} | '
         f'{existing["status_counts"]["fail"]} | {existing["status_counts"]["candidate_failed"]} | '
         f'{existing["status_counts"]["selection_failed"]} | {existing["accuracy_percent"]:.2f}% |'),
        (f'| conservative simulation | {simulated["status_counts"]["pass"]} | '
         f'{simulated["status_counts"]["fail"]} | {simulated["status_counts"]["candidate_failed"]} | '
         f'{simulated["status_counts"]["selection_failed"]} | {simulated["accuracy_percent"]:.2f}% |'),
        '',
        f'- pass 변화: {summary["accuracy_change"]["pass_count_delta"]:+d}',
        f'- 정답률 변화: {summary["accuracy_change"]["percentage_point_delta"]:+.2f}%p',
        f'- 개선: {summary["effect_counts"]["improved"]}',
        f'- 회귀: {summary["effect_counts"]["regressed"]}',
        f'- 변경 없음: {summary["effect_counts"]["unchanged"]}', '',
        '전이:', '',
    ]
    for transition, count in summary['transition_counts'].items():
        lines.append(f'- `{transition}`: {count}')
    lines.extend(['', '## 변경된 문항', ''])
    changed_ids = {row['question_id'] for row in summary['changed_questions']}
    lines.extend(report_lines_for_questions(
        [row for row in summary['focus_details'] if row['question_id'] in changed_ids]
    ))
    # Include changed questions outside focus, if any.
    focus_ids = set(summary['focus_question_ids'])
    for row in summary['changed_questions']:
        if row['question_id'] not in focus_ids:
            lines.append(
                f'- `{row["question_id"]}`: C{row["from_candidate"]} → C{row["to_candidate"]}; '
                f'{row["existing_evaluation"]} → {row["simulated_evaluation"]}'
            )

    lines.extend(['', '## 주요 문항 확인', '',
                  '| 문항 | C1 정확성/성능 신호 | C2 정확성/성능 신호 | C3 정확성/성능 신호 | 기존→가상 | 이유 | 사후 채점 |',
                  '|---|---|---|---|---|---|---|'])
    for row in summary['focus_details']:
        def candidate_signals(index):
            accuracy = row['candidate_accuracy_signals'][f'C{index}']
            performance = row['candidate_performance_signals'][f'C{index}']
            return ('정확성: ' + (', '.join(accuracy) or '없음') + '<br>성능: '
                    + (', '.join(performance) or '없음'))
        lines.append(
            f'| `{row["question_id"]}` | {candidate_signals(1)} | {candidate_signals(2)} | '
            f'{candidate_signals(3)} | {display_candidate(row["existing_selected_candidate_index"])} '
            f'→ {display_candidate(row["simulated_selected_candidate_index"])} | '
            f'`{row["selection_reason"]}` | {row["existing_evaluation"]} '
            f'→ {row["simulated_evaluation"]} |'
        )

    lines.extend(['', '## 선택하지 못한 공통 오류', ''])
    common = summary['common_accuracy_signal_no_alternative']
    if common:
        for item in common:
            formatted = '; '.join(
                f'{candidate}={",".join(signals) or "없음"}'
                for candidate, signals in item['candidate_accuracy_signals'].items()
            )
            lines.append(f'- `{item["question_id"]}`: {formatted}')
    else:
        lines.append('없음')

    lines.extend(['', '## False positive와 성능 경고 영향', '',
                  f'- 기존 정답 선택에 정확성 신호가 붙은 문항: '
                  f'{len(summary["correctness_false_positive_on_current_pass"])}',
                  f'- 기존 선택에 성능 경고만 붙은 문항: '
                  f'{len(summary["selected_performance_warning_only"])}',
                  f'- 변경 후 candidate_failed가 된 문항: '
                  f'{summary["changed_to_candidate_failed_count"]}', ''])
    for item in summary['correctness_false_positive_on_current_pass']:
        lines.append(
            f'- 정확성 false positive `{item["question_id"]}` C{item["candidate_index"]}: '
            f'{", ".join(item["signals"])}; `{item["selection_reason"]}`로 '
            f'{"변경" if item["changed"] else "유지"}'
        )
    lines.extend(['', '성능 경고는 선택에 사용하지 않았으므로 이 신호만으로 변경된 문항은 없다.', '',
                  '## 해석과 한계', '',
                  '- 이번 결과는 49문항 1회 저장 실행의 사후 시뮬레이션이며 실제 정책 성능을 확정하지 않는다.',
                  '- 정책은 후보 실행 상태도 사용하지 않았다. 신호가 놓친 timeout/SQL error 후보가 유일한 무신호 대안이면 선택할 수 있는 구조적 위험이 있다. 이번 저장 기록에서는 변경 후 candidate_failed가 된 문항은 없었다.',
                  '- 모든 후보가 같은 정확성 신호를 가진 경우에는 합의 오답을 경고할 수 있지만 올바른 후보를 선택할 수 없다.',
                  '- 정확성 신호의 false positive가 유일한 무신호 대안과 결합하면 정답을 회귀시킬 수 있다. 이번에는 보수적 다중 대안 유지 규칙이 확인된 false positive의 변경을 막았다.',
                  '- 실제 선택 로직 도입 전 독립 반복 실행과 별도 문항 집합에서 개선·회귀·candidate_failed 전환을 재검증해야 한다.', ''])
    return '\n'.join(lines)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', type=Path, default=DEFAULT_RUN_DIR)
    parser.add_argument('--focus-id', action='append', default=[],
                        help='보고서에서 상세 표시할 문항 ID; 정책에는 사용하지 않음')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    run_dir = (ROOT / args.run_dir).resolve() if not args.run_dir.is_absolute() else args.run_dir
    paths = {name: run_dir / name for name in INPUT_NAMES}
    try:
        missing = [str(path) for path in paths.values() if not path.is_file()]
        if missing:
            raise ValueError('입력 파일이 없습니다: ' + ', '.join(missing))
        before = input_hashes(list(paths.values()))
        validation_rows = load_validation_csv(paths['candidate-validation.csv'])
        candidates = read_jsonl(paths['candidates.jsonl'])
        scoring = read_json(paths['scoring.json'])
        validator_summary = read_json(paths['validator-shadow-summary.json'])
        validator_report = paths['validator-shadow-report.md'].read_text(encoding='utf-8')
        scored_by_id, existing_selections = preflight(
            validation_rows, candidates, scoring, validator_summary, validator_report
        )
        unknown_focus = [question_id for question_id in args.focus_id
                         if question_id not in existing_selections]
        if unknown_focus:
            raise ValueError('없는 --focus-id: ' + ', '.join(unknown_focus))

        # Phase 1: freeze all choices from selections + signal names only.
        decisions = simulate_selection(existing_selections, policy_records(validation_rows))
        frozen = json.dumps(decisions, ensure_ascii=False, sort_keys=True)

        # Phase 2: attach stored grades and execution status after choices are frozen.
        candidate_by_key = {(row['question_id'], row['candidate_index']): row for row in candidates}
        attach_evaluation(decisions, scored_by_id, candidate_by_key)
        if json.dumps([{key: value for key, value in row.items()
                        if key not in ('existing_evaluation', 'simulated_evaluation',
                                       'existing_execution_status', 'simulated_execution_status',
                                       'effect', 'transition')}
                       for row in decisions], ensure_ascii=False, sort_keys=True) != frozen:
            raise ValueError('사후 평가 단계가 고정된 선택을 변경했습니다.')

        summary = build_summary(decisions, validator_summary, args.focus_id)
        summary['preflight'] = {
            'candidate_key': '(question_id, candidate_index)',
            'validation_rows': len(validation_rows),
            'unique_validation_keys': len({
                (row['question_id'], row['candidate_index']) for row in validation_rows
            }),
            'candidate_rows': len(candidates),
            'unique_candidate_keys': len({
                (row['question_id'], row['candidate_index']) for row in candidates
            }),
            'scoring_questions': len(scored_by_id),
            'selection_field': 'results[].majority.selected_candidate_index',
            'grade_field': 'results[].candidate_grades.C1|C2|C3.status',
            'candidates_per_question': 'C1/C2/C3 각각 정확히 1개',
            'link_errors': 0,
        }
        write_csv(run_dir / OUTPUT_NAMES[0], decisions)
        (run_dir / OUTPUT_NAMES[2]).write_text(build_report(summary), encoding='utf-8')
        after = input_hashes(list(paths.values()))
        summary['input_integrity'] = {
            'before': before,
            'after': after,
            'unchanged': before == after,
        }
        if before != after:
            raise ValueError('시뮬레이션 중 기존 입력 파일 해시가 변경됐습니다.')
        (run_dir / OUTPUT_NAMES[1]).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8'
        )
        print(json.dumps({
            'existing': summary['existing'],
            'simulated': summary['simulated'],
            'accuracy_change': summary['accuracy_change'],
            'changed_questions': summary['changed_questions'],
        }, ensure_ascii=False, indent=2))
        for name in OUTPUT_NAMES:
            print(run_dir / name)
    except (OSError, ValueError) as exc:
        print(f'오류: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
