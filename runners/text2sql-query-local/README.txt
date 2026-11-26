팀원용 text2sql 1.2.0 조회 연결 (macOS)
기존 text2sql-team-1.2.0.zip의 스킬 설치 두 단계는 그대로 사용합니다.
공유 허브 URL 로그인 단계 대신 이 폴더의 install.py를 실행합니다.
준비: Codex CLI에 ChatGPT 계정 로그인, Node.js 24 이상, Python 3.10 이상, 스터디 Git의 data/olist.db.
스터디 저장소 폴더에서: python3 ~/Downloads/text2sql-query-local/install.py
또는: python3 install.py /실제/스터디/폴더/data/olist.db
질문은 본인 Codex 계정으로 SQL 후보를 만들고 로컬 SQLite에서 실행합니다. 도구 실행 승인창은 확인해 주세요.
설정 확인: codex mcp get its-text2sql
연결 해제: codex mcp remove its-text2sql
