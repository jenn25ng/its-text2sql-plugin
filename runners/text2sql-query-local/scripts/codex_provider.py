"""Fresh, tools-disabled Codex CLI generation using ChatGPT sign-in."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path


def find_codex_executable():
    """Resolve a native Windows executable usable by Python subprocesses."""
    executable = shutil.which('codex.exe')
    if executable:
        return executable

    local_app_data = os.environ.get('LOCALAPPDATA')
    if local_app_data:
        candidates = list((Path(local_app_data) / 'OpenAI' / 'Codex' / 'bin').glob('*/codex.exe'))
        if candidates:
            return str(max(candidates, key=lambda path: path.stat().st_mtime))

    # On POSIX, the standard codex entry point is directly executable.
    executable = shutil.which('codex')
    if executable:
        return executable
    raise ValueError('Codex CLI 실행 파일을 찾지 못했습니다. PATH 또는 Codex 설치를 확인하세요.')


def parse_events(stdout):
    final, usage, completed = '', {}, False
    for line in stdout.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        item = event.get('item') or {}
        if item.get('type') and item['type'] not in {'agent_message', 'reasoning'}:
            raise RuntimeError('평가용 생성에서 도구 또는 다른 작업이 발생해 이 응답을 사용하지 않습니다.')
        if event.get('type') in {'turn.failed', 'error'}:
            raise RuntimeError('Codex 생성 실패: ' + str(event.get('error') or event.get('message') or 'unknown'))
        if event.get('type') == 'item.completed' and item.get('type') == 'agent_message':
            final = item.get('text', '')
        if event.get('type') == 'turn.completed':
            completed = True
            usage = event.get('usage') or {}
    if not completed or not final.strip():
        raise RuntimeError('완료된 Codex 응답이 없습니다.')
    return final, {
        'input_tokens': usage.get('input_tokens', 0),
        'cached_input_tokens': usage.get('cached_input_tokens', 0),
        'output_tokens': usage.get('output_tokens', 0),
        'total_tokens': usage.get('input_tokens', 0) + usage.get('output_tokens', 0),
    }


class CodexGenerator:
    def __init__(self, model, reasoning_effort='medium', timeout=180):
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.timeout = timeout
        self.calls = []
        self.executable = find_codex_executable()

    def command(self, work, instructions):
        settings = {
            'forced_login_method': 'chatgpt',
            'model_reasoning_effort': self.reasoning_effort,
            'model_instructions_file': str(instructions),
            'project_doc_max_bytes': 0,
            'web_search': 'disabled',
            'history.persistence': 'none',
            'features.shell_tool': False,
            'features.apps': False,
            'features.plugins': False,
            'features.multi_agent': False,
            'features.memories': False,
            'features.browser_use': False,
            'features.computer_use': False,
            'features.image_generation': False,
            'features.skill_search': False,
            'features.skip_host_skill_discovery': True,
            'suppress_unstable_features_warning': True,
        }
        command = [self.executable, 'exec', '--ignore-user-config', '--ephemeral', '--skip-git-repo-check',
                   '--sandbox', 'read-only', '--json', '--model', self.model, '--cd', str(work)]
        for key, value in settings.items():
            command += ['-c', f'{key}={json.dumps(value)}']
        return command + ['-']

    def preflight(self):
        login = subprocess.run([self.executable, 'login', 'status'], capture_output=True, text=True,
                               encoding='utf-8', errors='replace', timeout=15)
        if login.returncode or 'chatgpt' not in (login.stdout + login.stderr).lower():
            raise ValueError('codex login으로 ChatGPT 계정 로그인이 필요합니다. API 키 로그인은 사용하지 않습니다.')
        version = subprocess.run([self.executable, '--version'], capture_output=True, text=True,
                                 encoding='utf-8', errors='replace', timeout=15)
        return {'cli_version': version.stdout.strip(), 'auth': 'chatgpt', 'model': self.model,
                'reasoning_effort': self.reasoning_effort, 'temperature': None,
                'temperature_note': 'CLI에서 온도를 명시하지 않음. OpenAI API의 temperature=0과 동일하다고 가정하지 않음.',
                'isolation': 'fresh ephemeral process, empty workdir, replacement system instructions, no project docs',
                'tool_policy': 'tools disabled; any tool activity invalidates the call'}

    def __call__(self, prompt, temperature=0, system=None):
        if temperature != 0:
            raise ValueError('Codex CLI는 이 실행기에서 temperature 변경을 지원하지 않습니다. A4는 별도 API 기준선으로 시험하세요.')
        if not system:
            raise ValueError('평가용 시스템 지시가 필요합니다.')
        started = time.monotonic()
        audit = {'model': self.model, 'reasoning_effort': self.reasoning_effort,
                 'prompt_sha256': hashlib.sha256(prompt.encode()).hexdigest(),
                 'system_sha256': hashlib.sha256(system.encode()).hexdigest()}
        try:
            with tempfile.TemporaryDirectory(prefix='olist-codex-') as temp:
                work = Path(temp) / 'work'
                work.mkdir()
                instructions = Path(temp) / 'system.txt'
                instructions.write_text(system, encoding='utf-8')
                proc = subprocess.run(self.command(work, instructions), input=prompt,
                                      capture_output=True, text=True, encoding='utf-8',
                                      errors='replace', timeout=self.timeout)
        except (subprocess.TimeoutExpired, OSError) as exc:
            audit.update(status='error', seconds=round(time.monotonic() - started, 2),
                         usage_unknown=True, error_type=type(exc).__name__)
            self.calls.append(audit)
            raise RuntimeError(f'Codex 프로세스 실패: {type(exc).__name__}') from exc
        if proc.returncode:
            audit.update(status='error', seconds=round(time.monotonic() - started, 2), usage_unknown=True)
            self.calls.append(audit)
            raise RuntimeError(f'Codex CLI 실패({proc.returncode}): {proc.stderr[-1600:]}')
        try:
            text, usage = parse_events(proc.stdout)
        except Exception:
            audit.update(status='invalid', seconds=round(time.monotonic() - started, 2), usage_unknown=True)
            self.calls.append(audit)
            raise
        audit.update(status='completed', tools_used=0, usage=usage,
                     seconds=round(time.monotonic() - started, 2), output=text)
        self.calls.append(audit)
        return text, usage
