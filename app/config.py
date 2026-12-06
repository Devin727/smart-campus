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
# 비어 있으면 처음 시작할 때 무작위로 만들어 DB 옆(appdata 볼륨)의 파일에 둔다.
# 매번 새로 만들면 앱이 재시작될 때마다 이미 내준 토큰이 전부 401 이 되기 때문이다 (6주차 실험 D).
# `docker compose down -v` 로 볼륨을 지우면 키도 새로 만들어진다.
JWT_KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "jwt.key")


def load_jwt_secret() -> str:
    from_env = os.getenv("JWT_SECRET", "")
    if from_env:
        return from_env
    try:
        with open(JWT_KEY_FILE, encoding="ascii") as f:
            saved = f.read().strip()
        if len(saved) >= 32:
            return saved
    except OSError:
        pass
    made = secrets.token_urlsafe(48)
    try:
        # 소유자만 읽고 쓰는 파일로 만든다. 못 쓰면 이번 실행 동안만 메모리의 키를 쓴다.
        fd = os.open(JWT_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(made)
    except OSError:
        pass
    return made


JWT_SECRET = load_jwt_secret()
JWT_TTL_MIN = int(os.getenv("JWT_TTL_MIN", "120"))
