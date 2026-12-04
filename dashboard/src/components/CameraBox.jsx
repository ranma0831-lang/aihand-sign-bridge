// 웹캠 화면 + 카메라 고르기 + 안 켜질 때 이유와 다시 시도 (학습·도전 공용)
import { useEffect, useState } from 'react';
import { useSystem } from '../lib/store.jsx';
import { Card, Icon } from './ui.jsx';

export default function CameraBox({ cam, children }) {
  const { settings, bus, conn } = useSystem();
  // 화면에 들어오면 바로 켜서 손 위치를 미리 맞출 수 있게 한다
  useEffect(() => { cam.start(); }, [settings.camera]); // eslint-disable-line react-hooks/exhaustive-deps
  // 중앙 PC 모드: 파이썬이 웹캠을 쓰고 화면(이미 거울)과 인식 상태를 보내 준다 (11/29 시연 문제 2)
  const [shot, setShot] = useState(null);
  useEffect(() => bus.real ? bus.on((m) => {
    if (m.type === 'frame') setShot({ src: `data:image/jpeg;base64,${m.jpg}`, text: m.text });
    else if (m.type === 'conn' && !m.ok) setShot(null);
  }) : undefined, [bus]);

  return (
    <Card className="!p-3 flex flex-col gap-2">
      <div className="relative aspect-video rounded-[22px] overflow-hidden bg-black/5">
        {shot ? (
          <>
            <img src={shot.src} alt="중앙 PC 웹캠 화면" className="w-full h-full object-cover" />
            {shot.text && <p className="absolute left-3 top-3 px-3 py-1 rounded-full bg-black/60 text-white text-sm font-semibold" aria-live="polite">{shot.text}</p>}
          </>
        ) : <video ref={cam.video} autoPlay playsInline muted className="w-full h-full object-cover -scale-x-100" />}
        {!cam.on && !shot && (
          <div className="absolute inset-0 grid place-items-center p-6 text-center text-sm text-mute" role="status">
            {bus.real ? (conn === 'open' ? '중앙 PC 카메라 화면을 기다리는 중… (연결 프로그램을 --window로 켰다면 PC의 카메라 창을 보세요)' : '중앙 PC에 연결되지 않았습니다. 중앙 프로그램을 실행하고 연결 상태를 확인하세요.') : !settings.camera ? '설정에서 카메라가 꺼져 있습니다' : cam.error ? (
              <div className="flex flex-col items-center gap-3">
                <Icon name="videocamera-record-linear" className="text-3xl text-bad" />
                <p className="text-ink max-w-sm">{cam.error}</p>
                <button onClick={() => cam.start()} className="btn btn-dark text-sm !py-2"><Icon name="restart-bold" />다시 시도</button>
              </div>
            ) : '카메라를 켜는 중…'}
          </div>
        )}
        {children}
      </div>
      {!bus.real && <p className="text-xs text-mute px-2">카메라는 미리보기이며, 모의 모드의 손 모양 인식 결과는 실제 인식이 아닙니다.</p>}
      {cam.devices.length > 1 && (
        <label className="flex items-center gap-2 text-sm px-2">
          <Icon name="videocamera-linear" className="text-mute" />
          <span className="text-mute shrink-0">카메라</span>
          <select value={cam.deviceId} onChange={(e) => cam.choose(e.target.value)} className="field !py-1.5 !rounded-full flex-1 min-w-0">
            {cam.devices.map((d, k) => <option key={d.deviceId} value={d.deviceId}>{d.label || `카메라 ${k + 1}`}</option>)}
          </select>
        </label>
      )}
    </Card>
  );
}
