// ③ 학습: 글자 선택 → AI Hand 시범 → 웹캠으로 따라 하기 → 정답/오답 (F-05, F-06, F-07)
import { useRef, useState } from 'react';
import { PageHead } from '../components/Shell.jsx';
import { Card, CardTitle, Icon, Pill, Ring } from '../components/ui.jsx';
import { KEYS, isScreen } from '../lib/angleTable.js';
import { useBusEvent, useSystem } from '../lib/store.jsx';
import { handNo } from '../lib/bus.js';
import { useCamera } from '../lib/useCamera.js';
import CameraBox from '../components/CameraBox.jsx';
import { demoLine, followLine, resultLine, say } from '../lib/speech.js';
import { demoCompletionStatus, isCurrentRecognitionResponse, isRecognitionError, isRecognizedTarget, newRecognitionRequestId, recognitionTransportFailure } from '../lib/recognition.js';

export const LETTERS = KEYS; // 각도표 글자 그대로: 자음 14, 모음 17, 숫자 1~10 (인식 모델과 같은 범위)

const STEPS = [['demo', '시범 보기'], ['follow', '따라 하기'], ['result', '결과']];

export default function Learn() {
  const { settings, log, demo, recognize, praise, addLog } = useSystem();
  const [target, setTarget] = useState(null);
  const [phase, setPhase] = useState('pick'); // pick → demo → follow → result
  const [attempt, setAttempt] = useState(1);
  const [hand, setHand] = useState(null);
  const [result, setResult] = useState(null);
  const requestId = useRef(null);
  const demoRequestId = useRef(null);
  const [streak, setStreak] = useState(0);
  const cam = useCamera();
  const learned = new Set(log.filter((r) => r.kind === '학습' && r.ok).map((r) => r.text));
  const speak = (text) => settings.voice && say(text);

  function beginDemo(j) {
    setTarget(j); setResult(null); setPhase('demo');
    demoRequestId.current = newRecognitionRequestId();
    const h = demo(j, { requestId: demoRequestId.current });
    setHand(h);
    speak(demoLine(j, h));
  }
  function pick(j) {
    if (phase === 'demo' || phase === 'follow') return;
    setAttempt(1); beginDemo(j);
  }
  function follow() { setPhase('follow'); setResult(null); cam.start(); requestId.current = recognize(target); speak(followLine()); }
  function retry() {
    if (result?.errorStage === 'demo') { beginDemo(target); return; }
    if (!result?.error) setAttempt((a) => a + 1);
    follow();
  }

  useBusEvent((m) => {
    const failure = recognitionTransportFailure(phase, m, demoRequestId.current, requestId.current);
    if (failure) {
      requestId.current = demoRequestId.current = null;
      setResult({ ok: false, error: true, ...failure });
      setPhase('result');
      return;
    }
    if (m.type === 'done' && phase === 'demo') {
      const status = demoCompletionStatus(m, demoRequestId.current);
      if (status === 'unsupported') {
        setResult({ ok: false, error: true, errorStage: 'demo', note: '시범 서버와 화면의 버전이 맞지 않습니다.' });
        setPhase('result');
        return;
      }
      if (status === 'current') follow();
    }
    if (m.type === 'recog' && phase === 'follow') {
      if (typeof m.requestId !== 'string') {
        requestId.current = null;
        setResult({ ok: false, error: true, note: '인식 서버와 화면의 버전이 맞지 않습니다.' }); setPhase('result');
        speak('인식 서버와 화면을 함께 업데이트해 주세요.');
        return;
      }
      if (!isCurrentRecognitionResponse(m, requestId.current)) return;
      requestId.current = null;
      if (isRecognitionError(m)) {
        setResult({ ...m, ok: false, error: true }); setPhase('result');
        speak('인식에 문제가 생겼어요. 카메라를 확인하고 다시 시도해 주세요.');
        return;
      }
      const ok = isRecognizedTarget(m, target);
      setResult({ ...m, ok }); setPhase('result');
      setStreak((s) => (ok ? s + 1 : 0));
      addLog({ kind: '학습', text: target, ms: m.ms, ok, attempt, prob: m.prob });
      speak(resultLine(ok, target, m.jamo, m.note));
      if (ok && hand) praise(hand); // 정답이면 칭찬 동작
      if (!ok) demo(target); // 오답이면 정답 동작을 다시 보여 준다
    }
  });

  const stepIdx = STEPS.findIndex(([k]) => k === phase);

  return (
    <>
      <PageHead title="학습" sub="AI Hand의 시범을 보고 카메라 앞에서 같은 손 모양을 만들어 보세요." />
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <Card className="lg:col-span-8">
          <CardTitle icon="book-bookmark-linear" right={<span className="text-xs text-mute">점선 = 화면 그림으로 시범</span>}>배울 글자</CardTitle>
          <div className="grid grid-cols-6 sm:grid-cols-10 gap-2">
            {LETTERS.map((j) => (
              <button key={j} onClick={() => pick(j)} aria-pressed={target === j}
                className={`relative aspect-square rounded-2xl text-xl font-bold border transition
                  ${target === j ? 'bg-ink text-white border-ink' : 'bg-white/70 border-black/10 hover:border-ink'}
                  ${isScreen(settings.table, j) ? 'border-dashed' : ''}`}>
                {j}
                {learned.has(j) && <span className="absolute top-1.5 right-1.5 w-1.5 h-1.5 rounded-full bg-ok" aria-label="맞힌 적 있음" />}
              </button>
            ))}
          </div>
        </Card>

        <Card dark className="lg:col-span-4 flex flex-col items-center gap-4">
          <CardTitle icon="medal-ribbons-star-linear">학습 진행</CardTitle>
          <Ring dark value={Math.round((learned.size / LETTERS.length) * 100)} label={`${learned.size}/${LETTERS.length}글자`} />
          <div className="grid grid-cols-2 gap-3 w-full text-center">
            <div className="rounded-2xl bg-white/10 py-3"><p className="text-2xl font-bold num">{streak}</p><p className="text-xs text-white/60">연속 정답</p></div>
            <div className="rounded-2xl bg-white/10 py-3"><p className="text-2xl font-bold num">{target ? attempt : '–'}</p><p className="text-xs text-white/60">이번 글자 시도</p></div>
          </div>
        </Card>

        <ol className="lg:col-span-12 flex flex-wrap gap-2">
          {STEPS.map(([k, label], i) => (
            <li key={k} className={`px-4 py-2 rounded-full text-sm font-semibold ${i === stepIdx ? 'bg-ink text-white' : i < stepIdx ? 'glass !rounded-full' : 'bg-black/5 text-mute'}`}>{i + 1}. {label}</li>
          ))}
        </ol>

        <div className="lg:col-span-6 min-w-0">
          <CameraBox cam={cam}>
            {phase === 'follow' && <Pill tone="run" className="absolute top-3 left-3">손 모양 인식 중</Pill>}
          </CameraBox>
        </div>

        <Card className="lg:col-span-6 grid place-items-center text-center min-h-64">
          {phase === 'pick' && <p className="text-mute">왼쪽 위에서 배울 글자를 고르세요.</p>}
          {phase === 'demo' && (
            <div>
              <p className="text-8xl font-bold">{target}</p>
              <p className="text-mute mt-2">{hand ? `손 ${handNo(hand)}의 시범을 잘 보세요` : '화면 그림을 보고 손 모양을 익히세요'}</p>
            </div>
          )}
          {phase === 'follow' && (
            <div><p className="text-6xl font-bold">{target}</p><p className="mt-2">카메라 앞에서 손 모양을 만들고 잠시 멈춰 주세요</p></div>
          )}
          {phase === 'result' && result && (
            <div className="flex flex-col items-center gap-2">
              <Icon name={result.ok ? 'check-circle-bold' : 'close-circle-bold'} className={`text-6xl ${result.ok ? 'text-ok' : 'text-bad'}`} />
              <p className="text-2xl font-bold">{result.error ? '인식에 문제가 생겼어요' : result.ok ? '정답입니다' : '다시 해 볼까요'}</p>
              {result.error ? <p className="text-mute">{result.note} PC 연결과 카메라를 확인하고 다시 시도해 주세요.</p> : <>
                <p className="text-mute">정답 <b className="text-ink">{target}</b> · 인식 <b className="text-ink">{result.jamo || "못 찾음"}</b>{result.note && ` (${result.note})`}</p>
                <p className="text-sm text-mute num">{result.prob != null && `모델 점수 ${Math.round(result.prob * 100)}% · `}시도 판정 {result.ms}ms</p>
                {!result.ok && <p className="text-sm">AI Hand가 정답 동작을 다시 보여 줍니다</p>}
              </>}
              <div className="flex gap-2 mt-2">
                {!result.ok && <button onClick={retry} className="btn btn-dark"><Icon name="restart-bold" />다시 따라 하기</button>}
                <button onClick={() => { setPhase('pick'); setTarget(null); }} className="btn btn-light">다른 글자</button>
              </div>
            </div>
          )}
        </Card>
      </div>
    </>
  );
}
