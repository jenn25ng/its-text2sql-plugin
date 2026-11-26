"""Install the local query server for the existing study plugin."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('database', type=Path, nargs='?', default=Path('data/olist.db'))
    args = parser.parse_args()
    source = Path(__file__).resolve().parent
    db = args.database.expanduser().resolve()
    node = shutil.which('node')
    codex = shutil.which('codex')
    if sys.version_info < (3, 10) or not (node and codex):
        parser.exit(1, 'Python 3.10+, Node.js 24+, Codex CLI가 필요합니다.\n')
    subprocess.run([node, '-e', 'require("node:sqlite");if(Number(process.versions.node.split(".")[0])<24)process.exit(1)'],check=True)
    subprocess.run([codex, 'login', 'status'], check=True)
    if not db.is_file() or hashlib.sha256(db.read_bytes()).hexdigest() != 'be98591c197c11499b40ade1fe276bec13164c2548ee6cf588b8843d10b7a043':
        parser.exit(1, '스터디 Git 폴더에서 실행하거나 끝에 data/olist.db의 경로를 지정하세요.\n')
    target = Path.home()/'.local/share/its-study/query-runner'
    target.mkdir(parents=True,exist_ok=True)
    # Keep each installed runtime together so active conversations can finish.
    with tempfile.TemporaryDirectory(dir=target) as stage:
        bundle = Path(stage)/'runtime'
        shutil.copytree(source,bundle,ignore=shutil.ignore_patterns('data','__pycache__','*.pyc'))
        (bundle/'data').mkdir()
        shutil.copy2(db,bundle/'data/olist.db')
        release = target/Path(stage).name.replace('tmp','v1.2.0-',1)
        bundle.rename(release)
    subprocess.run([codex,'mcp','add','its-text2sql','--',node,str(release/'server.mjs')],check=True)
    print('로컬 조회 서버가 등록됐습니다. 새 Codex 대화에서 text2sql의 ask 스킬을 사용하세요.')

if __name__=='__main__':
    main()
