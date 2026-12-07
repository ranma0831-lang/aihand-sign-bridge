// 중앙 PC(FastAPI)와 주고받는 통로. ?ws=ws://주소 가 있으면 진짜 서버, 없으면 가짜 데이터.
// 메시지 형식은 dashboard/README.md 참고.
import { KEYS } from './angleTable.js';

// 쓰는 손 번호. 11/27 회의: 1·2번 손 통합, 2번은 예비 (control hand_assign.SPARE_HANDS)
export const HANDS = [1, 3, 4, 5];
// 화면에 보이는 번호: 실제 손 1·3·4·5 → 1·2·3·4 (손 펌웨어·중앙 PC 번호는 그대로). 예비 손(2번)은 '예비'
export const handNo = (id) => HANDS.indexOf(id) + 1 || '예비';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

export function createBus(url) {
  return url ? wsBus(url) : mockBus();
}

export function wsBus(url, { WebSocketCtor = WebSocket, schedule = setTimeout } = {}) {
  const fns = new Set();
  const emit = (m) => fns.forEach((f) => f(m));
  let ws;
  const open = () => {
    ws = new WebSocketCtor(url);
    ws.onopen = () => { emit({ type: 'conn', ok: true }); };
    ws.onmessage = (e) => { try { emit(JSON.parse(e.data)); } catch { /* 형식이 틀린 메시지는 무시 */ } };
    ws.onclose = () => { emit({ type: 'conn', ok: false }); schedule(open, 2000); };
  };
  open();
  return {
    real: true,
    on(f) {
      fns.add(f);
      // The socket may have opened before React's subscription effect ran.
      // Deliver the current open state to this subscriber, without replaying
      // commands or broadcasting a duplicate connection event to others.
      if (ws.readyState === 1) f({ type: 'conn', ok: true });
      return () => fns.delete(f);
    },
    send(m) {
      // Never queue robot commands across disconnects: replay could make the
      // hand move long after the operator intended. Report failure on a later
      // task so subscribers can register the request id before the event.
      try {
        if (ws.readyState === 1) { ws.send(JSON.stringify(m)); return true; }
      } catch { /* A close can race the readyState check. */ }
      const msg = m?.type === 'estop'
        ? '연결이 끊겨 긴급 정지 명령이 전달되지 않았습니다.'
        : '연결이 끊겨 명령이 전달되지 않았습니다. 연결 후 다시 시도해 주세요.';
      schedule(() => emit({ type: 'send_error', command: m?.type, requestId: m?.requestId ?? null, msg }), 0);
      return false;
    },
  };
}

// 가짜 중앙 PC + 가짜 인식기: 역할 1·3이 보낼 메시지를 같은 형식으로 흉내 낸다
export function mockBus() {
  const fns = new Set();
  const emit = (m) => setTimeout(() => fns.forEach((f) => f(m)), 0);
  let run = 0, paused = false, greeted = false;

  async function play(plan, { stepMs = 1200, gapMs = 250, popupMs = 3000, requestId }) {
    const my = ++run; paused = false;
    const t0 = performance.now();
    for (let i = 0; i < plan.length; i++) {
      while (paused && my === run) await wait(100);
      if (my !== run) return;
      const { jamo, hand, hint } = plan[i];
      emit({ type: 'step', i, jamo, hand, state: 'start' });
      await wait(hand == null || hint ? Math.max(stepMs, popupMs) : stepMs); // 그림 팝업 글자는 더 오래
      if (my !== run) return;
      emit({ type: 'step', i, jamo, hand, state: 'end' });
      await wait(gapMs);
    }
    if (my === run) emit({ type: 'done', requestId, ms: Math.round(performance.now() - t0) });
  }

  return {
    real: false,
    on(f) {
      fns.add(f);
      if (!greeted) { greeted = true; for (const h of HANDS) emit({ type: 'hand_status', hand: h, connected: true }); }
      return () => fns.delete(f);
    },
    async send(m) {
      switch (m.type) {
        case 'express': play(m.plan, m); break;
        case 'demo': play([{ jamo: m.jamo, hand: m.hand }], m); break;
        case 'pause': paused = true; emit({ type: 'paused' }); break;
        case 'resume': paused = false; emit({ type: 'resumed' }); break;
        case 'stop': run++; emit({ type: 'stopped' }); break;
        case 'estop': run++; emit({ type: 'stopped', estop: true }); break;
        case 'praise':
          emit({ type: 'step', i: -1, jamo: '칭찬', hand: m.hand, state: 'start' });
          await wait(900);
          emit({ type: 'step', i: -1, jamo: '칭찬', hand: m.hand, state: 'end' });
          break;
        case 'test': { // 개별 손 테스트: 10% 확률로 실패를 흉내 낸다
          emit({ type: 'step', i: -1, jamo: m.jamo, hand: m.hand, state: 'start' });
          const ms = 900 + Math.round(Math.random() * 400);
          await wait(ms);
          emit({ type: 'test_result', hand: m.hand, jamo: m.jamo, ok: Math.random() > 0.1, ms });
          break;
        }
        case 'recognize': { // 사용자가 손을 2초쯤 들고 있다고 치고 70% 확률로 정답
          const start = performance.now();
          await wait(1800 + Math.random() * 600);
          const ok = Math.random() < 0.7;
          const jamo = ok ? m.jamo : KEYS.filter((j) => j !== m.jamo)[Math.floor(Math.random() * (KEYS.length - 1))];
          emit({ type: 'recog', requestId: m.requestId, jamo, ok, prob: null, ms: Math.round(performance.now() - start) });
          break;
        }
        default: break; // system 등은 가짜 PC가 따로 할 일이 없다
      }
    },
  };
}
