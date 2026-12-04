import asyncio
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from dashboard_bridge import Bridge


class StubJudge:
    def __init__(self, result):
        self.result = result

    def judge(self, *args):
        return self.result


class FailingOnceJudge:
    def __init__(self):
        self.calls = 0

    def judge(self, *args):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError('camera device failure')
        return True, 'ㄱ', .5, '', False


class RecognitionBridgeTest(unittest.IsolatedAsyncioTestCase):
    async def test_closing_camera_during_judging_stops_bridge_and_rejects_reopen(self):
        class ClosedJudge:
            def judge(self, *args):
                raise KeyboardInterrupt()

        closed = threading.Event()
        bridge = Bridge(None, ClosedJudge(), lambda word: [], on_camera_close=closed.set)
        messages = []
        bridge.emit = AsyncMock(side_effect=lambda message: messages.append(message))
        try:
            await bridge.handle({'type': 'recognize', 'requestId': 'first', 'jamo': 'ㄱ'})
            self.assertTrue(closed.is_set())
            self.assertTrue(bridge.camera_closed.is_set())
            self.assertTrue(bridge.idle_stop.is_set())
            self.assertTrue(bridge.stop_guard.is_set())
            self.assertEqual((messages[0]['status'], messages[0]['requestId']), ('error', 'first'))
            await bridge.start_recognition({'type': 'recognize', 'requestId': 'second', 'jamo': 'ㄱ'})
            self.assertEqual((messages[-1]['status'], messages[-1]['requestId']), ('error', 'second'))
            self.assertIsNone(bridge.recognition_job)
        finally:
            bridge.hand_pool.shutdown(wait=True)
            bridge.cam_pool.shutdown(wait=True)

    async def test_closing_camera_on_idle_signals_shutdown_and_releases_idle_wait(self):
        class ClosedIdleJudge:
            def wait_while(self, *args):
                raise KeyboardInterrupt()

        closed = threading.Event()
        bridge = Bridge(None, ClosedIdleJudge(), lambda word: [], on_camera_close=closed.set)
        try:
            await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(bridge.cam_pool, bridge.idle), 2)
            self.assertTrue(closed.is_set())
            self.assertTrue(bridge.camera_closed.is_set())
            self.assertTrue(bridge.idle_stop.is_set())
            self.assertTrue(bridge.stop_guard.is_set())
        finally:
            bridge.hand_pool.shutdown(wait=True)
            bridge.cam_pool.shutdown(wait=True)

    async def test_stop_prevents_remaining_connection_checks_from_moving_hands(self):
        class Link:
            def __init__(self):
                self.started = threading.Event()
                self.release = threading.Event()
                self.calls = []
            def send(self, *args, **kwargs):
                self.calls.append(args)
                self.started.set()
                self.release.wait(5)
                return True

        link = Link()
        bridge = Bridge(link, StubJudge(None), lambda word: [])
        bridge.emit = AsyncMock()
        checks = asyncio.create_task(bridge.check_hands(bridge.stop_guard))
        try:
            self.assertTrue(await asyncio.wait_for(asyncio.to_thread(link.started.wait), 2))
            await bridge.handle({'type': 'stop'})
            link.release.set()
            await asyncio.wait_for(checks, 2)
            self.assertEqual(len(link.calls), 1)
        finally:
            link.release.set()
            bridge.hand_pool.shutdown(wait=True)
            bridge.cam_pool.shutdown(wait=True)

    async def test_stop_discards_queued_manual_command_and_rejects_duplicates(self):
        class Link:
            def __init__(self):
                self.calls = []
            def send(self, *args, **kwargs):
                self.calls.append(args)
                return True

        link = Link()
        bridge = Bridge(link, StubJudge(None), lambda word: [])
        entered, release = threading.Event(), threading.Event()
        messages = []
        bridge.emit = AsyncMock(side_effect=lambda message: messages.append(message))
        def occupy_worker():
            entered.set()
            release.wait(5)
        occupied = bridge.hand_pool.submit(occupy_worker)
        try:
            self.assertTrue(await asyncio.wait_for(asyncio.to_thread(entered.wait), 2))
            await bridge.start_manual({'type': 'test', 'hand': 1, 'jamo': 'ㄱ'})
            await asyncio.sleep(0)  # let the manual job enter the hand queue
            await bridge.start_manual({'type': 'praise', 'hand': 1})
            self.assertTrue(any(m['type'] == 'send_error' and m['command'] == 'praise' for m in messages))
            await bridge.handle({'type': 'stop'})
            self.assertTrue(any(m['type'] == 'stopped' for m in messages))
            release.set()
            await asyncio.wrap_future(occupied)
            await asyncio.wait_for(bridge.manual_job, 2)
            self.assertEqual(link.calls, [])
            self.assertFalse(any(m['type'] == 'test_result' for m in messages))
        finally:
            release.set()
            bridge.hand_pool.shutdown(wait=True)
            bridge.cam_pool.shutdown(wait=True)

    async def test_estop_does_not_claim_to_interrupt_running_motor_command(self):
        class Link:
            def __init__(self):
                self.started = threading.Event()
                self.release = threading.Event()
                self.calls = []
            def send(self, *args, **kwargs):
                self.calls.append(args)
                self.started.set()
                self.release.wait(5)
                return True

        link = Link()
        bridge = Bridge(link, StubJudge(None), lambda word: [])
        messages = []
        bridge.emit = AsyncMock(side_effect=lambda message: messages.append(message))
        try:
            await bridge.start_manual({'type': 'praise', 'hand': 1})
            self.assertTrue(await asyncio.wait_for(asyncio.to_thread(link.started.wait), 2))
            await asyncio.wait_for(bridge.handle({'type': 'estop'}), 1)
            self.assertTrue(any(m['type'] == 'stopped' and m['estop'] for m in messages))
            self.assertFalse(bridge.manual_job.done())
            link.release.set()
            await asyncio.wait_for(bridge.manual_job, 2)
            self.assertEqual(link.calls, [(3, 'ㅎ')])   # 11/29: 칭찬은 3번 손
            self.assertFalse(any(m['type'] == 'step' and m['state'] == 'end' for m in messages))
        finally:
            link.release.set()
            bridge.hand_pool.shutdown(wait=True)
            bridge.cam_pool.shutdown(wait=True)

    async def test_same_socket_processes_estop_during_manual_motor_command(self):
        class Link:
            def __init__(self):
                self.started = threading.Event()
                self.release = threading.Event()
            def send(self, *args, **kwargs):
                self.started.set()
                self.release.wait(5)
                return True

        class Socket:
            def __init__(self):
                self.incoming = asyncio.Queue()
                self.outgoing = asyncio.Queue()
            def __aiter__(self):
                return self
            async def __anext__(self):
                item = await self.incoming.get()
                if item is None:
                    raise StopAsyncIteration
                return json.dumps(item)
            async def send(self, text):
                await self.outgoing.put(json.loads(text))

        link = Link()
        bridge = Bridge(link, StubJudge(None), lambda word: [])
        bridge.check_hands = AsyncMock()
        socket = Socket()
        serving = asyncio.create_task(bridge.serve(socket))
        try:
            await socket.incoming.put({'type': 'test', 'hand': 1, 'jamo': 'ㄱ'})
            step = await asyncio.wait_for(socket.outgoing.get(), 1)
            self.assertEqual(step['type'], 'step')
            self.assertTrue(await asyncio.wait_for(asyncio.to_thread(link.started.wait), 2))
            await socket.incoming.put({'type': 'estop'})
            stopped = await asyncio.wait_for(socket.outgoing.get(), 1)
            self.assertEqual((stopped['type'], stopped['estop']), ('stopped', True))
            self.assertFalse(bridge.manual_job.done())
        finally:
            link.release.set()
            if bridge.manual_job:
                await bridge.manual_job
            await socket.incoming.put(None)
            await serving
            bridge.hand_pool.shutdown(wait=True)
            bridge.cam_pool.shutdown(wait=True)

    async def test_same_socket_remains_responsive_while_camera_is_judging(self):
        class WaitingJudge:
            def __init__(self):
                self.started = threading.Event()
                self.release = threading.Event()
                self.calls = 0

            def judge(self, *args):
                self.calls += 1
                self.started.set()
                if not self.release.wait(5):
                    raise RuntimeError('test timeout')
                return True, 'ㄱ', 0.5, '', False

        class Socket:
            def __init__(self):
                self.incoming = asyncio.Queue()
                self.outgoing = asyncio.Queue()

            def __aiter__(self):
                return self

            async def __anext__(self):
                item = await self.incoming.get()
                if item is None:
                    raise StopAsyncIteration
                return json.dumps(item)

            async def send(self, text):
                await self.outgoing.put(json.loads(text))

        judge = WaitingJudge()
        bridge = Bridge(None, judge, lambda word: [])
        bridge.check_hands = AsyncMock()
        socket = Socket()
        serving = asyncio.create_task(bridge.serve(socket))
        try:
            await socket.incoming.put({'type': 'recognize', 'requestId': 'first', 'jamo': 'ㄱ'})
            self.assertTrue(await asyncio.wait_for(asyncio.to_thread(judge.started.wait), 2))
            await socket.incoming.put({'type': 'stop'})
            stopped = await asyncio.wait_for(socket.outgoing.get(), 1)
            self.assertEqual(stopped['type'], 'stopped')
            self.assertFalse(judge.release.is_set())
            await socket.incoming.put({'type': 'recognize', 'requestId': 'second', 'jamo': 'ㄴ'})
            busy = await asyncio.wait_for(socket.outgoing.get(), 1)
            self.assertEqual((busy['type'], busy['status'], busy['requestId']), ('recog', 'error', 'second'))
            self.assertEqual(judge.calls, 1)
            judge.release.set()
            result = await asyncio.wait_for(socket.outgoing.get(), 2)
            self.assertEqual((result['type'], result['requestId']), ('recog', 'first'))
        finally:
            judge.release.set()
            await socket.incoming.put(None)
            await serving
            if bridge.recognition_job:
                await bridge.recognition_job
            bridge.cam_pool.shutdown(wait=True)
            bridge.hand_pool.shutdown(wait=True)

    async def test_demo_done_echoes_request_id_without_breaking_other_jobs(self):
        step = SimpleNamespace(sign=SimpleNamespace(supported=True, shape='ㄱ'), hand=None)
        bridge = Bridge(None, StubJudge(None), lambda word: [step])
        messages = []
        async def emit(message):
            messages.append(message)
        bridge.emit = emit
        try:
            await bridge.handle({'type': 'demo', 'requestId': 'demo-new', 'jamo': 'ㄱ', 'stepMs': 0, 'popupMs': 0, 'gapMs': 0})
            await bridge.job
            self.assertEqual(messages[-1]['type'], 'done')
            self.assertEqual(messages[-1]['requestId'], 'demo-new')
            await bridge.handle({'type': 'express', 'word': 'ㄱ', 'stepMs': 0, 'popupMs': 0, 'gapMs': 0})
            await bridge.job
            self.assertEqual(messages[-1]['type'], 'done')
            self.assertIsNone(messages[-1]['requestId'])
        finally:
            bridge.cam_pool.shutdown(wait=True)
            bridge.hand_pool.shutdown(wait=True)

    async def test_unsupported_input_returns_correlated_error_without_motor_commands(self):
        valid = SimpleNamespace(sign=SimpleNamespace(supported=True, shape='ㄱ'), hand=1)
        invalid = SimpleNamespace(sign=SimpleNamespace(supported=False, source='12'), hand=None)
        link = SimpleNamespace(send=Mock(return_value=True))
        for command in ('express', 'demo'):
            with self.subTest(command=command):
                bridge = Bridge(link, StubJudge(None), lambda word: [valid, invalid])
                messages = []
                bridge.emit = AsyncMock(side_effect=lambda message: messages.append(message))
                try:
                    await bridge.handle({'type': command, 'word': '가12', 'requestId': 'invalid-1'})
                    await bridge.job
                    self.assertEqual(len(messages), 1)
                    self.assertEqual((messages[0]['type'], messages[0]['command'], messages[0]['requestId']),
                                     ('send_error', command, 'invalid-1'))
                    self.assertIn('12', messages[0]['msg'])
                    link.send.assert_not_called()
                finally:
                    bridge.cam_pool.shutdown(wait=True)
                    bridge.hand_pool.shutdown(wait=True)

    async def test_empty_input_returns_error_instead_of_success(self):
        bridge = Bridge(None, StubJudge(None), lambda word: [])
        messages = []
        bridge.emit = AsyncMock(side_effect=lambda message: messages.append(message))
        try:
            await bridge.handle({'type': 'demo', 'jamo': ' ', 'requestId': 'empty'})
            await bridge.job
            self.assertEqual((messages[0]['type'], messages[0]['command'], messages[0]['requestId']),
                             ('send_error', 'demo', 'empty'))
        finally:
            bridge.cam_pool.shutdown(wait=True)
            bridge.hand_pool.shutdown(wait=True)

    async def test_supported_spaced_numbers_still_finish(self):
        from hand_assign import plan_word
        link = SimpleNamespace(send=Mock(return_value=True))
        bridge = Bridge(link, StubJudge(None), plan_word)
        messages = []
        bridge.emit = AsyncMock(side_effect=lambda message: messages.append(message))
        try:
            await bridge.handle({'type': 'express', 'word': '1 10', 'requestId': 'valid',
                                 'stepMs': 0, 'popupMs': 0, 'gapMs': 0})
            await bridge.job
            starts = [m['jamo'] for m in messages if m['type'] == 'step' and m['state'] == 'start']
            self.assertEqual(starts, ['1', '10'])
            self.assertEqual([m['requestId'] for m in messages if m['type'] == 'done'], ['valid'])
            self.assertFalse(any(m['type'] == 'send_error' for m in messages))
        finally:
            bridge.cam_pool.shutdown(wait=True)
            bridge.hand_pool.shutdown(wait=True)

    async def run_judge(self, result):
        bridge = Bridge(None, StubJudge(result), lambda word: [])
        messages = []

        async def emit(message):
            messages.append(message)

        bridge.emit = emit
        try:
            await bridge.handle({'type': 'recognize', 'jamo': 'ㄱ', 'timeout': 1})
        finally:
            bridge.cam_pool.shutdown(wait=True)
            bridge.hand_pool.shutdown(wait=True)
        return messages[0]

    async def test_timeout_can_include_target_without_passing(self):
        msg = await self.run_judge((False, 'ㄱ', 1.0, 'timeout', False))
        self.assertEqual(msg['jamo'], 'ㄱ')
        self.assertIs(msg['ok'], False)

    async def test_success_and_older_four_item_judge(self):
        msg = await self.run_judge((True, 'ㄱ', .7, 'passed'))
        self.assertIs(msg['ok'], True)
        self.assertEqual(msg['ms'], 700)

    async def test_non_boolean_is_not_a_pass(self):
        msg = await self.run_judge(('true', 'ㄱ', .7, 'invalid'))
        self.assertIs(msg['ok'], False)

    async def test_camera_failure_emits_error_and_allows_retry(self):
        bridge = Bridge(None, FailingOnceJudge(), lambda word: [])
        messages = []

        async def emit(message):
            messages.append(message)

        bridge.emit = emit
        try:
            await bridge.handle({'type': 'recognize', 'requestId': 'old-request', 'jamo': 'ㄱ', 'timeout': 1})
            self.assertEqual(messages[0]['status'], 'error')
            self.assertEqual(messages[0]['requestId'], 'old-request')
            self.assertIs(messages[0]['ok'], False)
            self.assertIsNone(messages[0]['ms'])
            self.assertFalse(bridge.idle_stop.is_set())
            self.assertNotIn('camera device failure', messages[0]['note'])
            await bridge.handle({'type': 'recognize', 'requestId': 'new-request', 'jamo': 'ㄱ', 'timeout': 1})
            self.assertEqual(messages[1]['status'], 'complete')
            self.assertEqual(messages[1]['requestId'], 'new-request')
            self.assertIs(messages[1]['ok'], True)
            self.assertFalse(bridge.idle_stop.is_set())
        finally:
            bridge.cam_pool.shutdown(wait=True)
            bridge.hand_pool.shutdown(wait=True)


if __name__ == '__main__':
    unittest.main()


class FakeCv2:
    IMWRITE_JPEG_QUALITY = 1

    def __init__(self):
        self.circles = 0

    def circle(self, *args):
        self.circles += 1

    def resize(self, frame, size):
        return SimpleNamespace(shape=(size[1], size[0], 3))

    def imencode(self, ext, frame, params):
        return True, SimpleNamespace(tobytes=lambda: frame.shape[1].to_bytes(2, 'big'))


class WebJudgeTest(unittest.TestCase):
    """11/29 시연 문제 2: 카메라 창 대신 대시보드로 화면 보내기"""

    def make(self):
        from dashboard_bridge import web_judge

        class Base:   # CamJudge 대신 (웹캠·모델 없이)
            def __init__(self):
                self.cv2 = FakeCv2()

        sent = []
        return web_judge(Base, sent.append)(), sent

    def test_sends_small_frame_with_status_line_only(self):
        import base64
        judge, sent = self.make()
        frame = SimpleNamespace(shape=(720, 1280, 3))
        lines = [("따라 하기:  ㄱ", 40, 0), ("인식: ㄴ", 28, 0), ("", 24, 0), ("남은 9초   s 건너뛰기  q 끝", 20, 0)]
        judge.show(judge.compose(frame, [SimpleNamespace(x=.5, y=.5)], "t", "ㄱ", lines))
        self.assertEqual(judge.cv2.circles, 1)
        self.assertEqual(sent[0]["type"], "frame")
        self.assertEqual(sent[0]["text"], "인식: ㄴ")
        self.assertEqual(int.from_bytes(base64.b64decode(sent[0]["jpg"]), 'big'), 640)   # 가로 640으로 줄임

    def test_throttles_frames_and_has_no_keyboard(self):
        judge, sent = self.make()
        frame = SimpleNamespace(shape=(480, 640, 3))
        for _ in range(5):
            judge.show(judge.compose(frame, None, "t", None, [("다음 문제 준비 중", 36, 0)]))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["text"], "다음 문제 준비 중")
        self.assertIsNone(judge.key())


class AutoExitTest(unittest.IsolatedAsyncioTestCase):
    async def test_last_client_leaving_calls_hook(self):
        left = Mock()
        bridge = Bridge(SimpleNamespace(send=lambda *a, **k: True), StubJudge(None), lambda w: [], on_last_client=left)

        class Ws:
            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

        await bridge.serve(Ws())
        left.assert_called_once()
