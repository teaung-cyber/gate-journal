# Gate.io 선물 매매일지

![캘린더](docs/screenshot-calendar.png)

Gate.io USDT 무기한 선물 포지션을 자동으로 모아서
**캘린더(일간 손익·수익률) → 날짜별 매매 목록 → 포지션 상세(주봉·일봉·15분봉 차트 + 일지 + Claude 리뷰)**
로 보여주는 로컬 웹앱입니다. 모든 데이터는 내 컴퓨터의 `data/journal.db` 에만 저장됩니다.

## 1. 설치 (처음 한 번)

Python 3.10 이상이 필요합니다.

```bash
cd gate-journal
python -m venv .venv
# macOS/Linux
source .venv/bin/activate
# Windows
.venv\Scripts\activate

pip install -r requirements.txt
```

## 2. 데모로 먼저 둘러보기 (키 필요 없음)

```bash
python -m app.main --demo
```

브라우저에서 http://127.0.0.1:8765 이 열립니다. 가짜 포지션 70건이 들어 있습니다.

## 3. 내 Gate.io 계정 연결

1. Gate.io → API 관리에서 새 키를 만듭니다.
   - 권한: **선물(Futures) 읽기 전용만** 체크. 거래·출금 권한은 절대 켜지 마세요.
   - 가능하면 IP 화이트리스트에 내 IP를 등록하세요.
2. `.env.example` 을 `.env` 로 복사하고 키를 넣습니다.
   ```
   GATE_API_KEY=...
   GATE_API_SECRET=...
   ```
3. 실행 후 오른쪽 위 **Gate 동기화** 버튼을 누릅니다 (처음엔 최근 90일).
   ```bash
   python -m app.main
   ```
   터미널에서 동기화만 따로 할 수도 있습니다: `python -m app.sync --days 180`

## 4. Claude 리뷰

두 가지 방법이 있습니다.

- **자동 (API)**: Claude API 인증을 설정하면 포지션 화면의 **리뷰 생성** 버튼이 켜집니다.
  `ant auth login` 으로 브라우저 로그인하거나, `.env` 에 `ANTHROPIC_API_KEY` 를 넣으세요.
  API는 claude.ai 구독과 별도 과금이며 1건당 대략 0.05~0.1달러입니다.
  (`CLAUDE_EFFORT=low|medium|high` 로 깊이와 비용을 조절할 수 있습니다. 기본 medium)
- **수동 (무료, 구독 안에서)**: **프롬프트 복사** → claude.ai 대화창에 붙여넣기 → 받은 리뷰를
  "claude.ai에서 받은 리뷰 붙여넣기" 칸에 넣고 저장.

상단의 **$0.68 / $20** 버튼에서 이번 달 리뷰 비용(토큰 기준 추정치)과 남은 예산을 볼 수 있고, 월 예산도 바꿀 수 있습니다.
정확한 청구액은 Claude Console의 Usage 화면에서 확인하세요.

리뷰 품질을 올리려면 상단 **매매 원칙**에 내 규칙을 적어두세요. 리뷰할 때 하나씩 지켰는지 확인합니다.

## 휴대폰에서 쓰기

화면은 휴대폰에 맞게 바뀝니다. 브라우저 메뉴에서 **홈 화면에 추가**를 하면 앱처럼 아이콘으로 열 수 있습니다.
휴대폰으로 언제든 쓰려면 서버에 올리세요 → **[서버 설치 가이드 (AWS Lightsail)](docs/DEPLOY.md)**
서버에서는 비밀번호 로그인, 1시간마다 자동 동기화, HTTPS가 자동으로 설정됩니다.

## 동작 방식 / 참고

- 포지션: `position_close`(청산된 포지션), 분할 체결: `my_trades_timerange`, 일간 수익률: `account_book` 잔고.
- 차트: 동기화할 때 진입 전후 캔들을 받아 DB에 **스냅샷**으로 저장합니다 (스크린샷 대신 데이터라 확대/이동 가능).
  - 주봉: 진입 전 약 2년 / 일봉: 진입 전 180일 / 15분봉: 진입 24시간 전 ~ 청산 8시간 후
- 캘린더는 **청산일 기준**, 수익률은 **그날 시작 시점 선물 계정 잔고 대비**입니다.
- **Gate는 15분봉을 최근 약 104일치만 제공합니다.** 그래서 동기화를 자주(최소 한 달에 한 번) 해두세요.
  한 번 받은 차트는 DB에 저장되니 이후엔 사라지지 않습니다. 그보다 오래된 포지션은 15분봉 칸이 비어 있을 수 있습니다.
- 차트 라이브러리: TradingView Lightweight Charts (Apache-2.0, `static/vendor/`).
