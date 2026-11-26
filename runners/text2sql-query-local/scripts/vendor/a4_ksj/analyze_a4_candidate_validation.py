"""Static/semantic A4 candidate validation in shadow mode.

The validator boundary is deliberately answer-free: ``validate_candidate`` accepts
only a question, task conditions, the schema snapshot, and candidate SQL.  Stored
grades and selections are joined only after all signals have been generated.
No candidate SQL is executed by this module.
"""

import argparse
import csv
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUN_DIR = Path('experiments/results/a4-codex-v0.3-conditions-fixed-49q')
MODEL_INPUTS = Path('evals/combined/model_inputs.v0.3.json')
SCHEMA = Path('evals/combined/schema.snapshot.json')
INPUT_NAMES = ('candidates.jsonl', 'scoring.json', 'routing-analysis.csv')
OUTPUT_NAMES = ('candidate-validation.csv', 'validator-shadow-summary.json',
                'validator-shadow-report.md')

SIGNALS = (
    'UNKNOWN_COLUMN_OR_CTE_SCOPE',
    'REQUIRED_PREDICATE_MISSING',
    'REQUIRED_ENTITY_NOT_PROJECTED',
    'JOIN_ROW_PRESERVATION_RISK',
    'AGGREGATION_GRAIN_RISK',
    'OUTPUT_CONTRACT_RISK',
    'CORRELATED_SUBQUERY_RISK',
)
SEVERITY_WEIGHT = {'high': 100, 'medium': 10, 'low': 1}


KEYWORDS = {
    'select', 'from', 'join', 'left', 'right', 'full', 'inner', 'outer', 'cross',
    'on', 'where', 'group', 'by', 'having', 'order', 'limit', 'offset', 'union',
    'intersect', 'except', 'as', 'with', 'recursive', 'not', 'materialized',
    'window', 'partition', 'over', 'rows', 'range', 'case', 'when', 'then', 'else',
    'end', 'and', 'or', 'asc', 'desc', 'nulls', 'first', 'last', 'values', 'distinct',
}


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    lower: str
    start: int
    end: int


TOKEN_RE = re.compile(
    r"(?P<space>\s+)"
    r"|(?P<line_comment>--[^\r\n]*)"
    r"|(?P<block_comment>/\*.*?\*/)"
    r"|(?P<string>'(?:''|[^'])*')"
    r'|(?P<quoted>"(?:""|[^"])*"|`[^`]*`|\[[^\]]*\])'
    r"|(?P<number>\d+(?:\.\d+)?)"
    r"|(?P<ident>[A-Za-z_][A-Za-z0-9_$]*)"
    r"|(?P<op><=|>=|<>|!=|==|[-+/%=<>])"
    r"|(?P<punct>[(),.;*])"
    r"|(?P<other>.)",
    re.DOTALL,
)


def tokenize(sql):
    tokens = []
    for match in TOKEN_RE.finditer(sql or ''):
        kind = match.lastgroup
        if kind in ('space', 'line_comment', 'block_comment'):
            continue
        text = match.group(0)
        if kind == 'quoted':
            if text[0] == '[':
                value = text[1:-1]
            else:
                value = text[1:-1].replace(text[0] * 2, text[0])
            tokens.append(Token('ident', value, value.lower(), match.start(), match.end()))
        else:
            tokens.append(Token(kind, text, text.lower(), match.start(), match.end()))
    return tokens


def matching_paren(tokens, open_index):
    depth = 0
    for index in range(open_index, len(tokens)):
        if tokens[index].text == '(':
            depth += 1
        elif tokens[index].text == ')':
            depth -= 1
            if depth == 0:
                return index
    return None


def split_top_level(tokens, delimiter=','):
    parts, start, depth = [], 0, 0
    for index, token in enumerate(tokens):
        if token.text == '(':
            depth += 1
        elif token.text == ')':
            depth -= 1
        elif token.text == delimiter and depth == 0:
            parts.append(tokens[start:index])
            start = index + 1
    parts.append(tokens[start:])
    return [part for part in parts if part]


def find_top_level(tokens, word, start=0):
    depth = 0
    for index in range(start, len(tokens)):
        token = tokens[index]
        if token.text == '(':
            depth += 1
        elif token.text == ')':
            depth -= 1
        elif depth == 0 and token.lower == word:
            return index
    return None


def projection_columns(tokens):
    select_index = find_top_level(tokens, 'select')
    if select_index is None:
        return None, []
    from_index = find_top_level(tokens, 'from', select_index + 1)
    end = from_index if from_index is not None else len(tokens)
    parts = split_top_level(tokens[select_index + 1:end])
    columns, expressions = set(), []
    unknown = False
    for part in parts:
        if part and part[0].lower == 'distinct':
            part = part[1:]
        if not part:
            continue
        expressions.append(part)
        if any(token.text == '*' for token in part):
            unknown = True
            continue
        depth = 0
        as_index = None
        for index, token in enumerate(part):
            if token.text == '(':
                depth += 1
            elif token.text == ')':
                depth -= 1
            elif depth == 0 and token.lower == 'as':
                as_index = index
        if as_index is not None and as_index + 1 < len(part) and part[as_index + 1].kind == 'ident':
            columns.add(part[as_index + 1].lower)
            continue
        if len(part) == 1 and part[0].kind == 'ident':
            columns.add(part[0].lower)
        elif (len(part) == 3 and part[0].kind == 'ident' and part[1].text == '.'
              and part[2].kind == 'ident'):
            columns.add(part[2].lower)
        elif (part[-1].kind == 'ident' and part[-1].lower not in KEYWORDS
              and (len(part) < 2 or part[-2].text != '.')):
            # SQLite permits a trailing alias without AS.
            columns.add(part[-1].lower)
        else:
            unknown = True
    return None if unknown else columns, expressions


def extract_ctes(tokens):
    ctes = {}
    bodies = []
    if not tokens or tokens[0].lower != 'with':
        return ctes, bodies, 0
    index = 1
    if index < len(tokens) and tokens[index].lower == 'recursive':
        index += 1
    while index < len(tokens) and tokens[index].kind == 'ident':
        name = tokens[index].lower
        index += 1
        declared = None
        if index < len(tokens) and tokens[index].text == '(':
            close = matching_paren(tokens, index)
            if close is None:
                break
            declared = {t.lower for t in tokens[index + 1:close] if t.kind == 'ident'}
            index = close + 1
        if index >= len(tokens) or tokens[index].lower != 'as':
            break
        index += 1
        if index < len(tokens) and tokens[index].lower == 'not':
            index += 1
        if index < len(tokens) and tokens[index].lower == 'materialized':
            index += 1
        if index >= len(tokens) or tokens[index].text != '(':
            break
        close = matching_paren(tokens, index)
        if close is None:
            break
        body = tokens[index + 1:close]
        projected, _ = projection_columns(body)
        ctes[name] = declared if declared is not None else projected
        bodies.append((name, body))
        index = close + 1
        if index < len(tokens) and tokens[index].text == ',':
            index += 1
            continue
        return ctes, bodies, index
    return ctes, bodies, index


def source_references(tokens):
    """Return (source, alias) pairs; derived subqueries are intentionally skipped."""
    sources = []
    for index, token in enumerate(tokens):
        if token.lower not in ('from', 'join'):
            continue
        pos = index + 1
        if pos >= len(tokens) or tokens[pos].text == '(' or tokens[pos].kind != 'ident':
            continue
        source = tokens[pos].lower
        # Skip table-valued functions, whose output cannot be inferred here.
        if pos + 1 < len(tokens) and tokens[pos + 1].text == '(':
            continue
        alias = source
        pos += 1
        if pos < len(tokens) and tokens[pos].lower == 'as':
            pos += 1
            if pos < len(tokens) and tokens[pos].kind == 'ident':
                alias = tokens[pos].lower
        elif pos < len(tokens) and tokens[pos].kind == 'ident' and tokens[pos].lower not in KEYWORDS:
            alias = tokens[pos].lower
        sources.append((source, alias))
    return sources


def qualified_references(tokens):
    refs = []
    for index in range(len(tokens) - 2):
        if (tokens[index].kind == 'ident' and tokens[index + 1].text == '.'
                and tokens[index + 2].kind == 'ident'):
            refs.append((tokens[index].lower, tokens[index + 2].lower,
                         f'{tokens[index].text}.{tokens[index + 2].text}'))
    return refs


def signal(name, severity, evidence, related_task_condition=None):
    return {
        'signal': name,
        'severity': severity,
        'evidence': evidence,
        'related_task_condition': related_task_condition,
        'detected_without_gold': True,
    }


def unverified(name, reason):
    return {'signal': name, 'reason': reason}


def unknown_scope_signals(sql, schema):
    tokens = tokenize(sql)
    ctes, _, _ = extract_ctes(tokens)
    tables = {name.lower(): {column.lower() for column in columns}
              for name, columns in schema.get('tables', {}).items()}
    source_map = defaultdict(list)
    unknown_tables = set()
    for source, alias in source_references(tokens):
        if source in tables:
            columns = tables[source]
        elif source in ctes:
            columns = ctes[source]
        else:
            unknown_tables.add(source)
            columns = None
        source_map[alias].append((source, columns))
        source_map[source].append((source, columns))

    findings = []
    if unknown_tables:
        findings.append(signal(
            'UNKNOWN_COLUMN_OR_CTE_SCOPE', 'high',
            '스키마/CTE에 없는 FROM/JOIN source: ' + ', '.join(sorted(unknown_tables)),
        ))
    bad_refs = []
    for qualifier, column, display in qualified_references(tokens):
        definitions = source_map.get(qualifier)
        if not definitions:
            continue  # Derived-subquery/outer aliases are not guessed.
        known = [columns for _, columns in definitions if columns is not None]
        has_unknown = any(columns is None for _, columns in definitions)
        if known and not has_unknown and all(column not in columns for columns in known):
            bad_refs.append(display)
    if bad_refs:
        findings.append(signal(
            'UNKNOWN_COLUMN_OR_CTE_SCOPE', 'high',
            'source가 투영/보유하지 않은 qualified column: ' + ', '.join(sorted(set(bad_refs))),
        ))
    notes = [unverified(
        'UNKNOWN_COLUMN_OR_CTE_SCOPE',
        '보수적으로 qualified reference와 FROM/JOIN source만 검증; unqualified column과 derived-subquery 출력은 미검증',
    )]
    return findings, notes


def normalized_sql(sql):
    return re.sub(r'\s+', ' ', sql.lower()).strip()


def explicit_column(condition, schema):
    lower = condition.lower()
    columns = [column.lower() for cols in schema.get('tables', {}).values() for column in cols]
    found = [column for column in columns if re.search(rf'\b{re.escape(column)}\b', lower)]
    if found:
        return max(found, key=len)
    phrase_map = {
        '구매 시각': 'order_purchase_timestamp',
        '주문 구매 시각': 'order_purchase_timestamp',
        '실제 수령 시각': 'order_delivered_customer_date',
        '수령 시각': 'order_delivered_customer_date',
        '리뷰 작성일': 'review_creation_date',
        '리뷰 생성일': 'review_creation_date',
    }
    for phrase, column in phrase_map.items():
        if phrase in condition:
            return column
    return None


def predicate_requirements(task_conditions, schema):
    requirements = []
    for condition in task_conditions:
        lower = condition.lower()
        if (('배송 완료 주문만' in condition or '배송 완료 상태' in condition
             or ('order_status' in lower and 'delivered' in lower)
             or 'order_status가 delivered' in lower)
                and not ('배송 완료 시각 기준이 아님' in condition)):
            requirements.append({
                'kind': 'delivered', 'condition': condition,
                'description': "order_status = 'delivered'",
            })
        if 'canceled' in lower and 'unavailable' in lower and ('제외' in condition or '않' in condition):
            requirements.append({
                'kind': 'excluded_statuses', 'condition': condition,
                'description': "order_status에서 canceled와 unavailable 제외",
            })

        column = explicit_column(condition, schema)
        if column:
            for match in re.finditer(r'(\d{4}-\d{2}-\d{2})', condition):
                tail = condition[match.end():match.end() + 35]
                boundary = re.search(r'(이상|미만)', tail)
                operator = ({'이상': '>=', '미만': '<'}.get(boundary.group(1))
                            if boundary else None)
                if operator:
                    requirements.append({
                        'kind': 'date_bound', 'column': column, 'value': match.group(1),
                        'operator': operator, 'condition': condition,
                        'description': f'{column} {operator} {match.group(1)}',
                    })
            if (('null' in lower and ('아닌' in condition or '제외' in condition))
                    or ('비어 있' in condition and '제외' in condition)):
                requirements.append({
                    'kind': 'not_null', 'column': column, 'condition': condition,
                    'description': f'{column} IS NOT NULL',
                })
    # Preserve order while removing duplicate semantic requirements.
    unique = []
    seen = set()
    for requirement in requirements:
        key = (requirement['kind'], requirement.get('column'), requirement.get('operator'),
               requirement.get('value'))
        if key not in seen:
            seen.add(key)
            unique.append(requirement)
    return unique


def requirement_status(requirement, sql):
    lower = normalized_sql(sql)
    if requirement['kind'] == 'delivered':
        pattern = r"(?:\b[a-z_]\w*\s*\.\s*)?order_status\s*=\s*'delivered'|'delivered'\s*=\s*(?:\b[a-z_]\w*\s*\.\s*)?order_status"
        return bool(re.search(pattern, lower)), "명시적 order_status='delivered'"
    if requirement['kind'] == 'excluded_statuses':
        has_column = bool(re.search(r'\border_status\b', lower))
        has_values = "'canceled'" in lower and "'unavailable'" in lower
        negative = ' not in ' in f' {lower} ' or '<>' in lower or '!=' in lower
        return has_column and has_values and negative, 'order_status와 두 제외 상태 및 부정 연산자'
    if requirement['kind'] == 'date_bound':
        column = re.escape(requirement['column'])
        operator = re.escape(requirement['operator'])
        value = re.escape(requirement['value'])
        pattern = rf'(?:\b[a-z_]\w*\s*\.\s*)?{column}\s*{operator}\s*[\'\"]{value}[\'\"]'
        if re.search(pattern, lower):
            return True, requirement['description']
        # A renamed column cannot be proven wrong merely from literal presence.
        if requirement['value'] in lower:
            return None, f"날짜 {requirement['value']}는 있으나 {requirement['column']}와의 직접 비교를 확인 못함"
        return False, requirement['description']
    if requirement['kind'] == 'not_null':
        column = re.escape(requirement['column'])
        pattern = rf'(?:\b[a-z_]\w*\s*\.\s*)?{column}\s+is\s+not\s+null'
        return bool(re.search(pattern, lower)), requirement['description']
    return None, requirement['description']


def required_predicate_signals(task_conditions, schema, sql):
    requirements = predicate_requirements(task_conditions, schema)
    if not requirements:
        return [], [unverified('REQUIRED_PREDICATE_MISSING',
                               '명시적으로 추출 가능한 상태·기간·NULL predicate가 없음')]
    found, missing, uncertain = [], [], []
    related = []
    for requirement in requirements:
        status, evidence = requirement_status(requirement, sql)
        related.append(requirement['condition'])
        if status is True:
            found.append(evidence)
        elif status is False:
            missing.append(evidence)
        else:
            uncertain.append(evidence)
    findings = []
    if missing:
        findings.append(signal(
            'REQUIRED_PREDICATE_MISSING', 'high',
            '찾음: ' + (', '.join(found) or '없음') + '; 누락: ' + ', '.join(missing),
            ' | '.join(dict.fromkeys(related)),
        ))
    notes = []
    if uncertain:
        notes.append(unverified('REQUIRED_PREDICATE_MISSING', '; '.join(uncertain)))
    return findings, notes


def outer_projection(sql):
    tokens = tokenize(sql)
    _, _, main_start = extract_ctes(tokens)
    projected, expressions = projection_columns(tokens[main_start:])
    return projected, expressions


def required_entities(question, task_conditions):
    text = question + '\n' + '\n'.join(task_conditions)
    entities = []
    if ('판매자 ID' in text or re.search(r'상위\s*\d+명(?:의)?\s*판매자', question)
            or ('판매자' in question and '누구' in question)):
        entities.append(('seller_id', '결과 단위 판매자 식별자'))
    if 'product_id' in text or '상품 ID' in text:
        entities.append(('product_id', '결과 단위 상품 식별자'))
    if '주문 ID' in text and any('열:' in condition and '주문 ID' in condition
                                for condition in task_conditions):
        entities.append(('order_id', '출력 열의 주문 식별자'))
    if '고객 ID' in text and any('열:' in condition and '고객 ID' in condition
                                for condition in task_conditions):
        entities.append(('customer_unique_id', '출력 열의 고객 식별자'))
    return list(dict.fromkeys(entities))


def required_entity_signals(question, task_conditions, sql):
    entities = required_entities(question, task_conditions)
    if not entities:
        return [], [unverified('REQUIRED_ENTITY_NOT_PROJECTED',
                               '최종 출력에 식별자가 필요하다고 보수적으로 확정할 문구가 없음')]
    _, expressions = outer_projection(sql)
    projected_text = ' '.join(token.lower for expr in expressions for token in expr)
    missing = [(column, reason) for column, reason in entities
               if not re.search(rf'\b{re.escape(column)}\b', projected_text)]
    if not missing:
        return [], []
    return [signal(
        'REQUIRED_ENTITY_NOT_PROJECTED', 'high',
        '최종 SELECT에 없음: ' + ', '.join(column for column, _ in missing),
        ' | '.join(reason for _, reason in missing),
    )], []


def join_row_preservation_signals(task_conditions, sql):
    text = ' '.join(task_conditions)
    lower = normalized_sql(sql)
    findings, notes = [], []
    translation = 'product_category_name_translation'
    strong_exclusion = (('하나라도 있으면 제외' in text or '하나라도 있으면 주문 전체 제외' in text)
                        and ('번역' in text or '카테고리' in text))
    unknown_bucket = ('미분류' in text or '미상 그룹' in text or "'unknown'" in text)
    if strong_exclusion and translation in lower:
        left = bool(re.search(rf'\bleft\s+(?:outer\s+)?join\s+{translation}\b', lower))
        anti = 'not exists' in lower
        any_join = bool(re.search(rf'\bjoin\s+{translation}\b', lower))
        if any_join and not left and not anti:
            findings.append(signal(
                'JOIN_ROW_PRESERVATION_RISK', 'high',
                '번역 테이블을 INNER JOIN하여 누락 상품 행이 주문 단위 완전성 검사 전에 제거될 수 있음',
                next((c for c in task_conditions if '하나라도' in c and ('번역' in c or '카테고리' in c)), None),
            ))
    elif unknown_bucket:
        preserve_missing_product = '상품 정보' in text
        preserve_missing_translation = '번역이 없' in text and '제외' not in text
        inner_products = preserve_missing_product and bool(
            re.search(r'(?<!left )\bjoin\s+products\b', lower))
        inner_translation = preserve_missing_translation and translation in lower and not bool(
            re.search(rf'\bleft\s+(?:outer\s+)?join\s+{translation}\b', lower))
        if inner_products or inner_translation:
            findings.append(signal(
                'JOIN_ROW_PRESERVATION_RISK', 'medium',
                '미분류/미상 보존 조건이 있으나 부가정보 테이블 INNER JOIN이 누락 행을 제거할 수 있음',
                next((c for c in task_conditions if '미분류' in c or '미상' in c or 'unknown' in c), None),
            ))
    else:
        notes.append(unverified('JOIN_ROW_PRESERVATION_RISK',
                                '누락 부가정보 행을 반드시 보존해야 한다는 명시 조건을 추출하지 못함'))
    return findings, notes


def sql_has_distinct_or_grouped_id(sql, identifier):
    lower = normalized_sql(sql)
    if re.search(rf'\bdistinct\s+(?:\b[a-z_]\w*\s*\.\s*)?{re.escape(identifier)}\b', lower):
        return True
    if re.search(rf'\bselect\s+distinct\b[^;]*?\b{re.escape(identifier)}\b[^;]*?\bfrom\b', lower):
        return True
    for match in re.finditer(r'\bgroup\s+by\b(.+?)(?:\bhaving\b|\border\s+by\b|\blimit\b|\bunion\b|$)',
                             lower):
        if re.search(rf'\b{re.escape(identifier)}\b', match.group(1)):
            return True
    return False


def aggregate_grain_signals(question, task_conditions, schema, sql):
    text = question + ' ' + ' '.join(task_conditions)
    lower = normalized_sql(sql)
    reasons = []
    related = []
    if 'customer_unique_id' in text and 'customer_id가 아니라' in text and 'customer_unique_id' not in lower:
        reasons.append('사람 단위 조건인데 customer_unique_id를 사용하지 않음')
        related.append(next(c for c in task_conditions if 'customer_unique_id' in c))
    if ('서로 다른 order_id' in text or '서로 다른 주문' in text) and not sql_has_distinct_or_grouped_id(sql, 'order_id'):
        reasons.append('서로 다른 주문 수 조건에 DISTINCT/order_id 사전 그룹 근거가 없음')
        related.extend(c for c in task_conditions if '서로 다른' in c and ('order_id' in c or '주문' in c))
    if ('고유 고객' in text or '중복 제거' in text) and 'customer_unique_id' in lower:
        if not sql_has_distinct_or_grouped_id(sql, 'customer_unique_id'):
            reasons.append('고유 고객 조건에 DISTINCT/customer_unique_id 사전 그룹 근거가 없음')
            related.extend(c for c in task_conditions if '고유 고객' in c or '중복 제거' in c)

    tokens = tokenize(sql)
    ctes, bodies, main_start = extract_ctes(tokens)
    scopes = [body for _, body in bodies] + [tokens[main_start:]]
    fanout = []
    for scope in scopes:
        sources = {source for source, _ in source_references(scope)}
        scope_text = ' '.join(token.lower for token in scope)
        if {'order_items', 'order_payments'} <= sources and re.search(r'\b(sum|avg|count)\s*\(', scope_text):
            fanout.append('order_items와 order_payments를 같은 집계 scope에서 결합')
        if {'order_items', 'order_reviews'} <= sources and 'count' in scope_text and 'distinct' not in scope_text:
            fanout.append('order_items와 order_reviews를 같은 count scope에서 DISTINCT 없이 결합')
    reasons.extend(sorted(set(fanout)))

    # Conservative SQLite GROUP BY check for simple final projected columns.
    _, expressions = outer_projection(sql)
    final_tokens = tokens[main_start:]
    group_index = find_top_level(final_tokens, 'group')
    has_aggregate = bool(re.search(r'\b(sum|avg|count|min|max)\s*\(',
                                   ' '.join(t.lower for t in final_tokens)))
    if has_aggregate and group_index is not None:
        group_text = ' '.join(t.lower for t in final_tokens[group_index:])
        for expr in expressions:
            if (len(expr) == 3 and expr[0].kind == 'ident' and expr[1].text == '.'
                    and expr[2].kind == 'ident'):
                reference = f'{expr[0].lower} {expr[1].text} {expr[2].lower}'
                if reference not in group_text:
                    reasons.append(f'집계 SELECT의 단순 열 {expr[0].text}.{expr[2].text}가 GROUP BY에 없음')

    if reasons:
        return [signal('AGGREGATION_GRAIN_RISK', 'medium', '; '.join(dict.fromkeys(reasons)),
                       ' | '.join(dict.fromkeys(related)) or None)], []
    return [], [unverified(
        'AGGREGATION_GRAIN_RISK',
        '검사한 명시 grain·DISTINCT·동일-scope 1:N 패턴에서는 위험을 확인하지 못함; 전체 함수 종속성은 미검증',
    )]


def round_precisions(sql):
    tokens = tokenize(sql)
    precisions = set()
    for index, token in enumerate(tokens[:-1]):
        if token.lower != 'round' or tokens[index + 1].text != '(':
            continue
        close = matching_paren(tokens, index + 1)
        if close is None:
            continue
        args = split_top_level(tokens[index + 2:close])
        if len(args) >= 2 and len(args[1]) == 1 and args[1][0].kind == 'number':
            precisions.add(int(float(args[1][0].text)))
    return precisions


def requested_top_counts(question, task_conditions):
    text = question + ' ' + ' '.join(task_conditions)
    counts = set()
    for pattern in (r'상위\s*(\d+)\s*(?:개|명|곳)', r'\b(\d+)행\b'):
        counts.update(int(value) for value in re.findall(pattern, text))
    return counts


def output_contract_signals(question, task_conditions, sql):
    text = question + ' ' + ' '.join(task_conditions)
    lower = normalized_sql(sql)
    issues, related = [], []
    precision = None
    if '소수점 넷째 자리' in text or '소수 넷째 자리' in text:
        precision = 4
    elif ('소수점 둘째 자리' in text or '소수 둘째 자리' in text
          or '둘째 자리까지' in text):
        precision = 2
    if precision is not None and precision not in round_precisions(sql):
        issues.append(f'ROUND(...,{precision}) 근거 없음')
        related.extend(c for c in task_conditions if '반올림' in c or '둘째 자리' in c or '넷째 자리' in c)
    if ('0~100' in text or '× 100' in text or 'x 100' in text) and not re.search(
            r'(?:100(?:\.0)?\s*\*|\*\s*100(?:\.0)?|/[^,)]*\*\s*100(?:\.0)?)', lower):
        issues.append('0~100 백분율을 위한 ×100 근거 없음')
        related.extend(c for c in task_conditions if '0~100' in c or '× 100' in c or 'x 100' in c)
    if any(word in text for word in ('정렬', '오름차순', '내림차순', '큰 순', '낮은 순')):
        if not re.search(r'\border\s+by\b', lower):
            issues.append('요구된 정렬에 ORDER BY 없음')
            related.extend(c for c in task_conditions if any(
                word in c for word in ('정렬', '오름차순', '내림차순', '큰 순', '낮은 순')))
    for count in requested_top_counts(question, task_conditions):
        has_limit = bool(re.search(rf'\blimit\s+{count}\b', lower))
        has_rank_filter = bool(re.search(rf'\b\w*rank\w*\b\s*<=\s*{count}\b', lower))
        tokens = tokenize(sql)
        _, cte_bodies, main_start = extract_ctes(tokens)
        final_tokens = tokens[main_start:]
        final_sources = source_references(final_tokens)
        one_row_ctes = set()
        for name, body in cte_bodies:
            body_text = ' '.join(t.lower for t in body)
            if (find_top_level(body, 'group') is None
                    and bool(re.search(r'\b(sum|avg|count|min|max)\s*\(', body_text))):
                one_row_ctes.add(name)
        one_row_aggregate = count == 1 and (
            (find_top_level(final_tokens, 'group') is None
             and bool(re.search(r'\b(sum|avg|count|min|max)\s*\(',
                                ' '.join(t.lower for t in final_tokens))))
            or (len(final_sources) == 1 and final_sources[0][0] in one_row_ctes)
        )
        if not has_limit and not has_rank_filter and not one_row_aggregate:
            issues.append(f'상위/행 수 {count} 제한 근거 없음')
    if issues:
        return [signal('OUTPUT_CONTRACT_RISK', 'medium', '; '.join(dict.fromkeys(issues)),
                       ' | '.join(dict.fromkeys(related)) or None)], []
    return [], [unverified(
        'OUTPUT_CONTRACT_RISK',
        '반올림·백분율·정렬·상위 N의 명시 패턴만 검증; 열 의미와 복잡한 tie-break 전체는 미검증',
    )]


def correlated_subquery_signals(sql):
    tokens = tokenize(sql)
    global_aliases = {alias for _, alias in source_references(tokens)}
    evidence = []
    for index, token in enumerate(tokens[:-1]):
        is_exists = token.lower == 'exists' and tokens[index + 1].text == '('
        is_scalar = (token.text == '(' and index + 1 < len(tokens)
                     and tokens[index + 1].lower == 'select'
                     and (index == 0 or tokens[index - 1].lower != 'exists'))
        if not is_exists and not is_scalar:
            continue
        open_index = index + 1 if is_exists else index
        close = matching_paren(tokens, open_index)
        if close is None:
            continue
        body = tokens[open_index + 1:close]
        local_aliases = {alias for _, alias in source_references(body)}
        outer_refs = sorted({qualifier for qualifier, _, _ in qualified_references(body)
                             if qualifier in global_aliases and qualifier not in local_aliases})
        if outer_refs:
            kind = 'EXISTS' if is_exists else 'scalar subquery'
            evidence.append(f'{kind}가 외부 alias {", ".join(outer_refs)} 참조')
    if evidence:
        return [signal(
            'CORRELATED_SUBQUERY_RISK', 'low',
            '; '.join(dict.fromkeys(evidence)) + '; 성능 경고이며 오답 판정 근거가 아님',
        )], []
    return [], []


def validate_candidate(question, task_conditions, schema, sql):
    """Return answer-free signals. Do not add grades/selections to this signature."""
    if not isinstance(sql, str) or not sql.strip():
        return {
            'signals': [],
            'unverified': [unverified(name, '후보 SQL이 없어 정적 검증 불가') for name in SIGNALS],
        }
    checks = (
        lambda: unknown_scope_signals(sql, schema),
        lambda: required_predicate_signals(task_conditions, schema, sql),
        lambda: required_entity_signals(question, task_conditions, sql),
        lambda: join_row_preservation_signals(task_conditions, sql),
        lambda: aggregate_grain_signals(question, task_conditions, schema, sql),
        lambda: output_contract_signals(question, task_conditions, sql),
        lambda: correlated_subquery_signals(sql),
    )
    findings, notes = [], []
    for check in checks:
        new_findings, new_notes = check()
        findings.extend(new_findings)
        notes.extend(new_notes)
    return {'signals': findings, 'unverified': notes}


def load_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def load_jsonl(path):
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


def generate_validations(model_inputs, schema, candidates):
    items = {item['id']: item for item in model_inputs.get('items') or []}
    validations = []
    for candidate in sorted(candidates, key=lambda row: (row['question_position'], row['candidate_index'])):
        question_id = candidate['question_id']
        if question_id not in items:
            raise ValueError(f'model_inputs에 없는 문항: {question_id}')
        item = items[question_id]
        result = validate_candidate(
            item['question'], list(item.get('task_conditions') or []), schema, candidate.get('sql')
        )
        risk_vector = {
            severity: sum(finding['severity'] == severity for finding in result['signals'])
            for severity in ('high', 'medium', 'low')
        }
        validations.append({
            'question_id': question_id,
            'candidate_index': candidate['candidate_index'],
            'signals': result['signals'],
            'unverified': result['unverified'],
            'signal_count': len(result['signals']),
            'risk_vector': risk_vector,
            'risk_score': sum(SEVERITY_WEIGHT[finding['severity']] for finding in result['signals']),
        })
    return validations


def load_routing(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return {row['question_id']: row for row in csv.DictReader(stream)}


def grade_status(scored, candidate_index):
    return (scored.get('candidate_grades', {}).get(f'C{candidate_index}') or {}).get('status')


def severity_tuple(record):
    vector = record['risk_vector']
    return vector['high'], vector['medium'], vector['low'], record['candidate_index']


def risk_tuple(record):
    vector = record['risk_vector']
    # Low currently means performance-only CORRELATED_SUBQUERY_RISK and must not
    # change correctness ranking.
    return vector['high'], vector['medium']


def attach_shadow_evaluation(validations, candidates, scoring, routing):
    """Join grades/selections only after answer-free validation is complete."""
    scored_by_id = {row['id']: row for row in scoring.get('results') or []}
    candidate_by_key = {(row['question_id'], row['candidate_index']): row for row in candidates}
    for record in validations:
        key = (record['question_id'], record['candidate_index'])
        scored = scored_by_id[record['question_id']]
        candidate = candidate_by_key[key]
        selected = scored.get('majority', {}).get('selected_candidate_index')
        record['execution_status'] = candidate.get('status')
        record['evaluation_status'] = grade_status(scored, record['candidate_index'])
        record['current_majority_selected'] = record['candidate_index'] == selected
        record['routing_route'] = routing.get(record['question_id'], {}).get('route')
    return validations


def signal_names(record):
    return {finding['signal'] for finding in record['signals']}


def evaluation_counts(records):
    statuses = ('pass', 'fail', 'candidate_failed')
    return {status: sum(row.get('evaluation_status') == status for row in records) for status in statuses}


def build_summary(validations, scoring, source_paths):
    by_signal = {}
    for name in SIGNALS:
        with_signal = [row for row in validations if name in signal_names(row)]
        without_signal = [row for row in validations if name not in signal_names(row)]
        by_signal[name] = {
            'candidate_count': len(with_signal),
            'with_signal': evaluation_counts(with_signal),
            'without_signal': evaluation_counts(without_signal),
        }
    pass_total = sum(row['evaluation_status'] == 'pass' for row in validations)
    fail_total = sum(row['evaluation_status'] == 'fail' for row in validations)
    more_in_wrong = []
    for name, stats in by_signal.items():
        pass_count = stats['with_signal']['pass']
        fail_count = stats['with_signal']['fail']
        pass_rate = pass_count / pass_total if pass_total else 0
        fail_rate = fail_count / fail_total if fail_total else 0
        if fail_rate > pass_rate:
            more_in_wrong.append({
                'signal': name,
                'pass_candidates_with_signal': pass_count,
                'fail_candidates_with_signal': fail_count,
                'pass_rate': round(pass_rate, 6),
                'fail_rate': round(fail_rate, 6),
                'fail_minus_pass_rate': round(fail_rate - pass_rate, 6),
            })
    selected_with_risk = []
    warned_wrong = []
    false_positives = []
    for row in validations:
        names = sorted(signal_names(row))
        item = {'question_id': row['question_id'], 'candidate_index': row['candidate_index'],
                'signals': names, 'risk_score': row['risk_score']}
        if row['current_majority_selected'] and names:
            selected_with_risk.append(item)
            if row['evaluation_status'] == 'fail':
                warned_wrong.append(item)
        if row['evaluation_status'] == 'pass' and names:
            false_positives.append(item)

    scored_by_id = {row['id']: row for row in scoring.get('results') or []}
    by_question = defaultdict(list)
    for row in validations:
        by_question[row['question_id']].append(row)
    reranked = []
    for question_id, rows in by_question.items():
        valid = [row for row in rows if row['execution_status'] == 'valid']
        selected = scored_by_id[question_id].get('majority', {}).get('selected_candidate_index')
        if not valid or selected is None:
            continue
        best = min(valid, key=lambda row: (risk_tuple(row), row['candidate_index']))
        current = next((row for row in valid if row['candidate_index'] == selected), None)
        if (current is not None and best['candidate_index'] != selected
                and risk_tuple(best) < risk_tuple(current)):
            reranked.append({
                'question_id': question_id,
                'current_candidate_index': selected,
                'current_risk_vector': current['risk_vector'],
                'current_evaluation': current['evaluation_status'],
                'shadow_candidate_index': best['candidate_index'],
                'shadow_risk_vector': best['risk_vector'],
                'shadow_evaluation': best['evaluation_status'],
            })

    no_signal = [row for row in validations if not row['signals']]
    any_signal = [row for row in validations if row['signals']]
    performance_only_false_positives = [
        item for item in false_positives if item['signals'] == ['CORRELATED_SUBQUERY_RISK']
    ]
    correctness_false_positives = [
        item for item in false_positives if item['signals'] != ['CORRELATED_SUBQUERY_RISK']
    ]
    return {
        'analysis': 'answer-free static/semantic validator followed by post-hoc shadow evaluation',
        'validator_inputs': ['question', 'task_conditions', 'schema', 'candidate_sql'],
        'validator_excluded_inputs': ['gold_sql', 'evaluation_pass', 'pass_fail',
                                      'selected_candidate_index'],
        'candidate_count': len(validations),
        'question_count': len(by_question),
        'source_files': {path.name: {'sha256': sha256(path), 'bytes': path.stat().st_size}
                         for path in source_paths},
        'overall': {
            'candidates_with_any_signal': len(any_signal),
            'candidates_without_signal': len(no_signal),
            'with_any_signal': evaluation_counts(any_signal),
            'without_signal': evaluation_counts(no_signal),
        },
        'signals': by_signal,
        'signals_more_common_in_fail_candidates': more_in_wrong,
        'current_selected_sql_with_risk': selected_with_risk,
        'wrong_selection_warned_before_grading': warned_wrong,
        'false_positive_pass_candidates': false_positives,
        'false_positive_breakdown': {
            'performance_warning_only': performance_only_false_positives,
            'correctness_related_signal': correctness_false_positives,
        },
        'candidate_rank_could_change': reranked,
        'ranking_policy': ('valid execution candidates only; lexicographically minimize '
                           '(high_count, medium_count), then candidate_index; low performance-only '
                           'signals do not change correctness ranking; shadow only'),
    }


def write_csv(path, validations):
    fields = [
        'question_id', 'candidate_index', 'execution_status', 'evaluation_status',
        'current_majority_selected', 'routing_route', 'signal_count', 'high_count',
        'medium_count', 'low_count', 'risk_score', 'signals', 'unverified',
    ]
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for record in validations:
            writer.writerow({
                'question_id': record['question_id'],
                'candidate_index': record['candidate_index'],
                'execution_status': record['execution_status'],
                'evaluation_status': record['evaluation_status'],
                'current_majority_selected': record['current_majority_selected'],
                'routing_route': record['routing_route'],
                'signal_count': record['signal_count'],
                'high_count': record['risk_vector']['high'],
                'medium_count': record['risk_vector']['medium'],
                'low_count': record['risk_vector']['low'],
                'risk_score': record['risk_score'],
                'signals': json.dumps(record['signals'], ensure_ascii=False, separators=(',', ':')),
                'unverified': json.dumps(record['unverified'], ensure_ascii=False, separators=(',', ':')),
            })


def report_list(items, formatter, empty='없음'):
    if not items:
        return [empty]
    return [f'- {formatter(item)}' for item in items]


def build_report(summary, validations):
    overall = summary['overall']
    lines = [
        '# A4 후보 검증기 shadow mode 보고서', '',
        '검증기는 질문, `task_conditions`, 스키마, 후보 SQL만으로 먼저 신호를 생성했다. '
        '정답 SQL, 사후 pass/fail, 기존 선택 후보는 검증 함수에 전달하지 않았다. '
        '147개 후보의 신호 생성이 끝난 뒤에만 `scoring.json`과 기존 선택을 결합했다.', '',
        '후보 SQL을 실행하지 않았고 모델도 호출하지 않았다. 기존 선택·라우팅과 입력 결과 파일은 변경하지 않았다.', '',
        '## 전체 집계', '',
        f'- 문항: {summary["question_count"]}',
        f'- 후보: {summary["candidate_count"]}',
        f'- 신호가 하나 이상인 후보: {overall["candidates_with_any_signal"]}',
        f'- 신호가 없는 후보: {overall["candidates_without_signal"]}',
        f'- 신호 있음 — pass {overall["with_any_signal"]["pass"]}, fail {overall["with_any_signal"]["fail"]}, '
        f'candidate_failed {overall["with_any_signal"]["candidate_failed"]}',
        f'- 신호 없음 — pass {overall["without_signal"]["pass"]}, fail {overall["without_signal"]["fail"]}, '
        f'candidate_failed {overall["without_signal"]["candidate_failed"]}', '',
        '## 신호별 후보·채점 집계', '',
        '| signal | 후보 수 | 신호 있음 pass/fail/failed | 신호 없음 pass/fail/failed |',
        '|---|---:|---:|---:|',
    ]
    for name in SIGNALS:
        stats = summary['signals'][name]
        present, absent = stats['with_signal'], stats['without_signal']
        lines.append(
            f'| `{name}` | {stats["candidate_count"]} | '
            f'{present["pass"]}/{present["fail"]}/{present["candidate_failed"]} | '
            f'{absent["pass"]}/{absent["fail"]}/{absent["candidate_failed"]} |'
        )
    lines.extend(['', '## 오답 후보에서 더 흔한 신호', ''])
    lines.extend(report_list(
        summary['signals_more_common_in_fail_candidates'],
        lambda item: (f'`{item["signal"]}`: pass 후보 발생률 {item["pass_rate"]:.1%}, '
                      f'fail 후보 발생률 {item["fail_rate"]:.1%}, 차이 {item["fail_minus_pass_rate"]:.1%}'),
    ))
    lines.extend(['', '## 기존 선택에 대한 shadow 관찰', '',
                  f'- 현재 선택 SQL에 신호가 있었던 문항 수: '
                  f'{len(summary["current_selected_sql_with_risk"])}',
                  f'- 오답 선택을 사전에 경고할 수 있었던 문항 수: '
                  f'{len(summary["wrong_selection_warned_before_grading"])}',
                  f'- 신호 기반 순위가 바뀔 수 있었던 문항 수: '
                  f'{len(summary["candidate_rank_could_change"])}', '',
                  '오답 선택 경고:', ''])
    lines.extend(report_list(
        summary['wrong_selection_warned_before_grading'],
        lambda item: f'`{item["question_id"]}` C{item["candidate_index"]}: {", ".join(item["signals"])}',
    ))
    lines.extend(['', '순위 변경 가능 문항:', ''])
    lines.extend(report_list(
        summary['candidate_rank_could_change'],
        lambda item: (f'`{item["question_id"]}` C{item["current_candidate_index"]} '
                      f'({item["current_evaluation"]}) → C{item["shadow_candidate_index"]} '
                      f'({item["shadow_evaluation"]})'),
    ))
    lines.extend(['', '## 정답 후보 false positive', '',
                  f'pass 후보 중 신호가 하나 이상인 후보 수: '
                  f'{len(summary["false_positive_pass_candidates"])}',
                  f'- 상관 서브쿼리 성능 경고만 있는 pass 후보: '
                  f'{len(summary["false_positive_breakdown"]["performance_warning_only"])}',
                  f'- 정확성 관련 신호가 있는 pass 후보: '
                  f'{len(summary["false_positive_breakdown"]["correctness_related_signal"])}', ''])
    lines.extend(report_list(
        summary['false_positive_pass_candidates'],
        lambda item: f'`{item["question_id"]}` C{item["candidate_index"]}: {", ".join(item["signals"])}',
    ))

    focus_ids = ('hard-004', 'hard-012', 'hard-015', 'bird-012', 'ksj-001')
    focus = [row for row in validations if row['question_id'] in focus_ids]
    lines.extend(['', '## 지정 문항 사후 확인', '',
                  '아래 ID는 규칙 내부에서 사용하지 않았고, 전체 147개 후보 검증 후 결과 확인에만 사용했다.', '',
                  '| 문항 | 후보 | 채점 | 신호 |', '|---|---:|---|---|'])
    for row in focus:
        names = ', '.join(f'`{name}`' for name in sorted(signal_names(row))) or '없음'
        lines.append(f'| `{row["question_id"]}` | C{row["candidate_index"]} | '
                     f'{row["evaluation_status"]} | {names} |')

    lines.extend(['', '## 한계', '',
                  '- 외부 패키지 없이 구현한 보수적 SQLite 토큰/스코프 분석이다. qualified column과 CTE 투영 열은 검사하지만, unqualified column과 모든 derived-subquery 열 계보는 `unverified`로 둔다.',
                  '- 자연어 조건은 명시적인 상태·날짜·NULL·식별자·반올림·정렬·상위 N 패턴만 추출한다. 문자열 존재만으로 의미 동치를 인정하지 않으며, 열 rename 때문에 직접 predicate를 증명하지 못한 경우 경고 대신 `unverified`로 둔다.',
                  '- `CORRELATED_SUBQUERY_RISK`는 성능 경고일 뿐 오답 신호가 아니다. 실제 비용은 실행계획 없이 판단하지 않는다.',
                  '- false positive와 순위 변경은 49문항 1회 저장 결과의 사후 분석이다. 선택 정책 변경 근거로 바로 사용하면 안 된다.',
                  '- risk ranking은 설명을 위한 shadow 규칙이며 기존 선택·라우팅 결과를 변경하지 않는다.', ''])
    return '\n'.join(lines)


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-dir', type=Path, default=DEFAULT_RUN_DIR)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    run_dir = (ROOT / args.run_dir).resolve() if not args.run_dir.is_absolute() else args.run_dir
    model_path, schema_path = ROOT / MODEL_INPUTS, ROOT / SCHEMA
    candidate_path = run_dir / 'candidates.jsonl'
    scoring_path = run_dir / 'scoring.json'
    routing_path = run_dir / 'routing-analysis.csv'
    source_paths = [model_path, schema_path, candidate_path, scoring_path, routing_path]
    try:
        missing = [str(path) for path in source_paths if not path.is_file()]
        if missing:
            raise ValueError('입력 파일이 없습니다: ' + ', '.join(missing))

        # Phase 1: answer-free validation. Do not load scoring/routing before this completes.
        model_inputs = load_json(model_path)
        schema = load_json(schema_path)
        candidates = load_jsonl(candidate_path)
        validations = generate_validations(model_inputs, schema, candidates)
        if len(validations) != 147:
            raise ValueError(f'후보가 147개가 아닙니다: {len(validations)}')

        # Phase 2: post-hoc shadow analysis.
        scoring = load_json(scoring_path)
        routing = load_routing(routing_path)
        attach_shadow_evaluation(validations, candidates, scoring, routing)
        summary = build_summary(validations, scoring, source_paths)

        write_csv(run_dir / OUTPUT_NAMES[0], validations)
        (run_dir / OUTPUT_NAMES[1]).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8'
        )
        (run_dir / OUTPUT_NAMES[2]).write_text(
            build_report(summary, validations), encoding='utf-8'
        )
        print(json.dumps(summary['overall'], ensure_ascii=False, indent=2))
        for name in OUTPUT_NAMES:
            print(run_dir / name)
    except (OSError, ValueError) as exc:
        print(f'오류: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
