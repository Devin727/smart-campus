FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

EXPOSE 8000
# 0.0.0.0 으로 bind 해야 컨테이너 밖(호스트)에서 접속할 수 있다
# SSE 처럼 끝나지 않는 연결이 있으면 uvicorn 은 종료 신호를 받고도 계속 기다린다. 2초 뒤에는 연결을 끊고
# 종료 절차(MQTT DISCONNECT, DB 닫기)로 넘어가게 한다 — 안 그러면 10초 뒤 SIGKILL 로 죽는다.
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "2"]
