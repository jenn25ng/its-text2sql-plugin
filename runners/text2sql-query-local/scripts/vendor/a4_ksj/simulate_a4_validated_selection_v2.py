"""Offline A4 conservative-v2 simulation with static SQL executability guards.

Phase 1 uses only existing selection, validator signal names, candidate SQL, and
schema. Execution status and grades are attached only after all choices are frozen.
No candidate SQL is executed.
"""

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import analyze_a4_candidate_validation as validator
import simulate_a4_validated_selection as v1


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUN_DIR = v1.DEFAULT_RUN_DIR
SCHEMA_PATH = Path('evals/combined/schema.snapshot.json')
INPUT_NAMES = (
    'candidate-validation.csv',
    'validator-shadow-summary.json',
    'validator-shadow-report.md',
    'selection-simulation.csv',
    'selection-simulation-summary.json',
    'selection-simulation-report.md',
    'scoring.json',
    'candidates.jsonl',
)
OUTPUT_NAMES = (
    'selection-simulation-v2.csv',
    'selection-simulation-v2-summary.json',
    'selection-simulation-v2-report.md',
)

BLOCKING_SIGNALS = frozenset({
    'EMPTY_SQL',
    'UNTERMINATED_SQL_LITERAL_OR_COMMENT',
    'UNBALANCED_SQL_STRUCTURE',
    'MULTIPLE_SQL_STATEMENTS',
    'NON_SELECT_STATEMENT',
    'MISSING_TOP_LEVEL_SELECT',
    'AMBIGUOUS_UNQUALIFIED_COLUMN',
    'NESTED_AGGREGATE_MISUSE',
    'UNSUPPORTED_DERIVED_TABLE_COLUMN_ALIAS',
    'UNKNOWN_COLUMN_OR_CTE_SCOPE',
})
NEW_V2_SIGNALS = BLOCKING_SIGNALS - {'UNKNOWN_COLUMN_OR_CTE_SCOPE'}
AGGREGATE_FUNCTIONS = frozenset({'sum', 'avg', 'count', 'min', 'max', 'group_concat',
                                 'total', 'json_group_array', 'json_group_object'})


def feasibility_signal(name, evidence):
    return {
        'signal': name,
        'severity': 'blocking',
        'evidence': evidence,
        'detected_without_gold': True,
    }


def lexical_balance(sql):
    """Return lexical errors without executing or asking SQLite to parse SQL."""
    stack = []
    index = 0
    mode = None
    while index < len(sql):
        char = sql[index]
        nxt = sql[index + 1] if index + 1 < len(sql) else ''
        if mode == 'line_comment':
            if char in '\r\n':
                mode = None
        elif mode == 'block_comment':
            if char == '*' and nxt == '/':
                mode = None
                index += 1
        elif mode == 'single':
            if char == "'":
                if nxt == "'":
                    index += 1
                else:
                    mode = None
        elif mode == 'double':
            if char == '"':
                if nxt == '"':
                    index += 1
                else:
                    mode = None
        elif mode == 'backtick':
            if char == '`':
                mode = None
        elif mode == 'bracket':
            if char == ']':
                mode = None
        else:
            if char == '-' and nxt == '-':
                mode = 'line_comment'
                index += 1
            elif char == '/' and nxt == '*':
                mode = 'block_comment'
                index += 1
            elif char == "'":
                mode = 'single'
            elif char == '"':
                mode = 'double'
            elif char == '`':
                mode = 'backtick'
            elif char == '[':
                mode = 'bracket'
            elif char == '(':
                stack.append(index)
            elif char == ')':
                if not stack:
                    return ['닫는 괄호가 여는 괄호보다 많음'], None
                stack.pop()
        index += 1
    errors = []
    if mode in ('block_comment', 'single', 'double', 'backtick', 'bracket'):
        errors.append(f'종료되지 않은 lexical construct: {mode}')
    if stack:
        errors.append(f'닫히지 않은 여는 괄호 {len(stack)}개')
    return errors, mode


def statement_slices(tokens):
    parts, start, depth = [], 0, 0
    for index, token in enumerate(tokens):
        if token.text == '(':
            depth += 1
        elif token.text == ')':
            depth -= 1
        elif token.text == ';' and depth == 0:
            if tokens[start:index]:
                parts.append(tokens[start:index])
            start = index + 1
    if tokens[start:]:
        parts.append(tokens[start:])
    return parts


def nested_aggregate_evidence(tokens):
    evidence = []
    for index in range(len(tokens) - 1):
        if tokens[index].lower not in AGGREGATE_FUNCTIONS or tokens[index + 1].text != '(':
            continue
        close = validator.matching_paren(tokens, index + 1)
        if close is None:
            continue
        # SQLite permits an aggregate result to be consumed by an outer window
        # aggregate, for example SUM(MAX(x)) OVER (). Do not block that form.
        following = close + 1
        outer_is_window = following < len(tokens) and tokens[following].lower == 'over'
        if (following + 1 < len(tokens) and tokens[following].lower == 'filter'
                and tokens[following + 1].text == '('):
            filter_close = validator.matching_paren(tokens, following + 1)
            outer_is_window = (
                filter_close is not None and filter_close + 1 < len(tokens)
                and tokens[filter_close + 1].lower == 'over'
            )
        if outer_is_window:
            continue
        body = tokens[index + 2:close]
        if any(token.lower == 'select' for token in body):
            continue  # Aggregate in a scalar subquery is a separate query scope.
        for inner in range(len(body) - 1):
            if body[inner].lower in AGGREGATE_FUNCTIONS and body[inner + 1].text == '(':
                evidence.append(f'{tokens[index].text} 내부에 {body[inner].text} 집계 호출')
    return sorted(set(evidence))


def top_level_sources(tokens):
    sources = []
    depth = 0
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.text == '(':
            depth += 1
        elif token.text == ')':
            depth -= 1
        elif depth == 0 and token.lower in ('from', 'join'):
            pos = index + 1
            if pos < len(tokens) and tokens[pos].kind == 'ident':
                source = tokens[pos].lower
                alias = source
                pos += 1
                if pos < len(tokens) and tokens[pos].lower == 'as':
                    pos += 1
                    if pos < len(tokens) and tokens[pos].kind == 'ident':
                        alias = tokens[pos].lower
                elif (pos < len(tokens) and tokens[pos].kind == 'ident'
                      and tokens[pos].lower not in validator.KEYWORDS):
                    alias = tokens[pos].lower
                sources.append((source, alias))
        index += 1
    return sources


def expression_unqualified_identifiers(expression, sql=None):
    part = list(expression)
    depth = 0
    as_index = None
    for index, token in enumerate(part):
        if token.text == '(':
            depth += 1
        elif token.text == ')':
            depth -= 1
        elif depth == 0 and token.lower == 'as':
            as_index = index
    if as_index is not None:
        part = part[:as_index]
    identifiers = set()
    for index, token in enumerate(part):
        if token.kind != 'ident' or token.lower in validator.KEYWORDS:
            continue
        # The shared validator tokenizer represents both quoted identifiers and
        # SQL string literals as ``ident``. Single-quoted tokens are values and
        # must never participate in name-resolution ambiguity checks.
        if sql is not None and token.start < len(sql) and sql[token.start] == "'":
            continue
        previous = part[index - 1].text if index else None
        following = part[index + 1].text if index + 1 < len(part) else None
        if previous == '.' or following == '.' or following == '(':
            continue
        identifiers.add(token.lower)
    return identifiers


def ambiguous_unqualified_evidence(tokens, schema, sql=None):
    ctes, _, main_start = validator.extract_ctes(tokens)
    main = tokens[main_start:]
    sources = top_level_sources(main)
    if len(sources) < 2:
        return []
    table_columns = {name.lower(): {column.lower() for column in columns}
                     for name, columns in schema.get('tables', {}).items()}
    source_columns = []
    for source, alias in sources:
        columns = table_columns.get(source, ctes.get(source))
        if columns is not None:
            source_columns.append((source, alias, set(columns)))
    if len(source_columns) < 2:
        return []
    using_columns = set()
    for index, token in enumerate(main[:-1]):
        if token.lower == 'using' and main[index + 1].text == '(':
            close = validator.matching_paren(main, index + 1)
            if close is not None:
                using_columns.update(t.lower for t in main[index + 2:close] if t.kind == 'ident')
    _, expressions = validator.projection_columns(main)
    ambiguous = []
    for expression in expressions:
        for column in expression_unqualified_identifiers(expression, sql):
            owners = [alias for _, alias, columns in source_columns if column in columns]
            if len(owners) > 1 and column not in using_columns:
                ambiguous.append(f'{column} (sources: {", ".join(owners)})')
    return sorted(set(ambiguous))


def derived_table_alias_evidence(tokens):
    evidence = []
    for index, token in enumerate(tokens[:-1]):
        if token.lower not in ('from', 'join') or tokens[index + 1].text != '(':
            continue
        close = validator.matching_paren(tokens, index + 1)
        if close is None:
            continue
        pos = close + 1
        if pos < len(tokens) and tokens[pos].lower == 'as':
            pos += 1
        if pos < len(tokens) and tokens[pos].kind == 'ident':
            alias = tokens[pos].text
            pos += 1
            if pos < len(tokens) and tokens[pos].text == '(':
                evidence.append(f'derived table alias {alias} 뒤 열 별칭 목록')
    return evidence


def check_sql_feasibility(sql, validator_signal_names, schema):
    """Static-only blocking checks. No grades, status, errors, or SQL execution."""
    findings = []
    unverified = []
    if not isinstance(sql, str) or not sql.strip():
        return {
            'signals': [feasibility_signal('EMPTY_SQL', '추출된 SQL이 비어 있음')],
            'unverified': [],
        }

    lexical_errors, _ = lexical_balance(sql)
    for error in lexical_errors:
        name = ('UNTERMINATED_SQL_LITERAL_OR_COMMENT' if 'lexical' in error
                else 'UNBALANCED_SQL_STRUCTURE')
        findings.append(feasibility_signal(name, error))
    tokens = validator.tokenize(sql)
    statements = statement_slices(tokens)
    if len(statements) > 1:
        findings.append(feasibility_signal(
            'MULTIPLE_SQL_STATEMENTS', f'최상위 SQL 문장 {len(statements)}개'
        ))
    statement = statements[0] if statements else []
    if statement:
        first = statement[0].lower
        if first not in ('select', 'with'):
            findings.append(feasibility_signal(
                'NON_SELECT_STATEMENT', f'첫 SQL keyword가 {statement[0].text}'
            ))
        elif first == 'with':
            _, _, main_start = validator.extract_ctes(statement)
            if main_start >= len(statement) or statement[main_start].lower != 'select':
                findings.append(feasibility_signal(
                    'MISSING_TOP_LEVEL_SELECT', 'WITH 뒤 최종 top-level SELECT를 확인하지 못함'
                ))

    nested = nested_aggregate_evidence(tokens)
    if nested:
        findings.append(feasibility_signal('NESTED_AGGREGATE_MISUSE', '; '.join(nested)))
    ambiguous = ambiguous_unqualified_evidence(tokens, schema, sql)
    if ambiguous:
        findings.append(feasibility_signal(
            'AMBIGUOUS_UNQUALIFIED_COLUMN', '복수 source에 존재하는 unqualified column: '
            + '; '.join(ambiguous)
        ))
    derived = derived_table_alias_evidence(tokens)
    if derived:
        findings.append(feasibility_signal(
            'UNSUPPORTED_DERIVED_TABLE_COLUMN_ALIAS', '; '.join(derived)
        ))
    if 'UNKNOWN_COLUMN_OR_CTE_SCOPE' in validator_signal_names:
        findings.append(feasibility_signal(
            'UNKNOWN_COLUMN_OR_CTE_SCOPE',
            '기존 answer-free validator가 unknown table/qualified column/CTE projection 위반을 검출',
        ))

    unverified.extend([
        'SQLite parser를 실행하지 않았으므로 모든 문법·함수 사용 가능성을 증명하지 못함',
        'unqualified column ambiguity는 최종 SELECT의 알려진 base/CTE projection만 검사',
        'query plan과 데이터 크기가 필요한 timeout 가능성은 정적으로 확정하지 못함',
    ])
    # De-duplicate by signal name while retaining the first concrete evidence.
    unique = {}
    for finding in findings:
        unique.setdefault(finding['signal'], finding)
    return {'signals': list(unique.values()), 'unverified': unverified}


def build_feasibility_records(validation_rows, candidates, schema):
    validation_by_key = {(row['question_id'], row['candidate_index']): row
                         for row in validation_rows}
    records = []
    for candidate in sorted(candidates, key=lambda row: (row['question_position'],
                                                          row['candidate_index'])):
        key = (candidate['question_id'], candidate['candidate_index'])
        validation_row = validation_by_key[key]
        checked = check_sql_feasibility(
            candidate.get('sql'), validation_row['signal_names'], schema
        )
        records.append({
            'question_id': candidate['question_id'],
            'candidate_index': candidate['candidate_index'],
            'feasibility_signals': checked['signals'],
            'blocking_signal_names': sorted({item['signal'] for item in checked['signals']
                                             if item['signal'] in BLOCKING_SIGNALS}),
            'unverified': checked['unverified'],
        })
    return records


def simulate_v2(existing_selections, policy_candidates, feasibility_records):
    """Conservative v2 choice, still without grades or execution status."""
    feasibility = {(row['question_id'], row['candidate_index']): row
                   for row in feasibility_records}
    by_question = defaultdict(list)
    for row in policy_candidates:
        combined = dict(row)
        combined['blocking_signals'] = feasibility[
            (row['question_id'], row['candidate_index'])]['blocking_signal_names']
        by_question[row['question_id']].append(combined)
    if set(by_question) != set(existing_selections):
        raise ValueError('v2 기존 선택과 후보 문항 집합이 다릅니다.')

    decisions = []
    for question_id in existing_selections:
        rows = sorted(by_question[question_id], key=lambda row: row['candidate_index'])
        by_index = {row['candidate_index']: row for row in rows}
        existing = existing_selections[question_id]
        simulated = existing
        changed = False
        if existing is None:
            reason = 'NO_EXISTING_SELECTION'
            clean_alternatives = []
            current_accuracy = []
            current_blocking = []
        else:
            current = by_index[existing]
            current_accuracy = current['accuracy_signals']
            current_blocking = current['blocking_signals']
            clean_alternatives = [
                row['candidate_index'] for row in rows
                if row['candidate_index'] != existing
                and not row['accuracy_signals'] and not row['blocking_signals']
            ]
            if current_blocking:
                if len(clean_alternatives) == 1:
                    simulated = clean_alternatives[0]
                    changed = True
                    reason = 'CURRENT_BLOCKED_EXACTLY_ONE_CLEAN_ALTERNATIVE'
                elif len(clean_alternatives) > 1:
                    reason = 'CURRENT_BLOCKED_MULTIPLE_CLEAN_ALTERNATIVES'
                else:
                    reason = 'CURRENT_BLOCKED_NO_CLEAN_ALTERNATIVE'
            elif not current_accuracy:
                reason = 'CURRENT_SELECTION_HAS_NO_ACCURACY_SIGNAL'
            elif len(clean_alternatives) == 1:
                simulated = clean_alternatives[0]
                changed = True
                reason = 'EXACTLY_ONE_SIGNAL_FREE_EXECUTABLE_ALTERNATIVE'
            elif len(clean_alternatives) > 1:
                reason = 'MULTIPLE_SIGNAL_FREE_EXECUTABLE_ALTERNATIVES'
            else:
                reason = 'NO_SIGNAL_FREE_EXECUTABLE_ALTERNATIVE'
        decisions.append({
            'question_id': question_id,
            'existing_selected_candidate_index': existing,
            'v2_selected_candidate_index': simulated,
            'selection_changed': changed,
            'selection_reason': reason,
            'current_accuracy_signals': current_accuracy,
            'current_blocking_signals': current_blocking,
            'clean_alternative_indices': clean_alternatives,
            'candidate_accuracy_signals': {
                f'C{row["candidate_index"]}': row['accuracy_signals'] for row in rows
            },
            'candidate_performance_signals': {
                f'C{row["candidate_index"]}': row['performance_signals'] for row in rows
            },
            'candidate_blocking_signals': {
                f'C{row["candidate_index"]}': row['blocking_signals'] for row in rows
            },
        })
    return decisions


def attach_posthoc(decisions, scored_by_id, candidate_by_key, conservative_by_id):
    for row in decisions:
        question_id = row['question_id']
        existing = row['existing_selected_candidate_index']
        v2_index = row['v2_selected_candidate_index']
        conservative = conservative_by_id[question_id]
        row['conservative_selected_candidate_index'] = conservative[
            'simulated_selected_candidate_index']
        row['existing_evaluation'] = v1.selected_grade(scored_by_id[question_id], existing)
        row['conservative_evaluation'] = conservative['simulated_evaluation']
        row['v2_evaluation'] = v1.selected_grade(scored_by_id[question_id], v2_index)
        row['v2_execution_status'] = (
            candidate_by_key[(question_id, v2_index)].get('status') if v2_index is not None else None
        )
        row['v2_effect_vs_existing'] = (
            'improved' if row['existing_evaluation'] != 'pass' and row['v2_evaluation'] == 'pass'
            else 'regressed' if row['existing_evaluation'] == 'pass' and row['v2_evaluation'] != 'pass'
            else 'unchanged'
        )
        row['v2_effect_vs_conservative'] = (
            'improved' if row['conservative_evaluation'] != 'pass' and row['v2_evaluation'] == 'pass'
            else 'regressed' if row['conservative_evaluation'] == 'pass' and row['v2_evaluation'] != 'pass'
            else 'unchanged'
        )
    return decisions


def load_conservative_csv(path):
    required = {'question_id', 'simulated_selected_candidate_index', 'simulated_evaluation'}
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError('selection-simulation.csv 필드 누락: ' + ', '.join(sorted(missing)))
        rows = {}
        for row in reader:
            question_id = row['question_id']
            if question_id in rows:
                raise ValueError('selection-simulation.csv 문항 중복: ' + question_id)
            selected = row['simulated_selected_candidate_index'].strip()
            rows[question_id] = {
                'simulated_selected_candidate_index': int(selected) if selected else None,
                'simulated_evaluation': row['simulated_evaluation'],
            }
    return rows


def status_counts(rows, field):
    return {status: sum(row[field] == status for row in rows)
            for status in ('pass', 'fail', 'candidate_failed', 'selection_failed')}


def accuracy(counts, total):
    return round(100.0 * counts['pass'] / total, 6)


def build_summary(decisions, feasibility, candidates, focus_ids):
    total = len(decisions)
    existing = status_counts(decisions, 'existing_evaluation')
    conservative = status_counts(decisions, 'conservative_evaluation')
    v2_counts = status_counts(decisions, 'v2_evaluation')
    candidate_by_key = {(row['question_id'], row['candidate_index']): row for row in candidates}
    blocked = [row for row in feasibility if row['blocking_signal_names']]
    additional = [row for row in blocked
                  if any(name in NEW_V2_SIGNALS for name in row['blocking_signal_names'])]
    actual_failures = [row for row in candidates if row.get('status') != 'valid']
    blocked_keys = {(row['question_id'], row['candidate_index']) for row in blocked}
    actual_failure_keys = {(row['question_id'], row['candidate_index']) for row in actual_failures}
    actual_sql_error_keys = {
        (row['question_id'], row['candidate_index'])
        for row in actual_failures if row.get('status') == 'sql_error'
    }
    v1_v2_differences = [
        row for row in decisions
        if row['conservative_selected_candidate_index'] != row['v2_selected_candidate_index']
    ]
    focus_set = set(focus_ids)
    return {
        'analysis': 'conservative v2 offline simulation with static executability blocking',
        'selection_inputs': ['existing_selected_candidate_index', 'accuracy_signal_names',
                             'performance_signal_names', 'candidate_sql', 'schema'],
        'selection_excluded_inputs': ['execution_status', 'execution_error', 'candidate_failed',
                                      'pass_fail', 'evaluation_status', 'gold_sql', 'answer'],
        'metadata_observed_posthoc': {
            'candidate_count': len(candidates),
            'raw_response_missing': sum(row.get('raw_response') is None for row in candidates),
            'sql_missing_or_blank': sum(not str(row.get('sql') or '').strip() for row in candidates),
            'stored_execution_status_counts': dict(sorted(Counter(
                row.get('status') for row in candidates).items())),
        },
        'feasibility': {
            'blocking_candidate_count': len(blocked),
            'additional_v2_candidate_count': len(additional),
            'blocking_candidates': [
                {
                    'question_id': row['question_id'],
                    'candidate_index': row['candidate_index'],
                    'signals': row['blocking_signal_names'],
                    'posthoc_execution_status': candidate_by_key[
                        (row['question_id'], row['candidate_index'])].get('status'),
                    'posthoc_execution_error': candidate_by_key[
                        (row['question_id'], row['candidate_index'])].get('error'),
                }
                for row in blocked
            ],
            'additional_v2_candidates': [
                {
                    'question_id': row['question_id'],
                    'candidate_index': row['candidate_index'],
                    'signals': [name for name in row['blocking_signal_names']
                                if name in NEW_V2_SIGNALS],
                    'posthoc_execution_status': candidate_by_key[
                        (row['question_id'], row['candidate_index'])].get('status'),
                    'posthoc_execution_error': candidate_by_key[
                        (row['question_id'], row['candidate_index'])].get('error'),
                }
                for row in additional
            ],
            'posthoc_actual_failure_count': len(actual_failures),
            'posthoc_actual_sql_error_count': sum(row.get('status') == 'sql_error'
                                                  for row in actual_failures),
            'posthoc_actual_timeout_count': sum(row.get('status') == 'sql_timeout'
                                                for row in actual_failures),
            'actual_failures_blocked_count': len(blocked_keys & actual_failure_keys),
            'actual_sql_errors_blocked_count': len(blocked_keys & actual_sql_error_keys),
            'actual_failures_not_blocked_count': len(actual_failure_keys - blocked_keys),
            'blocked_but_actual_valid_count': len(blocked_keys - actual_failure_keys),
            'unblocked_actual_failures': [
                {'question_id': question_id, 'candidate_index': candidate_index,
                 'status': candidate_by_key[(question_id, candidate_index)].get('status')}
                for question_id, candidate_index in sorted(actual_failure_keys - blocked_keys)
            ],
        },
        'existing': {'status_counts': existing, 'accuracy_percent': accuracy(existing, total)},
        'conservative': {
            'status_counts': conservative,
            'accuracy_percent': accuracy(conservative, total),
        },
        'v2': {'status_counts': v2_counts, 'accuracy_percent': accuracy(v2_counts, total)},
        'v2_vs_existing': {
            'selection_difference_count': sum(
                row['existing_selected_candidate_index'] != row['v2_selected_candidate_index']
                for row in decisions
            ),
            'pass_delta': v2_counts['pass'] - existing['pass'],
            'percentage_point_delta': round(accuracy(v2_counts, total) - accuracy(existing, total), 6),
            'improved_question_ids': [row['question_id'] for row in decisions
                                      if row['v2_effect_vs_existing'] == 'improved'],
            'regressed_question_ids': [row['question_id'] for row in decisions
                                       if row['v2_effect_vs_existing'] == 'regressed'],
        },
        'v2_vs_conservative': {
            'selection_difference_count': len(v1_v2_differences),
            'selection_differences': [
                {
                    'question_id': row['question_id'],
                    'conservative_candidate_index': row['conservative_selected_candidate_index'],
                    'v2_candidate_index': row['v2_selected_candidate_index'],
                    'conservative_evaluation': row['conservative_evaluation'],
                    'v2_evaluation': row['v2_evaluation'],
                }
                for row in v1_v2_differences
            ],
            'pass_delta': v2_counts['pass'] - conservative['pass'],
            'percentage_point_delta': round(
                accuracy(v2_counts, total) - accuracy(conservative, total), 6),
            'improved_question_ids': [row['question_id'] for row in decisions
                                      if row['v2_effect_vs_conservative'] == 'improved'],
            'regressed_question_ids': [row['question_id'] for row in decisions
                                       if row['v2_effect_vs_conservative'] == 'regressed'],
        },
        'selection_reason_counts': dict(sorted(Counter(
            row['selection_reason'] for row in decisions).items())),
        'changed_to_candidate_failed_count': sum(
            row['selection_changed'] and row['v2_evaluation'] == 'candidate_failed'
            for row in decisions
        ),
        'v2_nonpass_question_ids': {
            status: [row['question_id'] for row in decisions if row['v2_evaluation'] == status]
            for status in ('fail', 'candidate_failed', 'selection_failed')
        },
        'focus_question_ids': list(focus_ids),
        'focus_details': [row for row in decisions if row['question_id'] in focus_set],
    }


def json_cell(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def write_csv(path, decisions):
    fields = [
        'question_id', 'existing_selected_candidate_index',
        'conservative_selected_candidate_index', 'v2_selected_candidate_index',
        'selection_changed', 'selection_reason', 'current_accuracy_signals',
        'current_blocking_signals', 'clean_alternative_indices',
        'candidate_accuracy_signals', 'candidate_performance_signals',
        'candidate_blocking_signals', 'existing_evaluation', 'conservative_evaluation',
        'v2_evaluation', 'v2_execution_status', 'v2_effect_vs_existing',
        'v2_effect_vs_conservative',
    ]
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for decision in decisions:
            row = dict(decision)
            for name in ('current_accuracy_signals', 'current_blocking_signals',
                         'clean_alternative_indices', 'candidate_accuracy_signals',
                         'candidate_performance_signals', 'candidate_blocking_signals'):
                row[name] = json_cell(row[name])
            writer.writerow({name: row.get(name) for name in fields})


def candidate_label(index):
    return f'C{index}' if index is not None else '선택 없음'


def build_report(summary):
    existing = summary['existing']
    conservative = summary['conservative']
    v2_stats = summary['v2']
    feasibility = summary['feasibility']
    metadata = summary['metadata_observed_posthoc']
    lines = [
        '# A4 conservative-v2 정적 실행 가능성 시뮬레이션', '',
        'v2는 기존 검증기와 conservative 정책을 변경하지 않고 별도 오프라인 정책으로 실행했다. '
        '모델 호출, SQL 실행, 정답 SQL 사용은 없었다.', '',
        '## 선택 전후 정보 경계', '',
        '- 선택 입력: 기존 선택 번호, 정확성/성능 신호 이름, 후보 SQL, 스키마',
        '- 선택에서 제외: 저장 실행 상태·오류, `candidate_failed`, pass/fail, 정답 및 정답 SQL',
        '- 저장 실행 상태와 채점은 49개 v2 선택이 고정된 뒤에만 분석에 결합', '',
        f'저장 메타데이터는 후보 {metadata["candidate_count"]}개, raw response 누락 '
        f'{metadata["raw_response_missing"]}개, SQL 누락/공백 '
        f'{metadata["sql_missing_or_blank"]}개였다. 사후 실행 상태는 '
        + ', '.join(f'{key} {value}' for key, value in
                    metadata['stored_execution_status_counts'].items()) + '였다.', '',
        '## 정적 실행 가능성 검사', '',
        f'- 차단 후보: {feasibility["blocking_candidate_count"]}',
        f'- v2에서 새로 검출한 후보: {feasibility["additional_v2_candidate_count"]}',
        f'- 사후 SQL error {feasibility["posthoc_actual_sql_error_count"]}개 중 정적 차단: '
        f'{feasibility["actual_sql_errors_blocked_count"]}',
        f'- 사후 timeout {feasibility["posthoc_actual_timeout_count"]}개는 정적으로 확정하지 못함',
        f'- 정적 차단했지만 실제 valid였던 후보: {feasibility["blocked_but_actual_valid_count"]}', '',
        '| 문항/후보 | 정적 차단 신호 | v2 신규 | 사후 상태·오류 |',
        '|---|---|---|---|',
    ]
    for item in feasibility['blocking_candidates']:
        lines.append(
            f'| `{item["question_id"]}` C{item["candidate_index"]} | '
            f'{", ".join(item["signals"])} | '
            f'{"예" if set(item["signals"]) & NEW_V2_SIGNALS else "아니요(기존 UNKNOWN 신호)"} | '
            f'{item["posthoc_execution_status"]}: '
            f'{item["posthoc_execution_error"] or ""} |'
        )
    lines.extend(['', '## 정책 비교', '',
                  '| 정책 | pass | fail | candidate_failed | selection_failed | 정답률 |',
                  '|---|---:|---:|---:|---:|---:|'])
    for name, stats in (('기존 선택', existing), ('conservative v1', conservative),
                        ('conservative v2', v2_stats)):
        counts = stats['status_counts']
        lines.append(
            f'| {name} | {counts["pass"]} | {counts["fail"]} | '
            f'{counts["candidate_failed"]} | {counts["selection_failed"]} | '
            f'{stats["accuracy_percent"]:.2f}% |'
        )
    comparison = summary['v2_vs_conservative']
    versus_existing = summary['v2_vs_existing']
    lines.extend(['',
                  f'- 기존 선택 대비 선택 변경: {versus_existing["selection_difference_count"]}문항',
                  f'- 기존 선택 대비 pass 변화: {versus_existing["pass_delta"]:+d}',
                  f'- 기존 선택 대비 정답률 변화: '
                  f'{versus_existing["percentage_point_delta"]:+.2f}%p',
                  f'- 기존 선택 대비 개선: '
                  f'{", ".join(versus_existing["improved_question_ids"]) or "없음"}',
                  f'- 기존 선택 대비 회귀: '
                  f'{", ".join(versus_existing["regressed_question_ids"]) or "없음"}',
                  f'- v1 대비 선택 차이: {comparison["selection_difference_count"]}문항',
                  f'- v1 대비 pass 변화: {comparison["pass_delta"]:+d}',
                  f'- v1 대비 정답률 변화: {comparison["percentage_point_delta"]:+.2f}%p',
                  f'- v1 대비 개선: {len(comparison["improved_question_ids"])}',
                  f'- v1 대비 회귀: {len(comparison["regressed_question_ids"])}',
                  f'- 변경 후 candidate_failed: {summary["changed_to_candidate_failed_count"]}',
                  f'- v2 잔여 오답: '
                  f'{", ".join(summary["v2_nonpass_question_ids"]["fail"]) or "없음"}',
                  f'- v2 선택 실패: '
                  f'{", ".join(summary["v2_nonpass_question_ids"]["selection_failed"]) or "없음"}', '',
                  '## 주요 문항 확인', '',
                  '| 문항 | 기존 | v1 | v2 | C1/C2/C3 정확성 신호 | '
                  'C1/C2/C3 실행 차단 신호 | v2 이유 | 사후 결과 |',
                  '|---|---|---|---|---|---|---|---|'])
    for row in summary['focus_details']:
        accuracy_signals = '; '.join(
            f'{candidate}={",".join(signals) or "없음"}'
            for candidate, signals in row['candidate_accuracy_signals'].items()
        )
        blocked = '; '.join(
            f'{candidate}={",".join(signals) or "없음"}'
            for candidate, signals in row['candidate_blocking_signals'].items()
        )
        lines.append(
            f'| `{row["question_id"]}` | {candidate_label(row["existing_selected_candidate_index"])} | '
            f'{candidate_label(row["conservative_selected_candidate_index"])} | '
            f'{candidate_label(row["v2_selected_candidate_index"])} | {accuracy_signals} | '
            f'{blocked} | '
            f'`{row["selection_reason"]}` | {row["existing_evaluation"]} → '
            f'{row["conservative_evaluation"]} → {row["v2_evaluation"]} |'
        )
    lines.extend(['', '## 결론과 한계', '',
                  '- v2는 저장된 SQL error 후보를 정적으로 차단했지만 이번 conservative v1의 실제 변경 대상에는 해당 후보가 없어 선택과 정답률은 달라지지 않았다.',
                  '- timeout은 SQL 문법만으로 실행 불가능하다고 판정할 수 없다. query plan, 데이터 크기, 인덱스, 실행 제한이 필요하다.',
                  '- 정적 검사는 알려진 CTE projection과 최종 SELECT source를 중심으로 하므로 모든 SQLite name resolution·함수 제약·동적 타입 문제를 완전하게 증명하지 못한다.',
                  '- v1 대비 개선이 없으므로 현재 기록만으로 v2를 실제 정책으로 채택하지 않는다.',
                  '- 실제 파이프라인 적용 전에는 생성 직후 정적 차단, read-only parse/prepare 단계, 제한된 EXPLAIN 또는 별도 sandbox 실행을 설계하고 독립 반복 자료에서 false positive를 검증해야 한다.', ''])
    return '\n'.join(lines)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', type=Path, default=DEFAULT_RUN_DIR)
    parser.add_argument('--focus-id', action='append', default=[],
                        help='보고서 상세 표시용 문항 ID; 정책 규칙에는 사용하지 않음')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    run_dir = (ROOT / args.run_dir).resolve() if not args.run_dir.is_absolute() else args.run_dir
    paths = {name: run_dir / name for name in INPUT_NAMES}
    schema_path = ROOT / SCHEMA_PATH
    try:
        missing = [str(path) for path in list(paths.values()) + [schema_path] if not path.is_file()]
        if missing:
            raise ValueError('입력 파일이 없습니다: ' + ', '.join(missing))
        input_paths = list(paths.values()) + [schema_path]
        before = v1.input_hashes(input_paths)

        validation_rows = v1.load_validation_csv(paths['candidate-validation.csv'])
        candidates = v1.read_jsonl(paths['candidates.jsonl'])
        scoring = v1.read_json(paths['scoring.json'])
        validator_summary = v1.read_json(paths['validator-shadow-summary.json'])
        validator_report = paths['validator-shadow-report.md'].read_text(encoding='utf-8')
        scored_by_id, existing_selections = v1.preflight(
            validation_rows, candidates, scoring, validator_summary, validator_report
        )
        policy_candidates = v1.policy_records(validation_rows)
        conservative_expected = v1.simulate_selection(existing_selections, policy_candidates)
        candidate_by_key = {(row['question_id'], row['candidate_index']): row for row in candidates}
        v1.attach_evaluation(conservative_expected, scored_by_id, candidate_by_key)
        conservative_stored = load_conservative_csv(paths['selection-simulation.csv'])
        if set(conservative_stored) != set(existing_selections):
            raise ValueError('기존 conservative CSV 문항 집합이 다릅니다.')
        for row in conservative_expected:
            stored = conservative_stored[row['question_id']]
            if (stored['simulated_selected_candidate_index']
                    != row['simulated_selected_candidate_index']
                    or stored['simulated_evaluation'] != row['simulated_evaluation']):
                raise ValueError(f'{row["question_id"]}: 저장 conservative 결과 재현 불일치')

        schema = v1.read_json(schema_path)
        feasibility = build_feasibility_records(validation_rows, candidates, schema)
        # Freeze all v2 selections before execution status or grades are attached.
        decisions = simulate_v2(existing_selections, policy_candidates, feasibility)
        frozen = json.dumps(decisions, ensure_ascii=False, sort_keys=True)

        conservative_by_id = {row['question_id']: row for row in conservative_expected}
        attach_posthoc(decisions, scored_by_id, candidate_by_key, conservative_by_id)
        stripped = [{key: value for key, value in row.items()
                     if key not in ('conservative_selected_candidate_index',
                                    'existing_evaluation', 'conservative_evaluation',
                                    'v2_evaluation', 'v2_execution_status',
                                    'v2_effect_vs_existing', 'v2_effect_vs_conservative')}
                    for row in decisions]
        if json.dumps(stripped, ensure_ascii=False, sort_keys=True) != frozen:
            raise ValueError('사후 분석이 고정된 v2 선택을 변경했습니다.')

        unknown_focus = [question_id for question_id in args.focus_id
                         if question_id not in existing_selections]
        if unknown_focus:
            raise ValueError('없는 --focus-id: ' + ', '.join(unknown_focus))
        summary = build_summary(decisions, feasibility, candidates, args.focus_id)
        write_csv(run_dir / OUTPUT_NAMES[0], decisions)
        (run_dir / OUTPUT_NAMES[2]).write_text(build_report(summary), encoding='utf-8')
        after = v1.input_hashes(input_paths)
        summary['input_integrity'] = {'before': before, 'after': after,
                                      'unchanged': before == after}
        if before != after:
            raise ValueError('v2 분석 중 기존 입력 파일 해시가 변경됐습니다.')
        (run_dir / OUTPUT_NAMES[1]).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8'
        )
        print(json.dumps({
            'feasibility': summary['feasibility'],
            'existing': summary['existing'],
            'conservative': summary['conservative'],
            'v2': summary['v2'],
            'v2_vs_conservative': summary['v2_vs_conservative'],
        }, ensure_ascii=False, indent=2))
        for name in OUTPUT_NAMES:
            print(run_dir / name)
    except (OSError, ValueError) as exc:
        print(f'오류: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
