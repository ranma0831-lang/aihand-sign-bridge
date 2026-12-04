"""
웹 대시보드 ↔ 이정민 님 중앙 프로그램(control/) 다리 (WebSocket)

대시보드는 화면, 손 제어·인식은 이정민 님 코드가 그대로 맡는다. 이 파일은 둘을 이어 주기만 한다.
- 단어 → 순서·맡는 손: control/hand_assign.plan_word
- 손에 보내기: control/hand_link.HandLink (중계 micro:bit → 무선 → 손, 받음/동작 끝 응답)
- 따라 하기 인식: control/one_loop.CamJudge (웹캠 + recognition 모델, 글자/숫자 모드)
메시지 형식: dashboard/README.md "메시지 형식"

설치 (recognition/.venv 파이썬에): pip install websockets pyserial
실행 (이 파일을 14조_AiHand_프로그램/control 폴더에 넣었을 때)
  python dashboard_bridge.py --fake --sim     손·웹캠 없이 (가짜 중계, 인식은 항상 정답)
  python dashboard_bridge.py --fake           가짜 손 + 실제 웹캠 인식
  python dashboard_bridge.py --port COM5      실제 중계 micro:bit + 웹캠
  python dashboard_bridge.py --window         예전처럼 PC에 카메라 창 띄우기 (기본은 대시보드 안에 카메라 화면)
대시보드를 닫고 EXIT_GRACE초 동안 다시 연결이 없으면 스스로 끝난다 (11/29 시연 문제 2)
다른 위치에서 실행하면 --control 로 control 폴더를 알려 주기
대시보드: https://ranma0831-lang.github.io/aihand-sign-bridge/?ws=ws://localhost:8765
  (https 페이지에서도 localhost로는 ws:// 연결이 된다)
"""
import argparse
import asyncio
import base64
import json
import math
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCREEN_HINT = set()   # main()에서 control/word_to_sign.py 값으로 바꿈

PRAISE_HAND = 3   # 11/29 시연 문제 4: 칭찬(따봉)은 3번 손. main()에서 hand_assign.PRAISE_HAND로 바꿈
HANDS = (1, 2, 3, 4, 5)   # main()에서 control/hand_assign.py의 쓰는 손(예비 손 빼고)으로 바꿈
ALIAS = {"쉼": "펼침", "칭찬": "ㅎ"}   # 대시보드 이름 → control 모양 이름
EXIT_GRACE = 20   # 초. 새로 고침·잠깐 끊김으로는 안 끝나게


def web_judge(CamJudge, send):
    """카메라 창 대신 대시보드로 화면을 보내는 CamJudge (11/29 시연 문제 2: 파이썬 창 띄우지 않기).
    인식·판정은 CamJudge 그대로, 그리기(compose·show)와 키 입력만 바꾼다"""
    class WebJudge(CamJudge):
        last_sent = 0.0

        def compose(self, frame, pts, title, target, lines, force_guide=False):
            if pts is not None:   # 손 점을 찍어 손이 잡혔는지 보이게
                h, w = frame.shape[:2]
                for p in pts:
                    self.cv2.circle(frame, (int(p.x * w), int(p.y * h)), 4, (0, 220, 255), -1)
            # 글자·그림은 대시보드가 그리므로 인식 상태 줄만 보냄 (s·q 키 안내는 창에서만 쓰던 것)
            text = " · ".join(t for t, _, _ in lines if t and not t.startswith("따라 하기") and "건너뛰기" not in t)
            return frame, text

        def show(self, img):
            now = time.monotonic()
            if now - self.last_sent < 1 / 12:   # 초당 12장이면 따라 하기에 충분
                return
            self.last_sent = now
            frame, text = img
            h, w = frame.shape[:2]
            if w > 640:
                frame = self.cv2.resize(frame, (640, round(h * 640 / w)))
            ok, jpg = self.cv2.imencode(".jpg", frame, [self.cv2.IMWRITE_JPEG_QUALITY, 70])
            if ok:
                send({"type": "frame", "jpg": base64.b64encode(jpg.tobytes()).decode(), "text": text})

        def key(self, wait=1):   # 창이 없으니 키 입력도 없음 (건너뛰기·끝은 대시보드 쪽 시간 초과·정지로)
            time.sleep(wait / 1000)
            return None

    return WebJudge


class Bridge:
    def __init__(self, link, judge, plan_word, on_camera_close=None, on_last_client=None):
        self.link, self.judge, self.plan_word = link, judge, plan_word
        self.clients = set()
        self.job = None                 # 지금 하는 표현·시범 (asyncio.Task)
        self.recognition_job = None     # 카메라 판정은 한 번에 하나만
        self.manual_job = None          # 직접 테스트·칭찬 명령도 한 번에 하나만
        self.stop_guard = threading.Event()
        self.paused = asyncio.Event()
        self.paused.set()               # set = 진행, clear = 일시정지
        # 손 통신은 한 줄로 (중계 micro:bit 하나라서 동시에 보내지 않게), 웹캠 창은 늘 같은 스레드에서
        self.hand_pool = ThreadPoolExecutor(1)
        self.cam_pool = ThreadPoolExecutor(1)
        self.idle_stop = threading.Event()   # set = 대기 화면 끝내기
        self.camera_closed = threading.Event()
        self.on_camera_close = on_camera_close
        self.on_last_client = on_last_client   # 대시보드가 모두 닫혔을 때

    def close_camera_session(self):
        """A closed OpenCV window ends the bridge, even from its worker thread."""
        if self.camera_closed.is_set():
            return
        self.camera_closed.set()
        # Do not send queued motor operations after the user closes the app.
        # An operation already sent to hardware may still finish normally.
        self.stop_guard.set()
        self.idle_stop.set()
        if self.on_camera_close is not None:
            self.on_camera_close()

    def idle(self):
        """다음 문제를 기다리는 동안 웹캠 창을 계속 그림 (안 그리면 Windows가 '응답 없음'으로 바꿈)"""
        if not hasattr(self.judge, "wait_while"):   # wait_while이 없는 예전 one_loop
            return
        try:
            self.judge.wait_while(self.idle_stop.wait, "대시보드 학습", [("다음 문제 준비 중", 36, (255, 255, 0))])
        except KeyboardInterrupt:   # 웹캠 창에서 q 또는 X
            self.close_camera_session()

    async def emit(self, msg):
        data = json.dumps(msg, ensure_ascii=False)
        for ws in list(self.clients):
            try:
                await ws.send(data)
            except Exception:
                self.clients.discard(ws)

    async def hand(self, fn, *args, guard=None):
        # 다른 서보 명령 뒤에 대기하는 중 정지됐다면 장치에 보내지 않는다.
        def send_if_current():
            if guard is not None and guard.is_set():
                return None
            return fn(*args)
        return await asyncio.get_running_loop().run_in_executor(self.hand_pool, send_if_current)

    async def check_hands(self, guard=None):
        """접속하면 손마다 '펼침'을 보내 받음 응답으로 연결 확인"""
        guard = guard if guard is not None else self.stop_guard
        for h in HANDS:
            ok = await self.hand(lambda h=h: self.link.send(h, "펼침", wait_done=False), guard=guard)
            if guard.is_set():
                return
            await self.emit({"type": "hand_status", "hand": h, "connected": bool(ok)})

    async def play(self, word, step_ms, gap_ms, popup_ms=3000, request_id=None, guard=None, command="express"):
        """단어를 손으로 보여 줌. 대시보드가 그림 팝업을 띄우는 글자(맡을 손 없음, 화면 안내 ㅓ ㅕ ㅔ ㅖ)는
        사람이 그림을 볼 수 있게 popup_ms만큼 머문 뒤 다음 글자로"""
        t0 = time.time()
        guard = guard if guard is not None else self.stop_guard
        steps = self.plan_word(word)
        unsupported = next((s.sign.source for s in steps if not s.sign.supported), None)
        if unsupported is not None or not steps:
            short = str(unsupported)[:12] if unsupported is not None else ""
            detail = f"'{short}'은(는) 지원 범위 밖입니다." if short else "표현할 수 있는 글자가 없습니다."
            await self.emit({"type": "send_error", "command": command,
                             "requestId": request_id, "msg": detail})
            return
        used = set()
        for i, st in enumerate(steps):
            await self.paused.wait()
            if guard.is_set():
                return
            shape, hand = st.sign.shape, st.hand
            hold = max(step_ms, popup_ms) if hand is None or shape in SCREEN_HINT else step_ms
            await self.emit({"type": "step", "i": i, "jamo": shape, "hand": hand, "state": "start"})
            if hand is None:
                await asyncio.sleep(hold / 1000)
            else:
                ok = await self.hand(self.link.send, hand, shape, guard=guard)
                if guard.is_set():
                    return
                if not ok:
                    await self.emit({"type": "error", "hand": hand, "msg": f"'{shape}' 전달 실패 (전원·손 번호·무선 그룹 확인)"})
                    await self.emit({"type": "stopped"})
                    return
                used.add(hand)
                await asyncio.sleep(max(0, hold - 400) / 1000)   # 사람이 볼 수 있게 잠깐 유지 (손 동작 400ms는 이미 지남)
            await self.emit({"type": "step", "i": i, "jamo": shape, "hand": hand, "state": "end"})
            await asyncio.sleep(gap_ms / 1000)
        await self.emit({"type": "done", "requestId": request_id, "ms": round((time.time() - t0) * 1000)})
        for h in sorted(used):
            await self.hand(self.link.send, h, "펼침", guard=guard)

    def start_job(self, coro):
        if self.job and not self.job.done():
            self.job.cancel()
        self.paused.set()
        self.job = asyncio.create_task(coro)

    async def start_recognition(self, message):
        """Receive further UI commands while the camera judges one attempt."""
        if self.camera_closed.is_set():
            await self.emit({"type": "recog", "requestId": message.get("requestId"),
                             "status": "error", "jamo": "", "ok": False, "prob": None,
                             "ms": None, "note": "웹캠 창이 종료되었습니다."})
            return
        if self.recognition_job and not self.recognition_job.done():
            await self.emit({"type": "recog", "requestId": message.get("requestId"),
                             "status": "error", "jamo": "", "ok": False, "prob": None,
                             "ms": None, "note": "다른 인식이 진행 중입니다. 잠시 후 다시 시도하세요."})
            return

        async def run():
            try:
                await self.handle(message)
            except Exception as exc:
                print("인식 요청 처리 실패:", type(exc).__name__)
                await self.emit({"type": "recog", "requestId": message.get("requestId"),
                                 "status": "error", "jamo": "", "ok": False, "prob": None,
                                 "ms": None, "note": "인식 요청을 처리하지 못했습니다."})

        self.recognition_job = asyncio.create_task(run())

    async def start_manual(self, message):
        """Keep receiving controls while one test or praise command is running."""
        if self.manual_job and not self.manual_job.done():
            await self.emit({"type": "send_error", "command": message.get("type"),
                             "msg": "다른 손 명령이 진행 중입니다. 잠시 후 다시 시도하세요."})
            return
        guard = self.stop_guard

        async def run():
            try:
                await self.handle(message, guard=guard)
            except Exception as exc:
                print("손 명령 처리 실패:", type(exc).__name__)
                await self.emit({"type": "send_error", "command": message.get("type"),
                                 "msg": "손 명령을 처리하지 못했습니다."})

        self.manual_job = asyncio.create_task(run())

    async def handle(self, m, *, guard=None):
        t = m.get("type")
        guard = guard if guard is not None else self.stop_guard
        step_ms, gap_ms, popup_ms = m.get("stepMs", 1200), m.get("gapMs", 250), m.get("popupMs", 3000)
        if t in ("express", "demo"):
            self.start_job(self.play(m.get("word") or m.get("jamo", ""), step_ms, gap_ms, popup_ms, m.get("requestId"), guard, t))
        elif t == "pause":
            self.paused.clear(); await self.emit({"type": "paused"})
        elif t == "resume":
            self.paused.set(); await self.emit({"type": "resumed"})
        elif t in ("stop", "estop"):
            self.stop_guard.set()
            self.stop_guard = threading.Event()
            if self.job:
                self.job.cancel()
            self.paused.set()
            await self.emit({"type": "stopped", "estop": t == "estop"})
            # 긴급 정지: 지금 동작은 손에서 끝까지 가지만 다음 글자는 보내지 않는다
        elif t == "test":
            if guard.is_set():
                return
            t0 = time.time()
            await self.emit({"type": "step", "i": -1, "jamo": m["jamo"], "hand": m["hand"], "state": "start"})
            ok = await self.hand(self.link.send, m["hand"], ALIAS.get(m["jamo"], m["jamo"]), guard=guard)
            if guard.is_set():
                return
            await self.emit({"type": "test_result", "hand": m["hand"], "jamo": m["jamo"], "ok": bool(ok), "ms": round((time.time() - t0) * 1000)})
        elif t == "praise":
            if guard.is_set():
                return
            ph = PRAISE_HAND if PRAISE_HAND in HANDS else m["hand"]   # 대시보드가 보낸 손 대신 3번 손
            await self.emit({"type": "step", "i": -1, "jamo": "칭찬", "hand": ph, "state": "start"})
            await self.hand(self.link.send, ph, "ㅎ", guard=guard)   # 엄지 척
            if guard.is_set():
                return
            await self.emit({"type": "step", "i": -1, "jamo": "칭찬", "hand": ph, "state": "end"})
        elif t == "recognize":
            target = m["jamo"]
            try:
                raw_timeout = m.get("timeout", 15)
                if isinstance(raw_timeout, bool):
                    raise ValueError("invalid timeout")
                timeout = float(raw_timeout)
                if not math.isfinite(timeout) or timeout <= 0:
                    raise ValueError("invalid timeout")
            except (TypeError, ValueError, OverflowError):
                await self.emit({"type": "recog", "requestId": m.get("requestId"),
                                 "status": "error", "jamo": "", "ok": False, "prob": None,
                                 "ms": None, "note": "제한 시간은 0보다 큰 유한한 숫자여야 합니다."})
                return
            supports_target = getattr(self.judge, "supports_target", None)
            if callable(supports_target) and not supports_target(target):
                await self.emit({"type": "recog", "requestId": m.get("requestId"),
                                 "status": "error", "jamo": "", "ok": False, "prob": None,
                                 "ms": None, "note": f"현재 인식 모델은 '{target}'을(를) 지원하지 않습니다."})
                return
            # 손으로 못 내는 글자(맡을 손 없음)면 웹캠 창에 정답 그림을 자동으로 보여 줌 (one_loop.run과 같게)
            steps = [s for s in self.plan_word(target) if s.sign.supported]
            force_guide = bool(steps) and steps[0].hand is None
            loop = asyncio.get_running_loop()
            self.idle_stop.set()   # 대기 화면을 끝내야 같은 스레드에서 판정이 시작됨
            restart_idle = False
            close_camera = False
            status = "complete"
            try:
                # 11/18 one_loop: (정답, 잡힌 글자, 걸린 초, 비고, 정답 그림 봤는지). 예전 4개짜리도 받게 앞 4개만 쓴다
                res = await loop.run_in_executor(
                    self.cam_pool, lambda: self.judge.judge(target, timeout, "", "대시보드 학습", force_guide))
                ok, got, sec, note = res[:4]
                restart_idle = True
            except KeyboardInterrupt:   # 웹캠 창에서 q
                status, ok, got, sec, note = "error", False, "", None, "웹캠 창에서 인식이 중단됐습니다."
                close_camera = True
            except Exception as e:
                # 카메라나 모델 오류를 오답으로 기록하지 않고 화면에서 재시도할 수 있게 전달한다.
                print("인식 오류:", type(e).__name__)
                status, ok, got, sec, note = "error", False, "", None, "카메라 또는 인식 프로그램에 오류가 발생했습니다."
            try:
                # CamJudge는 확신도를 따로 주지 않아서 prob는 비움. 못 알아보면 jamo가 빈 문자열
                await self.emit({"type": "recog", "requestId": m.get("requestId"), "status": status, "jamo": got or "", "ok": ok is True,
                                 "prob": None, "ms": round(sec * 1000) if sec is not None else None, "note": note})
            finally:
                # 오류나 전송 취소 후에도 이벤트를 복구한다. 실패한 카메라를 대기 루프에서 반복 호출하지 않는다.
                if close_camera:
                    self.close_camera_session()
                elif not self.camera_closed.is_set():
                    self.idle_stop.clear()
                if restart_idle and not self.camera_closed.is_set():
                    loop.run_in_executor(self.cam_pool, self.idle)

    async def serve(self, ws):
        self.clients.add(ws)
        asyncio.create_task(self.check_hands(self.stop_guard))
        try:
            async for raw in ws:
                try:
                    message = json.loads(raw)
                    if message.get("type") == "recognize":
                        await self.start_recognition(message)
                    elif message.get("type") in ("test", "praise"):
                        await self.start_manual(message)
                    else:
                        await self.handle(message)
                except Exception as e:   # 메시지 하나가 잘못돼도 다리는 계속 돈다
                    print("처리 실패:", raw[:80], e)
        finally:
            self.clients.discard(ws)
            if not self.clients and self.on_last_client:
                self.on_last_client()


def main():
    ap = argparse.ArgumentParser(description="웹 대시보드 ↔ control 다리")
    ap.add_argument("--control", default=str(Path(__file__).parent), help="control 폴더 (기본: 이 파일이 있는 폴더)")
    ap.add_argument("--fake", action="store_true", help="가짜 중계·손")
    ap.add_argument("--port", help="중계 micro:bit COM 포트 (안 넣으면 자동으로 찾음)")
    ap.add_argument("--sim", action="store_true", help="웹캠 없이 (인식은 항상 정답)")
    ap.add_argument("--cam", type=int)
    ap.add_argument("--ws-port", type=int, default=8765)
    ap.add_argument("--window", action="store_true", help="예전처럼 PC에 카메라 창 띄우기")
    ap.add_argument("--event-log", type=Path, help="선택 사항: 새 로컬 JSONL에 판정 시각만 저장")
    a = ap.parse_args()
    if a.event_log and a.sim:
        ap.error("--event-log는 실제 웹캠 판정에만 사용할 수 있습니다")

    control = Path(a.control).resolve()
    sys.path.insert(0, str(control))
    sys.path.insert(0, str(control.parent / "recognition"))
    from hand_assign import MOUNTS, plan_word
    global SCREEN_HINT, HANDS, PRAISE_HAND
    try:
        from hand_assign import PRAISE_HAND
    except ImportError:   # 예전 control
        pass
    HANDS = tuple(sorted(MOUNTS))   # 11/29: 1·2번 손 통합, 2번 예비(SPARE_HANDS) -> (1, 3, 4, 5)
    try:   # 11/25부터: 손이 짝 모양을 내고 화면 안내도 띄우는 글자 (ㅓ ㅕ ㅔ ㅖ)
        from word_to_sign import SCREEN_HINT
    except ImportError:   # 예전 control
        SCREEN_HINT = set()
    from hand_link import FakeGateway, HandLink
    from one_loop import CamJudge, SimJudge
    import websockets

    link = HandLink(FakeGateway(), log=print) if a.fake else HandLink.open(a.port, log=print)
    made = {}

    def send_frame(msg):   # 카메라 스레드 → 대시보드 (다리가 준비되기 전 화면은 버림)
        if "loop" in made:
            asyncio.run_coroutine_threadsafe(made["bridge"].emit(msg), made["loop"])

    judge = SimJudge("") if a.sim else (CamJudge if a.window else web_judge(CamJudge, send_frame))(a.cam)

    async def run():
        shutdown = asyncio.Event()
        loop = asyncio.get_running_loop()

        async def exit_if_alone():
            await asyncio.sleep(EXIT_GRACE)
            if not bridge.clients:
                print("대시보드가 닫혀서 연결 프로그램을 끝냅니다.")
                shutdown.set()

        bridge = made["bridge"] = Bridge(link, judge, plan_word,
                                         on_camera_close=lambda: loop.call_soon_threadsafe(shutdown.set),
                                         on_last_client=lambda: loop.create_task(exit_if_alone()))
        made["loop"] = loop
        async with websockets.serve(bridge.serve, "localhost", a.ws_port):
            print(f"대시보드 다리 준비: ws://localhost:{a.ws_port}  ({'가짜 손' if a.fake else '중계 micro:bit'}, {'인식 시뮬레이션' if a.sim else '웹캠 인식'})")
            print(f"대시보드 주소 뒤에 ?ws=ws://localhost:{a.ws_port} 를 붙여 여세요. 대시보드를 닫으면 {EXIT_GRACE}초 뒤 끝납니다 (Ctrl+C로 바로 끝내기)")
            await shutdown.wait()

    try:
        if a.event_log:
            from decision_events import DecisionEvents
            judge.trace = DecisionEvents(a.event_log)
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
    finally:
        if "bridge" in made:   # 대기 화면을 먼저 끝내야 웹캠을 닫을 수 있음
            made["bridge"].idle_stop.set()
            made["bridge"].stop_guard.set()
            made["bridge"].cam_pool.shutdown(wait=True)
            made["bridge"].hand_pool.shutdown(wait=True, cancel_futures=True)
        judge.close()


if __name__ == "__main__":
    main()
