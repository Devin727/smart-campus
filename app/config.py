"""환경 변수에서 읽는 설정. 값은 compose.yaml 이 넣어 준다."""
import os
import secrets

# 컨테이너 안에서 localhost 는 자기 자신이다. 브로커는 compose 서비스 이름으로 찾는다.
MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "bridge")
MQTT_PW = os.getenv("MQTT_PW", "")

# 내 토픽의 앞 두 칸. 방 이름은 여기에 없다 — 도착한 토픽에서 읽는다.
TOPIC_PREFIX = os.getenv("TOPIC_PREFIX", "inu/s96cf").strip("/")

DB_PATH = os.getenv("DB_PATH", "campus.db")

# 화면 머리말에 보여 줄 학번 (캡처에서 누구의 스택인지 드러나게)
STUDENT_ID = os.getenv("STUDENT_ID", "")

# 로그인 계정 (역할 = 사용자 이름). 비밀번호는 compose.yaml 이 넣어 준다.
ACCOUNTS = {
    "viewer": os.getenv("VIEWER_PW", ""),
    "manager": os.getenv("MANAGER_PW", ""),
}

# JWT 서명 키. 코드 · compose · Git 어디에도 기본값을 적지 않는다.
# 비어 있으면 시작할 때 무작위로 만든다 — 앱이 재시작되면 이전 토큰은 모두 무효가 된다.
JWT_SECRET = os.getenv("JWT_SECRET", "") or secrets.token_urlsafe(48)
JWT_TTL_MIN = int(os.getenv("JWT_TTL_MIN", "120"))
