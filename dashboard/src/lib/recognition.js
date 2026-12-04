// Last seen label alone is insufficient: a timeout may end on the target.
export function isRecognizedTarget(message, target) {
  return message?.status !== 'error' && message?.ok === true && typeof target === 'string' && target.length > 0 && message.jamo === target;
}

// 인식기 오류는 사용자 오답으로 기록하지 않는다.
export const isRecognitionError = (message) => message?.status === 'error';

let nextId = 0;
// 이 값은 보안 토큰이 아닌 UI 요청 상관관계 식별자다.
export function newRecognitionRequestId() {
  nextId += 1;
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${nextId}`;
}

export function isCurrentRecognitionResponse(message, requestId) {
  return typeof requestId === 'string' && requestId.length > 0 && message?.requestId === requestId;
}

// A completion from an earlier demo must not start a new recognition trial.
export function demoCompletionStatus(message, requestId) {
  if (typeof message?.requestId !== 'string') return 'unsupported';
  return isCurrentRecognitionResponse(message, requestId) ? 'current' : 'stale';
}

export function isCurrentJobCompletion(job, message) {
  // Ignore a previous demo's completion globally as well as in each page;
  // otherwise it could reset hand state or trigger mock Bluetooth rest poses.
  if (job?.kind === 'demo' && typeof job.requestId === 'string')
    return isCurrentRecognitionResponse(message, job.requestId);
  return true; // Existing expression messages may not include an ID.
}

// Never allow an old send failure to terminate a newer demo or recognition.
export function isCurrentSendError(message, command, requestId) {
  return message?.type === 'send_error' && message.command === command && isCurrentRecognitionResponse(message, requestId);
}

export function recognitionTransportFailure(phase, message, demoRequestId, requestId) {
  if (!['demo', 'follow'].includes(phase)) return null;
  const disconnected = message?.type === 'conn' && message.ok === false;
  const sendFailed = phase === 'demo'
    ? isCurrentSendError(message, 'demo', demoRequestId)
    : isCurrentSendError(message, 'recognize', requestId);
  if (!disconnected && !sendFailed) return null;
  return { errorStage: phase === 'demo' ? 'demo' : 'recognize', note: message.msg || '중앙 PC 연결이 끊겼습니다.' };
}

// 이전 도전의 결과 표시 타이머가 새 도전을 진행시키지 않도록 한다.
export function advanceCurrentChallenge(runRef, requestId, advance) {
  const run = runRef.current;
  if (run?.phase !== 'result' || !isCurrentRecognitionResponse(run, requestId)) return false;
  advance();
  return true;
}
