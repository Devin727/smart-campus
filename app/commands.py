"""제어 명령: REST 요청 → MQTT cmd 발행 → ack 대기 → (ack 가 없으면) 데이터 토픽의 state 로 확인.

    acked           : ack 를 받았다
    state_confirmed : ack 는 없었지만 기기가 보낸 데이터의 state 가 바뀐 것을 확인했다
    failed          : 둘 다 확인하지 못했다

명령은 한 번만 발행한다. 응답이 없다고 새 cmd_id 로 다시 보내면 기기가 두 번 동작할 수 있다.
전달 보장은 QoS 1 에 맡기고, 서버는 "결과를 얼마나 기다릴지" 만 정한다.
"""
import asyncio
import json
import logging
import secrets
import time

import config
import db

log = logging.getLogger("commands")

ACK_WAIT_S = 5.0          # ack 만 기다리는 시간. 정상이면 1초 안에 온다
TOTAL_WAIT_S = 10.0       # 이 안에 ack 도 state 변화도 없으면 failed (응답 한도 15초보다 여유 있게)
POLL_S = 0.1
IDEMPOTENCY_TTL_MS = 10 * 60 * 1000


class Commands:
    def __init__(self, ingest):
        self.ingest = ingest
        self.pending: dict[str, asyncio.Future] = {}       # cmd_id → ack 를 기다리는 Future
        self.inflight: dict[tuple, asyncio.Task] = {}      # (기기, Idempotency-Key) → 처리 중인 명령

    async def send(self, device, action: str, key: str | None) -> dict:
        """명령을 보내고 결과를 돌려준다. 같은 key 가 10분 안에 다시 오면 발행 없이 같은 응답을 준다."""
        if key is None:
            return await self.execute(device, action, None)
        slot = (device.device_id, key)
        task = self.inflight.get(slot)
        if task is None:
            saved = await self.ingest.db_call(db.find_command, device.device_id, key,
                                              int(time.time() * 1000) - IDEMPOTENCY_TTL_MS)
            if saved:
                log.info("같은 Idempotency-Key 재요청 — 저장된 응답 반환 (%s)", saved["cmd_id"])
                return {"cmd_id": saved["cmd_id"], "result": saved["result"], "state": saved["state"]}
            # 첫 요청이 아직 ack 를 기다리는 중에 같은 key 가 또 오면 같은 작업의 결과를 함께 기다린다
            task = self.inflight.get(slot)
            if task is None:
                task = asyncio.create_task(self.execute(device, action, key))
                self.inflight[slot] = task
                task.add_done_callback(lambda _: self.inflight.pop(slot, None))
        # shield: 한 요청의 연결이 끊겨도 함께 기다리는 다른 요청과 저장은 계속된다
        return await asyncio.shield(task)

    async def execute(self, device, action: str, key: str | None) -> dict:
        cmd_id = f"c-{secrets.token_hex(8)}"
        sent_at = int(time.time() * 1000)
        ack_future = asyncio.get_running_loop().create_future()
        self.pending[cmd_id] = ack_future
        try:
            result, state = await self.publish_and_wait(device, action, cmd_id, sent_at, ack_future)
        finally:
            self.pending.pop(cmd_id, None)
        log.info("명령 %s %s %s → %s (%.1f초)", cmd_id, device.device_id, action, result,
                 time.time() - sent_at / 1000)
        await self.ingest.db_call(db.save_command, cmd_id, key, device.device_id, action, result, state, sent_at)
        return {"cmd_id": cmd_id, "result": result, "state": state}

    async def publish_and_wait(self, device, action, cmd_id, sent_at, ack_future) -> tuple[str, str | None]:
        client = self.ingest.client
        if client is None or not client.is_connected():
            return "failed", device.state                    # 브로커에 붙어 있지 않으면 보낼 수 없다
        topic = f"{config.TOPIC_PREFIX}/{device.room}/{device.type}/{device.device_id}/cmd"
        client.publish(topic, json.dumps({"cmd_id": cmd_id, "action": action}), qos=1)

        def confirmed_by_state() -> bool:
            if device.state != action or device.state_at is None or device.state_at < sent_at:
                return False
            # 기기가 데이터에 마지막으로 적용한 cmd_id 를 실어 주면 "내 명령" 인지까지 확인한다
            return device.last_cmd in (None, cmd_id)

        deadline = time.monotonic() + TOTAL_WAIT_S
        ack_deadline = time.monotonic() + ACK_WAIT_S
        while time.monotonic() < deadline:
            if ack_future.done():
                ack = ack_future.result()
                if ack.get("result") == "ok":
                    return "acked", ack.get("state") if ack.get("state") in ("on", "off") else device.state
                return "failed", device.state                # 기기가 명령을 거부했다
            # ack 를 우선 기다리고, 그 시간이 지나면 state 로 확인되는 즉시 응답한다
            if time.monotonic() >= ack_deadline and confirmed_by_state():
                return "state_confirmed", device.state
            await asyncio.sleep(POLL_S)
        return "failed", device.state

    def on_ack(self, payload: bytes) -> None:
        """ack 토픽 메시지 (이벤트 루프에서 호출)."""
        try:
            ack = json.loads(payload)
            cmd_id = ack["cmd_id"]
        except (ValueError, KeyError, TypeError):
            return
        future = self.pending.get(cmd_id) if isinstance(cmd_id, str) else None
        if future is not None and not future.done():
            future.set_result(ack)
        else:
            # 이미 응답한 뒤에 도착한 ack. 기록만 하고 명령을 다시 보내지 않는다.
            log.info("늦은 ack %s — 이미 응답한 명령", cmd_id)
