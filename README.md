# 잇츠스터디 text2sql 1.2.0

Codex에서 한국어로 주문·배송 등 업무 질문을 하고 Olist 데이터에서 계산한 표와 적용 기준을 확인하는 플러그인입니다. [설치 없이 시연 영상 보기](https://its-text2sql-review.songjaeyean.chatgpt.site/#demo)

## 설치 (macOS)

Git, 플러그인 명령을 지원하는 Codex CLI, Node.js 24 이상, Python 3.10 이상이 필요합니다. SQL 생성에는 본인의 ChatGPT 계정에 제공되는 Codex 사용량과 모델 접근 권한을 사용합니다. SQLite 조회는 본인 컴퓨터에서 실행됩니다.

```sh
git clone https://github.com/jenn25ng/its-text2sql-plugin.git
cd its-text2sql-plugin
codex login
codex plugin marketplace add .
codex plugin add text2sql@its-study-team
python3 runners/text2sql-query-local/install.py data/olist.db
codex mcp get its-text2sql
```

마지막 명령에서 stdio와 server.mjs를 확인하세요. 같은 이름의 로컬 MCP가 있으면 설치 프로그램이 해당 연결을 갱신합니다. 기존 스터디 마켓을 새 경로로 옮겨야 할 때만 `codex plugin marketplace remove its-study-team` 후 마켓 등록 단계부터 다시 진행하세요.

## 첫 질문

새 Codex 대화에서 **Text2sql: Ask**를 선택하고 “2018년 1월에 고객이 실제로 배송받은 주문은 몇 건인가요? 주문 번호당 한 번씩 세어 주세요.”라고 물으세요. 도구 호출을 승인하면 기대값은 **6,597건**입니다. 이어서 “그중 주문이 가장 많은 고객 거주 지역 상위 다섯 곳을 주별로 보여 주세요”라고 물어볼 수 있습니다.

기본 구성은 고정 업무 사전과 SQL 후보 선택입니다. 이 패키지의 조회 실행기는 포함된 Olist DB용입니다. 스키마 탐색, 데이터셋 선택, 지표 정의 스킬도 포함합니다. 새 지표 정의·검증에는 별도의 Ossie 정의 파일과 실행 환경이 필요합니다. 첫 질문에는 그래프 토큰이나 별도 API 키가 필요하지 않습니다.

로컬 조회 연결 해제: `codex mcp remove its-text2sql`.

## 데이터와 출처

Olist의 [Brazilian E-Commerce Public Dataset by Olist](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce)를 SQLite 형식으로 변환해 8개 테이블로 제공합니다. 원본 데이터와 이 데이터 사본에는 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/)이 적용됩니다. 비상업적 이용, 출처 표시 및 동일조건변경허락 조건을 확인해 주세요. 플러그인에 포함된 외부 코드의 저작권 고지는 [LICENSE-zisu17](plugins/text2sql/LICENSE-zisu17)에 있습니다.
