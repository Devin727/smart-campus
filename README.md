# 스마트 캠퍼스 IoT 서비스

강의실 센서 데이터를 MQTT로 수집해 **검증 · 저장 · 상태 판정 · 경보**까지 처리하고, 웹 화면에서 실시간으로 보면서 환기장치를 제어하는 서비스입니다.

![Python](https://img.shields.io/badge/Python-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![MQTT](https://img.shields.io/badge/MQTT-Mosquitto-3C5280?style=flat-square&logo=eclipsemosquitto&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker_Compose-2496ED?style=flat-square&logo=docker&logoColor=white)

![관제 대시보드](docs/dashboard.png)

| | |
|---|---|
| 과목 | 인천대학교 임베디드시스템공학과 네트워크구조및설계 기말 프로젝트 (개인) |
| 학번 · 토픽 prefix | 202401664 · `inu/s96cf` |
| 기간 | 2026.11 ~ 2026.12 |
| 결과 | 공개 자동 채점 **70 / 70** ([리포트](grade-report/report.md)) · 단위 테스트 98개 |
| 개발 방식 | Claude Code를 활용해 구현하고 직접 검증 ([AI_LOG.md](AI_LOG.md)) |

## 핵심 기능

- **실시간 수집** — 센서 6종과 환기장치, 총 12대의 MQTT 메시지를 검증하고 중복을 제거해 SQLite에 저장
- **상태 · 경보 판정** — 기기를 online · stale · offline으로 구분하고, 이상 구간마다 경보를 한 번만 발생
- **원격 제어** — 환기장치 명령을 보낸 뒤 ack를 기다리고, ack가 없으면 실제 상태로 결과를 확인
- **3D 관제 화면** — 외부 라이브러리 없이 CSS 3D로 그린 강의실에 SSE로 받은 값을 바로 반영
- **보안** — JWT 역할별 권한(조회 / 제어), 브로커 익명 접속 차단, 계정별 토픽 ACL

## 구조

```mermaid
flowchart LR
    S["센서 시뮬레이터<br/>기기 12대"] <-->|MQTT| M["Mosquitto<br/>인증 · ACL"]
    M <-->|MQTT| A["FastAPI<br/>검증 · 판정 · 제어"]
    A <--> D[("SQLite")]
    A <-->|"REST · SSE :8000"| W["웹 대시보드"]
```

호스트에 공개하는 포트는 8000 하나입니다. 브라우저는 브로커에 직접 붙지 않고 REST와 SSE만 씁니다.

## 문제 해결

**메시지 하나가 최대 500건을 날리는 문제** — 저장을 묶음으로 처리하다 보니, `seq`가 2^70인 메시지 하나의 예외로 같은 묶음의 정상 메시지까지 버려졌습니다. 검증 범위를 64비트로 제한하고, 묶음 저장이 실패하면 한 건씩 다시 처리하게 바꿨습니다.

**ack가 늦거나 사라지는 문제** — ack를 5초 기다린 뒤 장치가 보고한 실제 상태로 성공 여부를 확인합니다. 같은 `Idempotency-Key` 요청은 명령을 다시 보내지 않고 같은 응답을 돌려줍니다.

**앱을 재시작하면 로그인이 풀리는 문제** — 서명 키를 매번 새로 만들어 기존 토큰이 모두 무효가 됐습니다. 처음 만든 키를 Docker 볼륨에 보관해 재시작 뒤에도 토큰을 유지합니다.

## 실행

Docker만 있으면 됩니다.

```bash
git clone https://github.com/Devin727/smart-campus
cd smart-campus
docker compose up -d --build
```

http://localhost:8000 에 접속해 데모 계정으로 로그인합니다.

| 아이디 | 비밀번호 | 권한 |
|---|---|---|
| `viewer` | `viewer-pass` | 조회 |
| `manager` | `manager-pass` | 조회 + 환기장치 제어 |

로컬 데모용 기본값입니다. 외부에 띄울 때는 `.env.example`을 `.env`로 복사해 바꾸세요. 종료는 `docker compose down -v`입니다. `-v` 없이 내렸다가 다시 올리면 시뮬레이터의 `seq`가 1부터 다시 시작해 남은 DB와 겹치는 메시지가 중복으로 처리됩니다.

<details>
<summary><b>고장 넣어 보기</b></summary>

```bash
docker compose exec sim simctl fault co2-01 spike -d 40     # 경보
docker compose exec sim simctl fault co2-01 silent -d 80    # stale
docker compose exec sim simctl fault power-02 drop -d 80    # offline
docker compose exec sim simctl clear
```

</details>

<details>
<summary><b>테스트</b></summary>

```bash
pip install -r app/requirements.txt pytest httpx
pytest
```

</details>

<details>
<summary><b>API</b></summary>

모든 경로는 `/api/v1` 아래에 있습니다.

| 메서드 · 경로 | 권한 | 내용 |
|---|---|---|
| `GET /health` | 없음 | 상태 확인 |
| `POST /auth/login` | 없음 | JWT 발급 |
| `GET /devices` | viewer · manager | 기기 목록과 상태 |
| `GET /readings?device_id=&from=&to=&limit=&cursor=` | viewer · manager | 측정값 (커서 페이지) |
| `GET /alerts?from=&to=` | viewer · manager | 경보 목록 |
| `POST /devices/{device_id}/commands` | manager | 환기장치 on/off (`Idempotency-Key` 지원) |
| `GET /events?token=` | viewer · manager | SSE (`reading` · `alert` · `status`) |
| `GET /meta` · `GET /latest` | viewer · manager | 브로커 연결 상태, 기기별 최신값 |

</details>

<details>
<summary><b>주요 수치</b></summary>

| 항목 | 값 |
|---|---|
| stale 기준 | 마지막 데이터 뒤 30초 (환기장치 90초, 출입문은 판정 안 함) |
| 경보 병합 | 구간이 끝나고 60초 안에 재발하면 같은 구간 |
| 문 열림 경보 | 닫힘 없이 120초 |
| 명령 | ack 5초 대기 → 상태로 확인 → 10초에 failed, 재전송 없음 |
| 멱등성 | 같은 키는 10분 동안 같은 응답 |
| 저장 묶음 | 최대 500건을 트랜잭션 하나로 |
| JWT 수명 | 120분 (`JWT_TTL_MIN`) |

</details>

## 폴더

| 경로 | 내용 |
|---|---|
| `app/` | FastAPI 서버 (수집 · 검증 · 판정 · 제어 · API) |
| `app/static/` | 대시보드 (HTML · CSS · JS) |
| `mosquitto/` | 브로커 인증 · ACL 설정 |
| `tests/` | 단위 테스트 |
| `sensor-sim/` | 수업에서 제공한 센서 시뮬레이터 (직접 만든 코드 아님) |

## 한계

- 브로커가 내려가 있거나 앱이 죽어 있는 동안의 QoS 0 메시지는 받을 수 없습니다.
- 브로커가 내려가면 출입문은 `online` 으로 남습니다. 대신 화면에 "브로커 연결 끊김"과 끊긴 시각을 띄웁니다.
- 기기의 `seq` 가 다시 1 부터 시작하면, DB 가 남아 있는 한 새 메시지가 중복으로 처리됩니다.
- JWT 서명 키는 볼륨의 파일에 평문으로 있습니다(권한 600). 볼륨을 지우면 키가 바뀌어 다시 로그인해야 합니다.
- 브로커 구간은 평문(1883)입니다. 호스트에 공개하지 않는 것으로 범위를 줄였습니다.
