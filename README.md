# 스마트 캠퍼스 IoT 서비스

네트워크구조및설계 기말 프로젝트 · 학번 202401664 · 토픽 prefix `inu/s96cf`

강의실 센서(온습도 · CO2 · 재실 · 전력 · 출입문 · 움직임)와 환기장치의 MQTT 메시지를 받아
검증 · 저장하고, 상태와 경보를 판정해 웹 화면으로 보여 주며, 환기장치에 명령을 보내는 서비스다.

## 실행

Docker 만 있으면 된다. `.env` 를 만들 필요가 없다.

```bash
git clone https://github.com/Devin727/smart-campus
cd smart-campus
docker compose up -d --build
```

| 확인 | 방법 |
|---|---|
| 화면 | 브라우저에서 http://localhost:8000 |
| 상태 | `curl http://localhost:8000/api/v1/health` → `{"status":"ok"}` |
| 서비스 | `docker compose ps` — app · mosquitto · sim 세 개, 호스트 포트는 8000 하나 |

로그인 계정 (채점용 테스트 계정, `grading.json` 과 같다):

| 아이디 | 비밀번호 | 권한 |
|---|---|---|
| `viewer` | `viewer-pass` | 조회 |
| `manager` | `manager-pass` | 조회 + 환기장치 제어 |

내릴 때는 `docker compose down -v`.
`-v` 없이 내렸다가 다시 올리면 시뮬레이터의 `seq` 가 1 부터 다시 시작해, 남아 있는 DB 와 겹치는 메시지가 중복으로 처리된다.

비밀번호를 바꾸려면 `.env.example` 을 `.env` 로 복사해 고친다. JWT 서명 키(`JWT_SECRET`)는 비워 두면 앱이 처음 시작할 때 무작위로 만들어 `appdata` 볼륨에 둔다. 앱만 재시작하면 같은 키를 쓰고, `down -v` 로 볼륨을 지우면 새로 만든다.

## 구성

```
브라우저 ──HTTP · SSE :8000──▶ app (FastAPI) ◀──MQTT :1883──▶ mosquitto ◀──MQTT── sim (기기 12대)
                                 └─ SQLite 파일 (appdata 볼륨)
```

- 호스트에 공개하는 포트는 app 의 8000 하나다. 브로커 1883 은 Docker 내부 네트워크에서만 닿는다.
- 브로커는 익명 접속을 받지 않는다. 계정 `sim` · `bridge` · `grader` 가 ACL 로 필요한 토픽만 쓴다.
- 브라우저는 REST 와 SSE 만 쓰고 브로커에는 붙지 않는다.
- 방 이름 · 정원 · 기기 배치는 코드에 없다. 토픽과 메시지에서 읽는다.

| 경로 | 내용 |
|---|---|
| `compose.yaml` | 서비스 3개 (mosquitto · sim · app) |
| `sim.yaml` · `sensor-sim/` | 시뮬레이터 설정과 키트의 시뮬레이터 (코드 수정 없음) |
| `mosquitto/` | 브로커 설정, ACL, 계정 파일을 만드는 시작 스크립트 |
| `grading.json` | 채점기가 읽는 포트 · 계정 |
| `app/main.py` | FastAPI 앱. API 를 먼저 등록하고 정적 화면을 마지막에 mount |
| `app/ingest.py` | MQTT 구독 → 큐 → 검증 → 묶음 저장 → 경보 · SSE |
| `app/validation.py` | 입력 검증 (CONTRACT 4절) |
| `app/db.py` | SQLite 스키마와 쿼리 |
| `app/status.py` | 기기 상태 판정 (online · stale · offline) |
| `app/alerts.py` | 경보 규칙과 구간 관리 |
| `app/commands.py` | 환기장치 명령 (ack 대기 · state 확인 · 멱등성) |
| `app/sse.py` | SSE 허브 |
| `app/auth.py` · `app/api.py` | 로그인 · JWT · REST 엔드포인트 |
| `app/static/` | 대시보드 (HTML · CSS · JS, 외부 라이브러리 없음) |
| `tests/` | 단위 테스트 86개 |

## API

모든 경로는 `/api/v1` 아래에 있다. 형식과 규칙은 키트의 `CONTRACT.md` 를 따른다.

| 메서드 · 경로 | 권한 | 내용 |
|---|---|---|
| `GET /health` | 없음 | `{"status":"ok"}` |
| `POST /auth/login` | 없음 | JWT 발급 |
| `GET /devices` | viewer · manager | 기기 목록과 상태 |
| `GET /readings?device_id=&from=&to=&limit=&cursor=` | viewer · manager | 측정값 (seq 오름차순, 커서 페이지) |
| `GET /alerts?from=&to=` | viewer · manager | 경보 목록 |
| `POST /devices/{device_id}/commands` | manager | 환기장치 on/off (`Idempotency-Key` 지원) |
| `GET /events?token=` | viewer · manager | SSE (`reading` · `alert` · `status`) |
| `GET /meta` · `GET /latest` | viewer · manager | 화면 전용 추가 API (prefix · 학번 · 앱–브로커 연결 상태, 기기별 최신값) |

## 주요 수치

| 항목 | 값 |
|---|---|
| stale 기준 | 마지막 데이터 뒤 30초 (vent 90초, door 는 판정 안 함) |
| 경보 병합 | 구간이 끝나고 60초 안에 재발하면 같은 구간 |
| 문 열림 경보 | 닫힘 없이 120초 |
| 명령 | ack 5초 대기 → state 로 확인 → 10초에 failed, 재전송 없음 |
| 멱등성 | 같은 `Idempotency-Key` 는 10분 동안 같은 응답 |
| 저장 묶음 | 최대 500건을 트랜잭션 하나로 |
| JWT 수명 | 120분 (`JWT_TTL_MIN`) |

## 테스트와 채점

```bash
# 단위 테스트 (저장소 루트에서)
pip install -r app/requirements.txt pytest httpx
pytest

# 공개 채점기 (키트 경로는 각자 다르다)
python3 <키트>/grader/grade.py . --sim-dir <키트>/sensor-sim
```

고장을 직접 넣어 보기:

```bash
docker compose exec sim simctl fault co2-01 spike -d 40     # 경보
docker compose exec sim simctl fault co2-01 silent -d 80    # stale
docker compose exec sim simctl fault power-02 drop -d 80    # offline
docker compose exec sim simctl clear
```

## 알고 있는 한계

- 브로커가 내려가 있거나 앱이 죽어 있는 동안의 QoS 0 메시지는 받을 수 없다.
- 브로커가 내려가면 출입문은 `online` 으로 남는다(계약상 stale 판정 대상이 아니다). 대신 화면 머리말에 "브로커 연결 끊김"과 끊긴 시각을 띄운다.
- 기기의 `seq` 가 다시 1 부터 시작하면, DB 가 남아 있는 한 새 메시지가 중복으로 처리된다.
- JWT 서명 키는 볼륨의 파일에 평문으로 있다(권한 600). 볼륨을 지우면 키가 바뀌어 다시 로그인해야 한다.
- 브로커 구간은 평문(1883)이다. 호스트에 공개하지 않는 것으로 범위를 줄였다.

AI 사용 기록은 [AI_LOG.md](AI_LOG.md) 에 있다.
