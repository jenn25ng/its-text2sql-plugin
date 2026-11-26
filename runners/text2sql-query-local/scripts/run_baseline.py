"""SQL 테스트셋으로 LLM이 만든 SQL을 채점한다. Ossie YAML은 requirements-b4.txt 필요.

모델에게는 질문, 문항 조건(task_conditions), 전체 스키마(DDL)만 준다.
정답 SQL·정답 결과·note·채점 기준은 채점에만 쓰고 모델에게 주지 않는다.

예시
  # 모델에게 실제로 가는 입력만 확인 (API 호출 없음)
  python3 scripts/run_baseline.py --print-prompt bang-001
  # 기준선(E0) 실행
  OPENAI_API_KEY=... python3 scripts/run_baseline.py --model gpt-4o-mini --experiment E0
  # 리더가 기준선을 만들어 커밋 (실험들이 비교하는 기준 파일)
  python3 scripts/run_baseline.py --model gpt-4o-mini --experiment E0 --out experiments/baseline/E0.json
  # 실험: 기준선 파일의 모델·평가셋을 그대로 쓰고, 한 가지만 바꾼 뒤 기준선과 자동 비교
  python3 scripts/run_baseline.py --experiment B1 --extra-context my_dictionary.md
  python3 scripts/run_baseline.py --experiment A1 --model gpt-4o
  python3 scripts/run_baseline.py --experiment A2 --examples my_examples.md
  python3 scripts/run_baseline.py --experiment A3 --decompose
  python3 scripts/run_baseline.py --experiment A4 --candidates 5
  python3 scripts/run_baseline.py --experiment B4 --retrieve-from my_dictionary.md --top-k 3
  python3 scripts/run_baseline.py --experiment B4 --retrieve-from experiments/inputs/B4/olist.ossie.yaml --top-k 3
  python3 scripts/run_baseline.py --experiment A5 --repair 2
"""
import argparse
import datetime as dt
import hashlib
import itertools
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASET = 'evals/combined/study-v0.1.json'
BASELINE_FILE = 'experiments/baseline/E0.json'
SCHEMA_FILE = 'evals/combined/schema.snapshot.json'
TABLE_ORDER = ['orders', 'customers', 'order_items', 'order_payments', 'order_reviews',
               'products', 'sellers', 'product_category_name_translation']
MODEL_FIELDS = ('id', 'question_type', 'question', 'task_conditions')

SYSTEM_PROMPT = (
    '너는 SQLite용 SQL을 작성한다. 주어진 스키마와 조건만 사용해 질문에 답하는 SELECT 문 하나를 만든다. '
    'SQLite에서 실행되는 문법만 쓰고, 설명 없이 ```sql 코드 블록 하나만 출력한다.'
)
PLAN_SYSTEM_PROMPT = (  # A3 문제 쪼개기: 1단계는 계획만 쓴다
    '너는 SQLite용 SQL을 설계한다. 아직 SQL은 쓰지 말고 아래 순서로 짧게 계획만 쓴다. '
    '1) 쓸 테이블 2) 조인 키 3) 필터(기간·상태 등) 4) 집계 단위와 계산식 5) 정렬·개수 제한.'
)
REPAIR_SYSTEM_PROMPT = (  # A5 실행 후 고치기: 실행 결과(오류·시간 초과·0행)만 보고 다시 쓴다
    SYSTEM_PROMPT + ' 앞에서 만든 SQL을 실제로 실행해 본 결과가 함께 주어진다. 문제를 고친 SELECT 문 하나를 다시 만든다.'
)


# 모델 입력 -----------------------------------------------------------------

def load_dataset(path):
    return json.loads((ROOT / path).read_text(encoding='utf-8'))


def schema_ddl():
    ddl = json.loads((ROOT / SCHEMA_FILE).read_text(encoding='utf-8'))['ddl']
    names = [t for t in TABLE_ORDER if t in ddl] + sorted(t for t in ddl if t not in TABLE_ORDER)
    return '\n\n'.join(ddl[t] + ';' for t in names)


def model_input(item):
    """시험받는 모델이 볼 수 있는 필드만 꺼낸다."""
    mi = item.get('model_input') or {}
    return {
        'id': item['id'],
        'question_type': item['question_type'],
        'question': mi.get('question', item['question']),
        'task_conditions': list(mi.get('task_conditions', [])),
    }


def build_prompt(item, extra_context='', examples='', schema_text=None):
    mi = model_input(item)
    parts = ['## 스키마 (SQLite)', schema_text if schema_text is not None else schema_ddl()]
    if extra_context:
        parts += ['## 추가 정보', extra_context.strip()]
    if examples:
        parts += ['## 예시', examples.strip()]
    parts += ['## 질문', mi['question']]
    if mi['task_conditions']:
        parts += ['## 반드시 지킬 조건'] + [f'- {c}' for c in mi['task_conditions']]
    return '\n\n'.join(parts)


def export_inputs(dataset, out_path):
    data = {
        'description': '시험받는 모델에게 주는 입력만 담은 파일. 정답·채점 정보는 없음. 스키마는 schema.snapshot.json의 ddl.',
        'schema_source': SCHEMA_FILE,
        'items': [model_input(x) for x in dataset],
    }
    Path(out_path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


# 모델 호출 -----------------------------------------------------------------

def call_openai(model, prompt, timeout=120, temperature=0, system=SYSTEM_PROMPT):
    key = os.environ.get('OPENAI_API_KEY')
    if not key:
        raise SystemExit('OPENAI_API_KEY 환경 변수가 필요합니다.')
    body = json.dumps({'model': model, 'temperature': temperature,
                       'messages': [{'role': 'system', 'content': system},
                                    {'role': 'user', 'content': prompt}]}).encode()
    req = urllib.request.Request('https://api.openai.com/v1/chat/completions', data=body,
                                 headers={'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read())
    return data['choices'][0]['message']['content'], data.get('usage', {})


def extract_sql(text):
    m = re.search(r'```(?:sql)?\s*(.*?)```', text, re.S | re.I)
    sql = (m.group(1) if m else text).strip()
    return sql.rstrip(';').strip()


# 실행 (읽기 전용·시간·행 제한) ------------------------------------------------

ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}


def connect(db):
    con = sqlite3.connect((ROOT / db).resolve().as_uri() + '?mode=ro', uri=True)
    if hasattr(con, 'enable_load_extension'):
        con.enable_load_extension(False)
    con.execute('PRAGMA query_only=ON')

    def authorize(action, arg1, arg2, dbname, source):
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() == 'load_extension':
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK if action in ALLOWED else sqlite3.SQLITE_DENY
    con.set_authorizer(authorize)
    return con


def execute(con, sql, timeout_s=10, max_rows=1000):
    if ';' in sql.strip().rstrip(';'):
        return None, None, '여러 문장은 실행하지 않음'
    started = time.monotonic()
    con.set_progress_handler(lambda: int(time.monotonic() - started > timeout_s), 1000)
    try:
        cur = con.execute(sql)
        cols = [c[0] for c in cur.description or []]
        rows = [list(r) for r in cur.fetchmany(max_rows + 1)]
        if len(rows) > max_rows:
            return cols, rows[:max_rows], f'결과가 {max_rows}행을 넘음'
        return cols, rows, None
    except sqlite3.Error as e:
        return None, None, f'실행 오류: {e}'
    finally:
        con.set_progress_handler(None, 0)


# 채점: SQL 문장이 아니라 실행 결과로 비교 ---------------------------------------

def _same(a, b, tol):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(a - b) <= tol
    return a == b


def _rows_equal(exp, got, ordered, tol):
    if len(exp) != len(got):
        return False
    if ordered:
        return all(all(_same(x, y, tol) for x, y in zip(e, g)) for e, g in zip(exp, got))
    remaining = list(got)
    for e in exp:
        hit = next((i for i, g in enumerate(remaining) if all(_same(x, y, tol) for x, y in zip(e, g))), None)
        if hit is None:
            return False
        remaining.pop(hit)
    return True


def compare(item, got_cols, got_rows):
    """정답 결과와 같은지. 열 이름은 보지 않고, 열 순서가 달라도 값이 맞으면 인정."""
    exp_rows = item['expected_rows']
    rule = item.get('comparison', {})
    # 정렬을 요구하지 않는다고 명시한 경우만 순서 무시 (예: 'any'). 'required'나 정렬 설명이 있으면 순서를 봄
    ordered = str(rule.get('row_order', 'required')).strip().lower() not in ('any', 'ignored', 'not_required', 'unordered')
    tol = float(rule.get('numeric_abs_tolerance', 1e-4))
    n = len(item.get('expected_columns') or (exp_rows[0] if exp_rows else []))
    if got_cols is None:
        return False, '실행 실패'
    if len(got_cols) != n:
        return False, f'열 수가 다름 (정답 {n}개, 답안 {len(got_cols)}개)'
    if len(got_rows) != len(exp_rows):
        return False, f'행 수가 다름 (정답 {len(exp_rows)}행, 답안 {len(got_rows)}행)'
    for perm in itertools.permutations(range(n)) if n <= 6 else [tuple(range(n))]:
        if _rows_equal(exp_rows, [[r[i] for i in perm] for r in got_rows], ordered, tol):
            return True, '일치' if perm == tuple(range(n)) else '일치 (열 순서만 다름)'
    return False, '값이 다름'


# 실행 루프 -----------------------------------------------------------------

def add_usage(total, usage):
    for k, v in (usage or {}).items():
        if isinstance(v, (int, float)):
            total[k] = total.get(k, 0) + v
    return total


def split_chunks(text):
    """B4: 마크다운 제목(#) 단위로 조각을 나눈다."""
    chunks, cur = [], []
    for line in text.splitlines():
        if line.startswith('#') and cur:
            chunks.append('\n'.join(cur).strip())
            cur = []
        cur.append(line)
    if cur:
        chunks.append('\n'.join(cur).strip())
    return [c for c in chunks if c]


def _words(text):
    return {w.lower() for w in re.findall(r'[A-Za-z_][A-Za-z0-9_]+|[가-힣]{2,}', text)}


def retrieve(chunks, item, top_k=3):
    """B4: 질문·문항 조건과 겹치는 낱말이 많은 조각 top_k개 (같으면 앞 조각)."""
    mi = model_input(item)
    q = _words(mi['question'] + ' ' + ' '.join(mi['task_conditions']))
    scored = sorted(enumerate(chunks), key=lambda x: (-len(q & _words(x[1])), x[0]))
    return [c for _, c in scored[:top_k]]


def load_retrieval_source(path):
    """YAML is parsed into chunks in memory; legacy Markdown still works."""
    path = Path(path)
    if path.suffix.lower() in ('.yaml', '.yml'):
        from ossie_context import load_ossie
        source = load_ossie(path)
        return {'chunks': [c.text for c in source.chunks], 'manifest': source.manifest,
                'metadata': {c.text: {'id': c.id, 'source_pointer': c.source_pointer}
                             for c in source.chunks}}
    raw = path.read_bytes()
    chunks = split_chunks(raw.decode('utf-8'))
    if not chunks:
        raise ValueError('검색 자료가 비어 있습니다.')
    return {'chunks': chunks, 'manifest': {
        'format': 'markdown', 'source': str(path),
        'source_sha256': hashlib.sha256(raw).hexdigest(), 'chunk_count': len(chunks)},
        'metadata': {}}


def retrieval_details(picked, item, metadata=None):
    mi = model_input(item)
    words = _words(mi['question'] + ' ' + ' '.join(mi['task_conditions']))
    details = []
    for text in picked:
        matched = sorted(words & _words(text))
        details.append({**(metadata or {}).get(text, {'id': text.splitlines()[0][:80]}),
                        'score': len(matched), 'matched_terms': matched,
                        'text_sha256': hashlib.sha256(text.encode()).hexdigest()})
    return details


def write_retrieval_preview(source, dataset, path, top_k):
    """Only public model inputs and retrieval provenance; no generation/scoring."""
    path = Path(path)
    if path.resolve() == (ROOT / source['manifest']['source']).resolve():
        raise ValueError('검색 미리보기로 지식 원본을 덮어쓸 수 없습니다.')
    items = []
    for item in dataset:
        if item['question_type'] != 'sql':
            continue
        picked = retrieve(source['chunks'], item, top_k)
        prompt = build_prompt(item, '\n\n'.join(picked))
        items.append({'id': item['id'],
                      'retrieved': retrieval_details(picked, item, source['metadata']),
                      'context_characters': len('\n\n'.join(picked)),
                      'prompt_sha256': hashlib.sha256(prompt.encode()).hexdigest()})
    output = {'description': '검색 미리보기; 모델 호출·SQL 생성·성능 평가를 실행하지 않음',
              'top_k': top_k, 'source': source['manifest'], 'items': items}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'검색 미리보기: {path} (SQL {len(items)}문항, 모델 호출 없음)')


def result_key(rows):
    """A4: 실행 결과가 같은 후보끼리 묶기 위한 키 (행 순서 무시, 숫자는 소수 4자리)."""
    norm = [tuple(round(v, 4) if isinstance(v, float) else v for v in r) for r in rows]
    return json.dumps(sorted(norm, key=repr), ensure_ascii=False, default=str)


def pick_by_vote(con, raws):
    """A4: 후보 SQL을 실행해 결과가 가장 많이 겹치는 묶음의 첫 후보를 고른다."""
    groups, first = {}, None
    for raw in raws:
        sql = extract_sql(raw)
        first = first or sql
        cols, rows, err = execute(con, sql)
        if not err:
            groups.setdefault(result_key(rows), []).append(sql)
    if not groups:
        return first, {'candidates': len(raws), 'agreeing': 0}
    best = max(groups.values(), key=len)  # 동률이면 먼저 나온 묶음
    return best[0], {'candidates': len(raws), 'agreeing': len(best)}


def execution_problem(err, rows):
    """A5: 다시 쓰게 할 실행 문제. 정답과 비교하지 않고, 생성 SQL을 실행한 결과만 본다."""
    if err:
        return '실행 제한 10초를 넘겨 중단됨' if 'interrupted' in err else err
    if not rows:
        return '결과가 0행'
    return None


def repair_prompt(prompt, sql, problem):
    return (prompt + '\n\n## 앞에서 만든 SQL\n```sql\n' + sql + '\n```'
            + '\n\n## 실행해 본 결과\n' + problem
            + '\n\n위 문제가 생기지 않도록 질문과 조건에 맞는 SQL을 다시 작성한다.')


def run(dataset, generate, db='data/olist.db', extra_context='', examples='',
        candidates=1, decompose=False, chunks=None, top_k=3, repair=0,
        chunk_metadata=None, show_progress=False, schema_text=None):
    """generate(prompt, temperature=0, system=None) -> (모델 답, usage)"""
    con = connect(db)
    results = []
    for index, item in enumerate(dataset, start=1):
        question = model_input(item)['question']
        if show_progress:
            print(f"\n[{index}/{len(dataset)}] {item['id']} · 질문: {question}", flush=True)
        if item['question_type'] != 'sql':
            result = {'id': item['id'], 'question_type': item['question_type'], 'status': 'manual'}
            results.append(result)
            if show_progress:
                print(f"[{index}/{len(dataset)}] {item['id']} · 수동 채점 문항", flush=True)
            continue
        info, usage = {}, {}
        calls = 0
        context = extra_context
        if chunks is not None:
            retrieval_started = time.monotonic()
            picked = retrieve(chunks, item, top_k)
            context = '\n\n'.join(picked)
            info['retrieved'] = [c.splitlines()[0][:80] for c in picked]
            info['retrieval'] = retrieval_details(picked, item, chunk_metadata)
            info['retrieval_seconds'] = round(time.monotonic() - retrieval_started, 6)
        prompt = build_prompt(item, context, examples, schema_text=schema_text)
        t0 = time.monotonic()
        try:
            if decompose:
                calls += 1
                plan, u = generate(prompt, system=PLAN_SYSTEM_PROMPT)
                add_usage(usage, u)
                info['plan'] = plan.strip()
                prompt = prompt + '\n\n## 계획 (먼저 세운 것)\n' + plan.strip()
            if candidates > 1:
                raws = []
                for _ in range(candidates):
                    calls += 1
                    raw, u = generate(prompt, temperature=0.7)
                    add_usage(usage, u)
                    raws.append(raw)
                sql, vote = pick_by_vote(con, raws)
                info['vote'] = vote
            else:
                calls += 1
                raw, u = generate(prompt)
                add_usage(usage, u)
                sql = extract_sql(raw)
            cols, rows, err = execute(con, sql)
            for _ in range(repair):
                problem = execution_problem(err, rows)
                if not problem:
                    break
                calls += 1
                record = {'problem': problem, 'previous_sql': sql}
                info.setdefault('repairs', []).append(record)
                try:
                    raw, u = generate(repair_prompt(prompt, sql, problem), system=REPAIR_SYSTEM_PROMPT)
                except Exception as e:  # 고치기 호출이 실패하면 앞의 SQL과 실행 결과를 그대로 채점
                    record['call_error'] = str(e)
                    break
                add_usage(usage, u)
                sql = extract_sql(raw)
                cols, rows, err = execute(con, sql)
        except Exception as e:  # 호출 실패도 기록하고 다음 문항으로
            result = {'id': item['id'], 'question_type': 'sql', 'difficulty': item.get('difficulty', ''),
                      'status': 'error', 'executed': False, 'reason': f'모델 호출 실패: {e}',
                      'calls': calls, 'seconds': round(time.monotonic() - t0, 2),
                      'usage': usage, 'usage_unknown': True, **info}
            results.append(result)
            if show_progress:
                print(f"[{index}/{len(dataset)}] {item['id']} · SQL 실행: 실패 · 채점: 오류 ({result['reason']}) · {result['seconds']:.2f}초", flush=True)
            continue
        ok, reason = compare(item, cols, rows) if not err else (False, err)
        result = {'id': item['id'], 'question_type': 'sql', 'difficulty': item.get('difficulty', ''),
                  'status': 'pass' if ok else 'fail', 'executed': err is None,
                  'reason': reason, 'generated_sql': sql, 'columns': cols,
                  'rows_preview': (rows or [])[:5], 'seconds': round(time.monotonic() - t0, 2),
                  'calls': calls, 'usage': usage, 'failure_type': '', **info}
        results.append(result)
        if show_progress:
            execution = '성공' if result['executed'] else f"실패 ({reason})"
            grade = '정답' if ok else '오답'
            print(f"[{index}/{len(dataset)}] {item['id']} · SQL 실행: {execution} · 채점: {grade} ({reason}) · {result['seconds']:.2f}초", flush=True)
    con.close()
    return results


def compare_to_baseline(results, baseline):
    """기준선 대비 새로 맞힌 문항·새로 틀린 문항."""
    base = {r['id']: r['status'] for r in baseline['results']}
    now = {r['id']: r['status'] for r in results}
    common = [i for i in now if i in base]
    return {'baseline_run_at': baseline.get('run_at'),
            'new_pass': [i for i in common if now[i] == 'pass' and base[i] != 'pass'],
            'new_fail': [i for i in common if now[i] != 'pass' and base[i] == 'pass'],
            'not_in_baseline': [i for i in now if i not in base]}


def metrics(results):
    """평가지표: 주 지표는 실행 정확도(EX), 나머지는 해석용 보조 지표."""
    sql = [r for r in results if r['question_type'] == 'sql']
    m = {'ex_passed': sum(r['status'] == 'pass' for r in sql), 'sql_total': len(sql),
         'executed': sum(bool(r.get('executed')) for r in sql),
         'by_difficulty': {},
         'calls': sum(r.get('calls', 0) for r in sql),
         'total_tokens': sum((r.get('usage') or {}).get('total_tokens', 0) for r in sql),
         'usage_unknown_calls': sum(bool(r.get('usage_unknown')) for r in sql),
         'seconds': round(sum(r.get('seconds', 0) for r in sql), 1),
         'manual': [r['id'] for r in results if r['question_type'] != 'sql']}
    for level in ('simple', 'moderate', 'challenging'):
        group = [r for r in sql if r.get('difficulty') == level]
        if group:
            m['by_difficulty'][level] = [sum(r['status'] == 'pass' for r in group), len(group)]
    return m


def summarize(results):
    m = metrics(results)
    lines = [f"{r['id']:10} {r['status']:6} {r.get('reason', '')}" for r in results]
    lines.append(f"실행 정확도(EX): {m['ex_passed']} / {m['sql_total']}  ← 주 지표")
    lines.append(f"실행 성공: {m['executed']} / {m['sql_total']}  (오류 없이 실행된 SQL, 결과가 틀려도 포함)")
    for level, (ok, n) in m['by_difficulty'].items():
        lines.append(f'  {level:12} {ok} / {n}')
    lines.append(f"비용: 호출 {m['calls']}회 · 토큰 {m['total_tokens']:,} · {m['seconds']}초")
    if m['usage_unknown_calls']:
        lines.append(f"토큰 합계는 확인된 사용량만 포함 · 사용량 미확인 호출 {m['usage_unknown_calls']}회")
    if m['manual']:
        lines.append(f"사람 채점: {', '.join(m['manual'])} (되묻기 통과 여부·스키마 설명 충족률)")
    return '\n'.join(lines)


def judge(vs):
    """기준선 대비 판정. 문항이 적어 퍼센트 대신 문항 단위로 본다."""
    if vs['new_pass'] and not vs['new_fail']:
        return '개선'
    if vs['new_fail'] and not vs['new_pass']:
        return '악화'
    if vs['new_pass'] and vs['new_fail']:
        return '혼합 (바뀐 문항을 함께 보기)'
    return '변화 없음'


def changes(a, baseline):
    """기준선과 다른 조건 목록. 실험은 한 번에 하나만 바꾼다."""
    out = []
    if baseline and a.model and a.model != baseline.get('model'):
        out.append('A1 모델')
    for flag, name in ((getattr(a, 'schema_file', None), 'B1-1 M-Schema 스키마 입력'),
                       (a.examples, 'A2 예제'), (a.decompose, 'A3 쪼개기'), (a.candidates > 1, 'A4 여러 후보'),
                       (a.extra_context, 'B1~B3 추가 정보'), (a.retrieve_from, 'B4 검색'),
                       (getattr(a, 'repair', 0) > 0, 'A5 실행 후 고치기')):
        if flag:
            out.append(name)
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--dataset', default=None, help=f'기본: 기준선 파일의 평가셋, 없으면 {DEFAULT_DATASET}')
    p.add_argument('--db', default='data/olist.db')
    p.add_argument('--model', help='예: gpt-4o-mini (기본: 기준선 파일의 모델)')
    p.add_argument('--provider', choices=['openai', 'codex'], help='기본: 기준선 provider, 없으면 openai')
    p.add_argument('--reasoning-effort', choices=['low', 'medium', 'high'], help='Codex 추론 설정 (기본 medium/기준선 값)')
    p.add_argument('--experiment', default='E0', help='실험 이름 (E0, A1~A4, B1~B4, 변형은 B1-b처럼)')
    p.add_argument('--baseline', default=BASELINE_FILE, help='비교할 기준선 결과 파일')
    p.add_argument('--extra-context', help='B1~B3: 덧붙일 정보 파일 (예: 데이터 사전 MD)')
    p.add_argument('--schema-file', help='스키마 DDL을 대체할 파일 (예: B1-1 M-Schema 입력)')
    p.add_argument('--examples', help='A2: few-shot 예제 파일 (평가 문항과 겹치지 않게)')
    p.add_argument('--decompose', action='store_true', help='A3: 계획을 먼저 쓰고 SQL을 만든다 (호출 2배)')
    p.add_argument('--candidates', type=int, default=1, help='A4: 후보 수 (예: 5, 호출 N배)')
    p.add_argument('--retrieve-from', help='B4: Ossie YAML 의미 단위 또는 MD 제목별 조각을 검색')
    p.add_argument('--top-k', type=int, default=3, help='B4: 넣을 조각 수')
    p.add_argument('--repair', type=int, default=0,
                   help='A5: 실행 오류·시간 초과·0행이면 그 결과를 보여 주고 최대 N번 다시 쓴다 (예: 2)')
    p.add_argument('--out', help='결과 JSON 경로 (기본: experiments/results/실험-모델-시각.json)')
    p.add_argument('--no-save', action='store_true', help='결과 파일을 저장하지 않고 콘솔 요약만 출력')
    p.add_argument('--progress', action='store_true', help='문항별 완료 상황을 즉시 콘솔에 출력')
    p.add_argument('--print-prompt', metavar='ID', help='해당 문항의 모델 입력만 출력하고 끝냄')
    p.add_argument('--preview-retrieval', metavar='PATH', help='검색 조각 ID·위치·점수를 JSON으로 저장하고 끝냄 (모델 호출 없음)')
    p.add_argument('--export-inputs', metavar='PATH', help='모델 입력만 모은 파일을 쓰고 끝냄')
    a = p.parse_args(argv)
    is_e0 = a.experiment.upper() == 'E0'
    if a.repair < 0 or a.repair > 3:
        raise SystemExit('--repair는 0~3회까지입니다. (고치기 1회마다 호출 1번 추가)')
    if a.top_k < 1:
        raise SystemExit('--top-k는 1 이상이어야 합니다.')
    if a.preview_retrieval and not a.retrieve_from:
        raise SystemExit('--preview-retrieval에는 --retrieve-from이 필요합니다.')
    bpath = ROOT / a.baseline
    baseline = json.loads(bpath.read_text(encoding='utf-8')) if (not is_e0 and bpath.exists()) else None
    a.dataset = a.dataset or (baseline or {}).get('dataset') or DEFAULT_DATASET
    dataset = load_dataset(a.dataset)
    extra = Path(a.extra_context).read_text(encoding='utf-8') if a.extra_context else ''
    schema_text = Path(a.schema_file).read_text(encoding='utf-8') if a.schema_file else None
    if a.schema_file and a.extra_context:
        raise SystemExit('--schema-file과 --extra-context는 함께 쓸 수 없습니다. 스키마 대체와 추가 설명을 분리하세요.')
    examples = Path(a.examples).read_text(encoding='utf-8') if a.examples else ''
    retrieval_started = time.monotonic()
    try:
        retrieval_source = load_retrieval_source(a.retrieve_from) if a.retrieve_from else None
    except (OSError, ValueError) as exc:
        raise SystemExit(f'검색 자료 오류: {exc}') from exc
    retrieval_load_seconds = time.monotonic() - retrieval_started
    chunks = retrieval_source['chunks'] if retrieval_source else None
    if a.export_inputs:
        export_inputs(dataset, a.export_inputs)
        print('모델 입력 파일:', a.export_inputs)
        return
    if a.preview_retrieval:
        try:
            write_retrieval_preview(retrieval_source, dataset, a.preview_retrieval, a.top_k)
        except (OSError, ValueError) as exc:
            raise SystemExit(f'검색 미리보기 오류: {exc}') from exc
        return
    if a.print_prompt:
        item = next((x for x in dataset if x['id'] == a.print_prompt), None)
        if not item:
            raise SystemExit(f'문항 {a.print_prompt}이 없습니다.')
        context = '\n\n'.join(retrieve(chunks, item, a.top_k)) if chunks is not None else extra
        print('[system]\n' + SYSTEM_PROMPT + '\n\n[user]\n' + build_prompt(item, context, examples, schema_text=schema_text))
        return
    if not is_e0:
        if not baseline:
            raise SystemExit(f'기준선 파일 {a.baseline}이 없습니다. 리더가 E0를 올린 뒤 git pull 하세요.')
        if a.dataset != baseline.get('dataset'):
            raise SystemExit(f"평가셋이 기준선과 다릅니다 ({a.dataset} ≠ {baseline.get('dataset')}). 기준선을 다시 만든 뒤 비교하세요.")
        diff = changes(a, baseline)
        if len(diff) != 1:
            raise SystemExit('실험은 기준선에서 딱 하나만 바꿉니다. 지금 바꾼 것: ' + (', '.join(diff) or '없음'))
    elif any((a.examples, a.decompose, a.candidates > 1, a.extra_context, a.schema_file, a.retrieve_from, a.repair > 0)):
        raise SystemExit('E0(기준선)은 아무것도 덧붙이지 않습니다.')
    a.model = a.model or (baseline or {}).get('model')
    if not a.model:
        raise SystemExit('--model이 필요합니다. (입력만 보려면 --print-prompt ID)')

    provider = a.provider or (baseline or {}).get('provider', 'openai')
    effort = a.reasoning_effort or (baseline or {}).get('reasoning_effort') or 'medium'
    if baseline and provider != baseline.get('provider', 'openai'):
        raise SystemExit('호출 방식(provider)은 기준선과 같아야 합니다. 다른 방식은 별도 E0를 만드세요.')
    if baseline and provider == 'codex' and effort != baseline.get('reasoning_effort', 'medium'):
        raise SystemExit('추론 설정은 기준선과 같아야 합니다.')
    if provider == 'codex' and a.candidates > 1:
        raise SystemExit('Codex 기준선에서는 A4의 temperature 변경을 지원하지 않습니다. 별도 API 기준선으로 시험하세요.')
    fingerprints = {}
    for name, path in [('dataset', a.dataset), ('schema', SCHEMA_FILE), ('db', a.db)]:
        contents = (ROOT / path).read_bytes()
        if name in ('dataset', 'schema'):
            # Git stores these text fixtures with LF; hash that canonical form
            # so Windows CRLF checkout settings do not invalidate E0.
            contents = contents.replace(b'\r\n', b'\n').replace(b'\r', b'\n')
        fingerprints[name] = hashlib.sha256(contents).hexdigest()
    if baseline and baseline.get('fingerprints') and fingerprints != baseline['fingerprints']:
        raise SystemExit('평가셋/스키마/DB 내용이 기준선과 다릅니다. 같은 스냅샷을 사용하거나 E0를 다시 만드세요.')
    codex = None
    provider_metadata = {}
    if provider == 'codex':
        from codex_provider import CodexGenerator
        codex = CodexGenerator(a.model, effort)
        provider_metadata = codex.preflight()

    def generate(prompt, temperature=0, system=None):
        if codex:
            return codex(prompt, temperature=temperature, system=system or SYSTEM_PROMPT)
        return call_openai(a.model, prompt, temperature=temperature, system=system or SYSTEM_PROMPT)

    execution_started = time.monotonic()
    results = run(dataset, generate, a.db, extra, examples,
                  candidates=a.candidates, decompose=a.decompose, chunks=chunks, top_k=a.top_k,
                  repair=a.repair,
                  chunk_metadata=retrieval_source['metadata'] if retrieval_source else None,
                  show_progress=a.progress, schema_text=schema_text)
    elapsed_seconds = round(time.monotonic() - execution_started, 2)
    stamp = dt.datetime.now().strftime('%Y%m%d-%H%M')
    record = {'experiment': a.experiment, 'model': a.model, 'dataset': a.dataset,
              'extra_context': a.extra_context, 'schema_file': a.schema_file,
              'schema_file_sha256': hashlib.sha256(schema_text.encode('utf-8')).hexdigest() if schema_text is not None else None,
              'examples': a.examples, 'decompose': a.decompose,
              'candidates': a.candidates, 'retrieve_from': a.retrieve_from,
              'top_k': a.top_k if a.retrieve_from else None, 'repair': a.repair, 'run_at': stamp,
              'run_id': str(uuid.uuid4()),
              'runtime': {'session_type': provider, 'session_id': os.environ.get('TEXT2SQL_SESSION_ID'),
                          'python_version': sys.version.split()[0], 'platform': sys.platform,
                          'runner': 'scripts/run_baseline.py'},
              'timing': {'elapsed_seconds': elapsed_seconds,
                         'per_question_seconds_scope': 'generation plus SQL execution; retrieval time is separate'}}
    record.update(provider=provider, db=a.db, fingerprints=fingerprints,
                  reasoning_effort=effort if provider == 'codex' else None,
                  provider_metadata=provider_metadata)
    if retrieval_source:
        record['retrieval_source'] = retrieval_source['manifest']
        record['retrieval_load_seconds'] = round(retrieval_load_seconds, 6)
    if codex:
        record['generation_audit'] = codex.calls
    record['metrics'] = metrics(results)
    if baseline:
        record['vs_baseline'] = compare_to_baseline(results, baseline)
        record['vs_baseline']['judgement'] = judge(record['vs_baseline'])
    record['results'] = results
    if not a.no_save:
        out = Path(a.out or ROOT / 'experiments' / 'results' / f'{a.experiment}-{a.model}-{stamp}.json')
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(summarize(results))
    if baseline:
        v = record['vs_baseline']
        print(f"기준선({baseline.get('run_at')}) 대비 · 새로 맞힘 {v['new_pass'] or '없음'} · 새로 틀림 {v['new_fail'] or '없음'} → {v['judgement']}")
    if not a.no_save:
        print('결과 파일:', out)


if __name__ == '__main__':
    sys.exit(main())
