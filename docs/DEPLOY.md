# 휴대폰에서 쓰기 — AWS Lightsail 서버 설치 가이드

전부 휴대폰 브라우저로 할 수 있습니다. 걸리는 시간은 20~30분 정도입니다.

## 0. 준비물
- AWS 계정 (카드 등록 필요) — 서버 요금은 월 약 5~7달러 (1GB 플랜)
- Gate.io 읽기 전용 API 키 (4단계에서 새로 만듭니다)
- Claude API 키 (Claude Console → API Keys)

## 1. 서버 만들기
1. https://lightsail.aws.amazon.com 접속 → 로그인
2. **인스턴스 생성 (Create instance)**
3. **리전: 서울 (ap-northeast-2)**
4. 플랫폼: **Linux/Unix** → 블루프린트: **OS 전용 (OS Only)** → **Ubuntu 24.04 LTS**
5. **시작 스크립트 추가 (+ Add launch script)** 를 누르고 아래 내용을 붙여넣습니다.
   `여기에-로그인-비밀번호` 부분만 내가 쓸 비밀번호로 바꾸세요 (영문·숫자 8자 이상, 작은따옴표 `'` 금지).
   ```bash
   #!/bin/bash
   export JOURNAL_PASSWORD='여기에-로그인-비밀번호'
   curl -fsSL https://raw.githubusercontent.com/teaung-cyber/gate-journal/main/deploy/install.sh | bash > /var/log/gate-journal-install.log 2>&1
   ```
6. 플랜: **메모리 1GB** 플랜 선택 (512MB는 설치가 느리거나 실패할 수 있음)
7. 이름은 아무거나 (예: `journal`) → **인스턴스 생성**

## 2. 고정 IP 연결 (중요)
1. 만든 인스턴스 → **네트워킹 (Networking)** 탭
2. **고정 IP 연결 (Attach static IP)** → 새로 만들기 → 연결
3. 화면에 나온 고정 IP를 메모하세요. 예: `3.38.12.34`

## 3. HTTPS 포트 열기
같은 **네트워킹** 탭 → **IPv4 방화벽** → **규칙 추가 (+ Add rule)** → 애플리케이션 **HTTPS** 선택 → 저장
(HTTP 80번은 이미 열려 있습니다. 인증서 발급에 필요하니 닫지 마세요.)

## 4. 접속
5분 정도 기다린 뒤, 고정 IP의 점(.)을 하이픈(-)으로 바꾼 주소로 접속합니다.

```
고정 IP가 3.38.12.34 라면 →  https://3-38-12-34.sslip.io
```

1. 1단계에서 정한 비밀번호로 로그인
2. 오른쪽 위 **설정** → 키 입력 → **키 저장**
   - Gate.io: API 관리에서 새 키 생성 → 권한은 **선물 읽기만** → **IP 화이트리스트에 고정 IP 입력**
   - Claude API 키
3. **동기화** → "최근 90일 전체 다시 받기" 체크 → 시작
   이후엔 1시간마다 자동으로 새 포지션을 가져옵니다.

## 5. 홈 화면에 추가 (앱처럼 쓰기)
- 아이폰 (Safari): 공유 버튼 → **홈 화면에 추가**
- 안드로이드 (Chrome): ⋮ 메뉴 → **홈 화면에 추가** (또는 앱 설치)

## 6. 비용 관리
- Claude Console → Billing/Limits 에서 **월 지출 한도**를 걸어두세요.
- 앱 상단의 `$0.68 / $20` 버튼으로 이번 달 리뷰 비용을 볼 수 있습니다.

---

## 문제가 생기면
Lightsail 인스턴스 화면의 **SSH를 사용하여 연결** (브라우저 터미널, 휴대폰도 됨) 에서:

| 확인할 것 | 명령어 |
|---|---|
| 설치 로그 | `sudo tail -50 /var/log/gate-journal-install.log` |
| 앱 상태 | `sudo systemctl status gate-journal` |
| 앱 로그 | `sudo journalctl -u gate-journal -n 50` |
| HTTPS 상태 | `sudo journalctl -u caddy -n 30` |
| 접속 주소 확인 | `cat /opt/gate-journal/data/public_url` |
| 새 버전으로 업데이트 | `sudo /opt/gate-journal/deploy/update.sh` |
| 설치 다시 실행 | `curl -fsSL https://raw.githubusercontent.com/teaung-cyber/gate-journal/main/deploy/install.sh \| sudo JOURNAL_PASSWORD='비번' bash` |

- 비밀번호를 잊었을 때: SSH에서 `sudo sed -i '/^APP_PASSWORD_HASH=/d' /opt/gate-journal/.env` 후
  위의 "설치 다시 실행"을 새 비밀번호로 실행하세요.
- 내 도메인을 쓰고 싶으면: 도메인의 A 레코드를 고정 IP로 지정하고
  `echo 내도메인.com | sudo tee /etc/gate-journal-domain` → 2분 안에 HTTPS가 적용됩니다.
- 데이터(DB)는 서버의 `/opt/gate-journal/data/journal.db` 에 있습니다.
  Lightsail **스냅샷**을 가끔 만들어두면 백업이 됩니다.
