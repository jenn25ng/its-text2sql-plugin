"""Outbound-only Mac execution worker for the private study hub.

Start: python3 -u scripts/live_bridge_worker.py
One JSON configuration line is read from hidden stdin: site_url, site_bypass,
worker_token. Secrets stay in process memory; never put them in command arguments.
The operator must keep this process and Mac awake. Uses existing Codex login.
"""
import concurrent.futures
import json
from contextlib import closing
import sqlite3
import tempfile
from functools import lru_cache
import signal
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from common_pipeline import Pipeline, PipelineConfig
from codex_provider import CodexGenerator
from run_pipeline_suite import load_configs

PRESETS=('E0','C2','C2_status_map','C1_A4')

@lru_cache(maxsize=1)
def plugin_db_snapshot():
    """Keep a private, indexed snapshot for this worker lifetime; all model SQL stays read-only."""
    source = Path(__file__).resolve().parents[1] / 'data/olist.db'
    directory = tempfile.TemporaryDirectory(prefix='text2sql-olist-')
    target = Path(directory.name) / 'olist.db'
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as original, closing(sqlite3.connect(target)) as indexed:
        original.backup(indexed)
        for table, key in (
            ('orders','order_id'), ('orders','customer_id'), ('customers','customer_id'),
            ('customers','customer_unique_id'), ('order_items','order_id'), ('order_payments','order_id'),
            ('products','product_id'), ('product_category_name_translation','product_category_name'),
        ):
            indexed.execute(f'CREATE INDEX IF NOT EXISTS study_{table}_{key} ON {table} ({key})')
        indexed.execute('ANALYZE')
        indexed.commit()
    return directory, target


def plugin_pipeline():
    pipe = Pipeline(PipelineConfig("C1_A4", contexts=("B1_corrected", "B3", "status_codes"),
                                   candidates=3, early_exit=True))
    pipe.sql_system += """
SQL 작성 점검:
- 서로 다른 상세 표의 수치를 함께 쓸 때 먼저 각 상세 표를 공통 집계 키당 한 행으로 만든 뒤 결합한다.
  주문 결제 합계를 상품 줄마다 반복해서 더하지 않는다. 주문당 평균은 주문당 한 행에서 계산한다.
- '모든 상품이 조건을 만족'은 누락된 상품도 판정해야 한다. 분류나 번역을 LEFT JOIN해서 원래 줄을 보존하고
  주문별 전체 줄 수와 유효 줄 수를 비교한 뒤 필터한다. COUNT(DISTINCT)는 NULL을 세지 않는다.
- 전체 이력의 고객별 첫 구매와 기간 내 주문을 결합할 때에는 주문·고객을 연결한 이력을 AS MATERIALIZED로
  한 번 구체화하고 그 위에서 MIN(구매시각) OVER (PARTITION BY 실제 고객 키)를 계산한 뒤 기간을 제한한다.
  별도 GROUP BY를 사용할 때에도 기간 주문과 고객별 집계를 연결한 대상 CTE를 AS MATERIALIZED로 확정해
  SQLite가 각 고객마다 동일 상태의 주문 전체를 반복 탐색하는 계획을 피한다.
"""
    return pipe


def validate_payload(payload):
    if not isinstance(payload,dict) or set(payload)-{'question','conditions','configs','request_key'}:
        raise ValueError('Invalid payload')
    q,c,configs=payload.get('question'),payload.get('conditions'),payload.get('configs')
    if not isinstance(q,str) or not q.strip() or len(q)>2000 or not isinstance(c,str) or len(c)>6000:
        raise ValueError('Invalid question')
    if not isinstance(configs,list) or not 1<=len(configs)<=3 or any(not isinstance(x,str) or x not in PRESETS for x in configs) or len(set(configs))!=len(configs):
        raise ValueError('Invalid presets')
    return payload


def run_job(job,pipes,generator_factory=CodexGenerator):
    payload=validate_payload(json.loads(job['payload']))
    item={'id':'live-'+job['id'],'question_type':'sql','question':payload['question'],
          'task_conditions':[x for x in payload['conditions'].splitlines() if x.strip()]}
    results=[]
    for index,name in enumerate(payload['configs']):
        generator=generator_factory('gpt-6-luna','medium')
        try:
            database = plugin_db_snapshot()[1] if name == 'C1_A4' else 'data/olist.db'
            raw=pipes[name].query(item,generator,database,10,1000)
            if raw['status']=='generation_error':
                results.append({'config_id':name,'status':'generation_error','error':'모델 호출이 완료되지 않았습니다. 로그인·사용 한도를 확인해 주세요.',
                                'usage_unknown':True,'calls':raw.get('calls'),'usage':raw.get('usage',{}),'seconds':raw.get('seconds')})
                for remaining in payload['configs'][index+1:]:
                    results.append({'config_id':remaining,'status':'not_run','error':'앞선 모델 호출이 실패해 추가 호출하지 않았습니다.','calls':0,'usage':{'total_tokens':0},'seconds':0})
                break
            result={k:raw.get(k) for k in ['status','executed','columns','error','calls','usage','seconds','plan','usage_unknown']}
            rows=raw.get('rows') or []
            result.update(config_id=name,sql=raw.get('generated_sql',''),rows=rows[:100],
                          row_count=len(rows),truncated=bool(raw.get('truncated') or len(rows)>100))
            # Bound hosted D1 values without hiding a preview truncation.
            while len(json.dumps(result,ensure_ascii=False).encode())>110000 and result['rows']:
                result['rows']=result['rows'][:len(result['rows'])//2];result['truncated']=True
            if len(json.dumps(result,ensure_ascii=False).encode())>110000:
                result={'config_id':name,'status':'error','error':'결과가 표시 한도를 넘었습니다. 열·결과 범위를 줄여 주세요.','calls':raw['calls'],'usage':raw['usage'],'seconds':raw['seconds']}
            results.append(result)
        except Exception:
            results.append({'config_id':name,'status':'generation_error','error':'모델 호출이 완료되지 않았습니다. 로그인·사용 한도를 확인해 주세요.','usage_unknown':True,'calls':len(getattr(generator,'calls',[])) or None})
            for remaining in payload['configs'][index+1:]:
                results.append({'config_id':remaining,'status':'not_run','error':'앞선 모델 호출이 실패해 추가 호출하지 않았습니다.','calls':0,'usage':{'total_tokens':0},'seconds':0})
            break  # Do not spend more calls after an infrastructure failure.
    return {'question':payload['question'],'conditions':payload['conditions'],'results':results,
            'mode':'live','model':'gpt-6-luna','effort':'medium','source':'common_pipeline + read-only data/olist.db',
            'note':'대화형 탐색 실행입니다. 기준선 측정이나 의미상 정답 보증이 아닙니다.'}


def encode_body(body):
    data=json.dumps(body,ensure_ascii=False,separators=(',',':')).encode('utf-8')
    if len(data)>440000:raise ValueError('Complete envelope exceeds bounded wire size')
    return data

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        return None  # Never forward Site-only service credentials to a sign-in redirect.

class Client:
    def __init__(self,config):
        self.url=config['site_url'].rstrip('/')
        if self.url!='https://its-study-hub.songjaeyean.chatgpt.site':raise ValueError('Unexpected hub')
        context=ssl.create_default_context()
        if sys.platform=='darwin' and not context.cert_store_stats()['x509_ca'] and Path('/etc/ssl/cert.pem').is_file():
            context.load_verify_locations(cafile='/etc/ssl/cert.pem')
        self.opener=urllib.request.build_opener(NoRedirect(),urllib.request.HTTPSHandler(context=context))
        self.headers={'Content-Type':'application/json','OAI-Sites-Authorization':'Bearer '+config['site_bypass'],
                      'Authorization':'Bearer '+config['worker_token']}
    def call(self,op,body):
        request=urllib.request.Request(self.url+'/api/live?op=worker-'+op,data=encode_body(body),headers=self.headers,method='POST')
        with self.opener.open(request,timeout=20) as response:return json.load(response)


def main():
    # Disable terminal echo before accepting service credentials through stdin.
    terminal=None
    if sys.stdin.isatty():
        import termios
        terminal=termios.tcgetattr(sys.stdin.fileno())
        hidden=termios.tcgetattr(sys.stdin.fileno());hidden[3]&=~termios.ECHO
        termios.tcsetattr(sys.stdin.fileno(),termios.TCSANOW,hidden)
    print('Ready for worker configuration JSON on stdin (input hidden).',flush=True)
    try:
        line=sys.stdin.readline()
        try:config=json.loads(line)
        except json.JSONDecodeError:raise SystemExit('A valid worker configuration is required.') from None
    finally:
        if terminal is not None:termios.tcsetattr(sys.stdin.fileno(),termios.TCSANOW,terminal)
    client=Client(config);CodexGenerator('gpt-6-luna','medium').preflight()
    pipes={c.id:Pipeline(c) for c in load_configs(list(PRESETS[:-1]))}
    pipes["C1_A4"]=plugin_pipeline()
    stop=False
    def stopping(*_):
        nonlocal stop
        stop=True
    signal.signal(signal.SIGTERM,stopping);signal.signal(signal.SIGINT,stopping)
    job=future=finished=None;last_heartbeat=0
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        while not stop:
            try:
                now=time.monotonic()
                if now-last_heartbeat>10:
                    client.call('heartbeat',{'c1_a4':True,'job_id':job['id'] if job else None,'claim_token':job['claim_token'] if job else None})
                    last_heartbeat=now
                if future and future.done() and finished is None:
                    try:finished=future.result()
                    except Exception:finished={'error':'실행 요청을 처리하지 못했습니다. 정답 SQL로 대체하지 않았습니다.'}
                if finished is not None:
                    try:client.call('complete',{'job_id':job['id'],'claim_token':job['claim_token'],'result':finished})
                    except urllib.error.HTTPError as e:
                        if e.code==409:
                            print('Job already ended; no further execution.',flush=True)
                        elif e.code in (400,413,422):
                            # A permanent delivery error must not hold the global queue forever.
                            client.call('complete',{'job_id':job['id'],'claim_token':job['claim_token'],
                                                    'result':{'error':'상세 결과 전송 한도로 결과를 저장하지 못했습니다. 범위를 줄여 다시 실행해 주세요.'}})
                        else:raise
                    except ValueError:
                        client.call('complete',{'job_id':job['id'],'claim_token':job['claim_token'],
                                                'result':{'error':'상세 결과가 전송 한도를 넘었습니다. 범위를 줄여 다시 실행해 주세요.'}})
                    print('Job finished: '+job['id'],flush=True)
                    job=future=finished=None
                if not job:
                    job=client.call('claim',{})['job']
                    if job:
                        print('Job started: '+job['id'],flush=True)
                        future=pool.submit(run_job,job,pipes)
                time.sleep(2)
            except urllib.error.HTTPError as error:
                if error.code in (301,302,303,307,308,400,401,403,413,422):
                    print('Worker stopped after permanent HTTP '+str(error.code)+'. Reconnect required; no new model work.',flush=True)
                    stop=True
                else:
                    print('Hub temporarily unavailable (HTTP '+str(error.code)+'); no new model job started.',flush=True);time.sleep(5)
            except (urllib.error.URLError,TimeoutError,json.JSONDecodeError):
                print('Hub connection unavailable; no new model job started.',flush=True);time.sleep(5)
    print('Worker stopped.',flush=True)

if __name__=='__main__':main()
