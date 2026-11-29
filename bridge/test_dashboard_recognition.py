import unittest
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
