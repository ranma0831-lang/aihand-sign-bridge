// 웹캠 켜고 끄기 (학습·도전 화면 공용). 화면을 떠나면 자동으로 끈다.
import { useEffect, useRef, useState } from 'react';
import { useSystem } from './store.jsx';
import { createCameraSession } from './camera.js';

const KEY = 'sb-cam';
export function useCamera() {
  const { settings, bus } = useSystem();
  const video = useRef(null);
  const session = useRef(null);
  const [devices, setDevices] = useState([]);
  const [deviceId, setDeviceId] = useState(() => { try { return localStorage.getItem(KEY) || ''; } catch { return ''; } });
  const [error, setError] = useState('');
  const [on, setOn] = useState(false);

  function getSession() {
    if (!session.current) {
      session.current = createCameraSession({
        mediaDevices: globalThis.navigator?.mediaDevices,
        onStream(stream) { if (video.current) video.current.srcObject = stream; setOn(Boolean(stream)); },
        onError: setError,
        onDevices: setDevices,
        onDevice: setDeviceId,
        onMissingSaved() { try { localStorage.removeItem(KEY); } catch { /* 무시 */ } },
      });
    }
    return session.current;
  }

  function stop() { session.current?.stop(); }
  function start(want = deviceId) {
    if (!settings.camera || bus.real) return; // 중앙 PC가 같은 카메라를 사용한다.
    setError('');
    return getSession().start(want);
  }
  function choose(id) {
    if (!settings.camera || bus.real) return;
    setDeviceId(id);
    try { localStorage.setItem(KEY, id); } catch { /* 이번 선택만 사용 */ }
    setError('');
    return getSession().choose(id);
  }

  // 설정을 끄거나 중앙 PC에 연결하면 이미 열린 카메라도 즉시 놓는다.
  useEffect(() => { if (!settings.camera || bus.real) session.current?.stop(); }, [settings.camera, bus.real]);
  useEffect(() => () => session.current?.stop(), []);
  return { video, start, stop, devices, deviceId, choose, error, on };
}
