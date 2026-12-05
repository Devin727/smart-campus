"""환경 변수에서 읽는 설정. 값은 compose.yaml 이 넣어 준다."""
import os

# 컨테이너 안에서 localhost 는 자기 자신이다. 브로커는 compose 서비스 이름으로 찾는다.
MQTT_HOST = os.getenv("MQTT_HOST", "mosquitto")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "bridge")
MQTT_PW = os.getenv("MQTT_PW", "")

# 내 토픽의 앞 두 칸. 방 이름은 여기에 없다 — 도착한 토픽에서 읽는다.
TOPIC_PREFIX = os.getenv("TOPIC_PREFIX", "inu/s96cf").strip("/")

DB_PATH = os.getenv("DB_PATH", "campus.db")
