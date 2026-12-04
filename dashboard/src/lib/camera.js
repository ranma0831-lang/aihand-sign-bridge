// 카메라 고르기·오류 문구 (React 없는 순수 함수라 테스트 가능)
export const isVirtual = (d) => /virtual|obs|snap|mirametrix/i.test(d.label);

// 저장해 둔 카메라 → 가상 아닌 첫 카메라 → 아무거나
export function pickCamera(devices, saved) {
  return devices.find((d) => d.deviceId === saved) || devices.find((d) => !isVirtual(d)) || devices[0];
}

export function cameraError(e) {
  switch (e?.name) {
    case 'NotAllowedError': return '카메라 권한이 막혀 있어요. 주소창 왼쪽 아이콘에서 카메라를 "허용"으로 바꿔 주세요.';
    case 'NotReadableError': return '다른 프로그램(Zoom, 영상 촬영 프로그램 등)이 카메라를 쓰고 있어요. 그 프로그램의 비디오를 끄고 다시 시도하세요.';
    case 'NotFoundError': case 'OverconstrainedError': return '카메라를 찾지 못했어요. 카메라가 연결되어 있는지 확인하세요.';
    default: return `카메라를 켤 수 없어요 (${e?.message || e}).`;
  }
}

// getUserMedia can resolve after a screen closes or after another camera is
// chosen. Keep only the most recent request, and stop every stale stream.
export function createCameraSession({ mediaDevices, onStream, onError, onDevices, onDevice, onMissingSaved }) {
  let generation = 0;
  let current = null;
  let pending = null;

  function release(stream) {
    stream?.getTracks().forEach((track) => track.stop());
  }

  function clearCurrent() {
    const old = current;
    current = null;
    release(old);
    onStream(null);
  }

  function stop() {
    generation += 1;
    pending = null;
    clearCurrent();
  }

  async function acquire(id, ticket) {
    if (!mediaDevices?.getUserMedia) throw new Error('이 브라우저에서 카메라를 사용할 수 없습니다.');
    const opened = await mediaDevices.getUserMedia({ video: id ? { deviceId: { exact: id } } : true });
    if (generation !== ticket) { release(opened); return false; }
    clearCurrent();
    current = opened;
    onStream(opened);
    opened.getVideoTracks()[0]?.addEventListener?.('ended', () => {
      if (generation !== ticket || current !== opened) return;
      clearCurrent();
      onError('카메라 연결이 끊겼습니다. 연결을 확인한 뒤 다시 시도해 주세요.');
    });
    return true;
  }

  function request(id, selectAutomatically) {
    const ticket = ++generation;
    clearCurrent();
    const work = (async () => {
      try {
        try {
          if (!await acquire(id, ticket)) return;
        } catch (error) {
          if (generation !== ticket) return;
          if (!selectAutomatically || !id || !['NotFoundError', 'OverconstrainedError'].includes(error?.name)) throw error;
          onMissingSaved();
          if (!await acquire('', ticket)) return;
          id = '';
        }
        if (!selectAutomatically || !mediaDevices.enumerateDevices) return;
        const devices = (await mediaDevices.enumerateDevices()).filter((device) => device.kind === 'videoinput');
        if (generation !== ticket) return;
        onDevices(devices);
        const best = pickCamera(devices, id);
        const currentId = current?.getVideoTracks()[0]?.getSettings().deviceId;
        if (best && best.deviceId !== currentId) {
          // Release the first device before opening another; some Windows
          // cameras cannot be opened twice by the same browser.
          clearCurrent();
          if (!await acquire(best.deviceId, ticket)) return;
        }
        if (generation === ticket && best) onDevice(best.deviceId);
      } catch (error) {
        if (generation !== ticket) return;
        clearCurrent();
        onError(cameraError(error));
      }
    })();
    pending = { ticket, work };
    work.finally(() => { if (pending?.ticket === ticket) pending = null; });
    return work;
  }

  return {
    stop,
    start(id = '') {
      if (current) return Promise.resolve();
      if (pending?.ticket === generation) return pending.work;
      return request(id, true);
    },
    choose(id) { return request(id, false); },
  };
}

