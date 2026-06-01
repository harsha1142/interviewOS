'use strict';

const state = {
  slotId: null,
  sessionId: null,
  sessionInfo: null,
  livekitUrl: null,
  livekitToken: null,
  room: null,
  ws: null,
  checkStream: null,
  // Session elapsed timer
  elapsedInterval: null,
  elapsedSeconds: 0,
  // Per-question countdown timer
  questionInterval: null,
  questionSeconds: 300,   // 5 minutes
  // Audio capture
  audioCtx: null,
  audioProcessor: null,
};

const QUESTION_LIMIT = 300;  // 5 min in seconds
const NUDGE_AT      = 180;   // 3 min — matches backend

// ─── Screen management ────────────────────────────────────────────────────────

function show(screenId) {
  document.querySelectorAll('.screen').forEach(el => el.classList.add('hidden'));
  document.getElementById(screenId).classList.remove('hidden');
}

function showError(msg) {
  document.getElementById('error-message').textContent = msg;
  show('screen-error');
}

// ─── Boot ─────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', async () => {
  const params = new URLSearchParams(window.location.search);
  state.slotId = params.get('slot_id');

  if (!state.slotId) {
    showError('Invalid interview link. Please use the link from your invitation email.');
    return;
  }

  let res;
  try {
    res = await fetch(`/api/session/info?slot_id=${state.slotId}`);
  } catch {
    showError('Unable to reach the interview server. Please check your connection.');
    return;
  }

  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    showError(err.detail || 'This interview link is invalid or has expired.');
    return;
  }

  state.sessionInfo = await res.json();
  document.getElementById('candidate-name').textContent = state.sessionInfo.candidate_name;
  document.getElementById('job-role').textContent       = state.sessionInfo.job_role_name;

  const expiry = new Date(state.sessionInfo.expiry_time);
  document.getElementById('expiry-time').textContent = expiry.toLocaleString();

  if (Date.now() > expiry.getTime()) {
    const btn = document.getElementById('begin-btn');
    btn.disabled    = true;
    btn.textContent = 'Link Expired';
    document.getElementById('expiry-note').textContent =
      'This interview link has expired. Please contact the HR team.';
  }

  show('screen-landing');
});

// ─── Screen 1 → 2 ────────────────────────────────────────────────────────────

document.getElementById('begin-btn').addEventListener('click', () => {
  show('screen-check');
  runSystemCheck();
});

// ─── System check ─────────────────────────────────────────────────────────────

async function runSystemCheck() {
  ['check-camera', 'check-mic', 'check-internet', 'check-browser'].forEach(id =>
    setCheck(id, 'pending', 'Checking...')
  );

  const ua = navigator.userAgent;
  const browserOk = (/Chrome\//.test(ua) && !/Edg\//.test(ua)) || /Firefox\//.test(ua);
  setCheck('check-browser', browserOk ? 'pass' : 'fail',
    browserOk ? 'Compatible' : 'Use Chrome or Firefox');

  setCheck('check-internet', navigator.onLine ? 'pass' : 'fail',
    navigator.onLine ? 'Connected' : 'No connection');

  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
    state.checkStream = stream;
    document.getElementById('camera-preview').srcObject = stream;
    setCheck('check-camera', 'pass', 'Detected');
    setCheck('check-mic',    'pass', 'Detected');
  } catch (e) {
    const msg = e.name === 'NotAllowedError' ? 'Permission denied' : 'Not found';
    setCheck('check-camera', 'fail', msg);
    setCheck('check-mic',    'fail', msg);
  }

  document.getElementById('continue-btn').disabled =
    document.querySelectorAll('.check-item.fail').length > 0;
}

function setCheck(id, status, label) {
  const el = document.getElementById(id);
  el.className = 'check-item ' + status;
  el.querySelector('.check-icon').textContent   = { pending: '…', pass: '✓', fail: '✗' }[status];
  el.querySelector('.check-status').textContent = label;
}

// ─── Screen 2 → 3 ────────────────────────────────────────────────────────────

document.getElementById('continue-btn').addEventListener('click', () => {
  if (state.checkStream) {
    state.checkStream.getTracks().forEach(t => t.stop());
    state.checkStream = null;
  }
  show('screen-rules');
});

// ─── Screen 3 → Room ─────────────────────────────────────────────────────────

document.getElementById('agree-btn').addEventListener('click', async () => {
  const btn = document.getElementById('agree-btn');
  btn.disabled    = true;
  btn.textContent = 'Connecting…';

  let res;
  try {
    res = await fetch(`/api/session/join?slot_id=${state.slotId}`);
  } catch {
    showError('Failed to connect. Please refresh and try again.');
    return;
  }

  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    showError(err.detail || 'Failed to join the interview session.');
    return;
  }

  const data = await res.json();
  state.livekitUrl  = data.livekit_url;
  state.livekitToken = data.token;
  state.sessionId   = data.session_id;

  await connectToRoom();
});

// ─── LiveKit ──────────────────────────────────────────────────────────────────

async function connectToRoom() {
  const { Room, RoomEvent, Track } = LivekitClient;

  state.room = new Room({
    adaptiveStream: true,
    dynacast: true,
    videoCaptureDefaults: { resolution: { width: 1280, height: 720, frameRate: 30 } },
  });

  state.room.on(RoomEvent.Connected, () => {
    show('screen-room');
    document.getElementById('room-candidate-name').textContent = state.sessionInfo.candidate_name;
    document.getElementById('room-job-title').textContent      = state.sessionInfo.job_role_name;
    document.getElementById('ai-status').textContent = 'Alex is joining…';
    document.getElementById('submit-btn').disabled = true;
    startElapsedTimer();
    connectWebSocket();
    if (typeof initProctoring === 'function') {
      initProctoring(
        () => state.ws,
        () => document.querySelector('#local-video video')
      );
    }
  });

  state.room.on(RoomEvent.LocalTrackPublished, (publication) => {
    if (publication.track?.kind === Track.Kind.Video) {
      const el = publication.track.attach();
      Object.assign(el.style, {
        width: '100%', height: '100%', objectFit: 'cover',
        borderRadius: '8px', transform: 'scaleX(-1)',
      });
      el.setAttribute('playsinline', '');
      const c = document.getElementById('local-video');
      c.innerHTML = '';
      c.appendChild(el);
    }
    if (publication.track?.kind === Track.Kind.Audio) {
      startAudioCapture(publication.track.mediaStreamTrack);
    }
  });

  state.room.on(RoomEvent.TrackSubscribed, (track) => {
    if (track.kind === Track.Kind.Audio) {
      const el = track.attach();
      el.autoplay = true;
      document.body.appendChild(el);
    }
  });

  state.room.on(RoomEvent.Disconnected, () => {
    console.warn('LiveKit disconnected');
    stopAudioCapture();
  });

  await state.room.connect(state.livekitUrl, state.livekitToken);
  await state.room.localParticipant.setCameraEnabled(true);
  await state.room.localParticipant.setMicrophoneEnabled(true);
}

// ─── Audio capture ─────────────────────────────────────────────────────────────
// Captures raw PCM (int16, mono, 16 kHz) and streams to backend via WebSocket.
// Stopped while AI is speaking (backend drops chunks, but we also stop sending).

const TARGET_SR = 16000;

function startAudioCapture(mediaStreamTrack) {
  if (state.audioCtx) return;

  const stream = new MediaStream([mediaStreamTrack]);
  state.audioCtx = new AudioContext();
  const source = state.audioCtx.createMediaStreamSource(stream);
  state.audioProcessor = state.audioCtx.createScriptProcessor(4096, 1, 1);

  const ratio = state.audioCtx.sampleRate / TARGET_SR;

  state.audioProcessor.onaudioprocess = (e) => {
    if (state.ws?.readyState !== WebSocket.OPEN) return;

    const float32 = e.inputBuffer.getChannelData(0);
    const outLen   = Math.floor(float32.length / ratio);
    const pcm16    = new Int16Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const s = float32[Math.floor(i * ratio)];
      pcm16[i] = Math.max(-32768, Math.min(32767, s * 32768));
    }
    state.ws.send(pcm16.buffer);
  };

  source.connect(state.audioProcessor);
  state.audioProcessor.connect(state.audioCtx.destination);
}

function stopAudioCapture() {
  state.audioProcessor?.disconnect();
  state.audioProcessor = null;
  state.audioCtx?.close();
  state.audioCtx = null;
}

// ─── WebSocket ────────────────────────────────────────────────────────────────

function connectWebSocket() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  state.ws = new WebSocket(`${proto}//${location.host}/ws/${state.sessionId}`);

  state.ws.addEventListener('message', (ev) => {
    try { handleServerMessage(JSON.parse(ev.data)); }
    catch { console.error('Bad WS message:', ev.data); }
  });
  state.ws.addEventListener('error', (e) => console.error('WS error', e));
}

// ─── Message handlers ─────────────────────────────────────────────────────────

function handleServerMessage(msg) {
  switch (msg.type) {

    case 'question':
      showQuestion(msg.data);
      break;

    case 'transcript':
      showTranscript(msg.data.text);
      break;

    case 'ai_thinking':
      document.getElementById('ai-status').textContent = 'Alex is thinking…';
      document.getElementById('submit-btn').disabled = true;
      break;

    case 'question_nudge':
      showNudge(msg.data.message);
      break;

    case 'question_timeout':
      showNudge(msg.data.message, true);
      document.getElementById('submit-btn').disabled = true;
      break;

    case 'warning':
      showWarningBanner(msg.data.number, msg.data.reason);
      break;

    case 'terminate':
      endInterview('Your interview was terminated due to a policy violation.');
      break;

    case 'interview_end':
      endInterview(null);
      break;

    case 'ai_error':
      document.getElementById('ai-status').textContent = msg.data.message;
      break;

    case 'session_resume':
      document.getElementById('ai-status').textContent = 'Interview resumed';
      break;
  }
}

// ─── Question display + audio playback ────────────────────────────────────────

function showQuestion(data) {
  // Show question text
  document.getElementById('question-text').textContent = data.text;
  document.getElementById('ai-status').textContent =
    data.has_audio ? 'Alex is speaking…' : 'Alex asked:';

  clearNudge();
  resetQuestionTimer();

  if (data.audio_b64) {
    playAudio(data.audio_b64);
  } else {
    // No TTS audio — enable submit straight away
    document.getElementById('submit-btn').disabled = false;
  }
}

function playAudio(b64) {
  document.getElementById('submit-btn').disabled = true;

  const binary = atob(b64);
  const bytes  = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);

  const blob = new Blob([bytes], { type: 'audio/wav' });
  const url  = URL.createObjectURL(blob);
  const audio = new Audio(url);

  audio.addEventListener('play', () => {
    state.ws?.readyState === WebSocket.OPEN &&
      state.ws.send(JSON.stringify({ type: 'ai_speaking_start', data: {} }));
  });

  audio.addEventListener('ended', () => {
    URL.revokeObjectURL(url);
    state.ws?.readyState === WebSocket.OPEN &&
      state.ws.send(JSON.stringify({ type: 'ai_speaking_end', data: {} }));
    document.getElementById('ai-status').textContent = 'Your turn — speak your answer';
    document.getElementById('submit-btn').disabled = false;
  });

  audio.addEventListener('error', () => {
    // Playback failed — still let candidate answer
    URL.revokeObjectURL(url);
    document.getElementById('ai-status').textContent = 'Your turn — speak your answer';
    document.getElementById('submit-btn').disabled = false;
  });

  audio.play().catch(() => {
    // Autoplay blocked — show a "Tap to hear question" button
    document.getElementById('ai-status').textContent =
      'Click "Play question" to hear Alex';
    const playBtn = document.createElement('button');
    playBtn.textContent = 'Play question';
    playBtn.className = 'btn-play';
    playBtn.onclick = () => { audio.play(); playBtn.remove(); };
    document.getElementById('question-text').after(playBtn);
    document.getElementById('submit-btn').disabled = false;
  });
}

function showTranscript(text) {
  document.getElementById('question-text').innerHTML =
    `<span style="color:var(--muted);font-size:13px">You said:</span><br>${escapeHtml(text)}`;
  document.getElementById('ai-status').textContent = 'Processing your answer…';
}

// ─── Per-question countdown timer ────────────────────────────────────────────

function resetQuestionTimer() {
  clearInterval(state.questionInterval);
  state.questionSeconds = QUESTION_LIMIT;
  _renderQuestionTimer();

  state.questionInterval = setInterval(() => {
    state.questionSeconds = Math.max(0, state.questionSeconds - 1);
    _renderQuestionTimer();

    if (state.questionSeconds === NUDGE_AT) {
      showNudge('Take your time — click Submit when you\'re ready.');
    }
    if (state.questionSeconds === 0) {
      clearInterval(state.questionInterval);
    }
  }, 1000);
}

function _renderQuestionTimer() {
  const m = String(Math.floor(state.questionSeconds / 60)).padStart(2, '0');
  const s = String(state.questionSeconds % 60).padStart(2, '0');
  const el = document.getElementById('question-timer');
  if (el) {
    el.textContent = `${m}:${s}`;
    el.style.color = state.questionSeconds < 60 ? 'var(--danger)' : 'var(--muted)';
  }
}

// ─── Session elapsed timer ────────────────────────────────────────────────────

function startElapsedTimer() {
  state.elapsedSeconds = 0;
  state.elapsedInterval = setInterval(() => {
    state.elapsedSeconds++;
    const m = String(Math.floor(state.elapsedSeconds / 60)).padStart(2, '0');
    const s = String(state.elapsedSeconds % 60).padStart(2, '0');
    const el = document.getElementById('elapsed-timer');
    if (el) el.textContent = `${m}:${s}`;
  }, 1000);
}

// ─── UI helpers ───────────────────────────────────────────────────────────────

function showNudge(msg, isTimeout = false) {
  const el = document.getElementById('question-nudge');
  if (!el) return;
  el.textContent = msg;
  el.style.color = isTimeout ? 'var(--danger)' : 'var(--warn)';
  el.classList.remove('hidden');
}

function clearNudge() {
  const el = document.getElementById('question-nudge');
  if (el) el.classList.add('hidden');
}

function showWarningBanner(number, reason) {
  const banner = document.getElementById('warning-banner');
  const label  = reason === 'tab_switch' ? 'tab switching' : reason;
  banner.textContent =
    `Warning ${number}/2: flagged for ${label}. A third violation will end your interview.`;
  banner.classList.remove('hidden');
}

function endInterview(customMsg) {
  clearInterval(state.elapsedInterval);
  clearInterval(state.questionInterval);
  stopAudioCapture();
  if (typeof stopProctoring === 'function') stopProctoring();
  state.ws?.close();
  state.room?.disconnect();
  if (customMsg) {
    const el = document.getElementById('end-message');
    el.textContent  = customMsg;
    el.style.color  = '#ef4444';
  }
  show('screen-end');
}

function escapeHtml(str) {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

// ─── Submit button ────────────────────────────────────────────────────────────

document.getElementById('submit-btn').addEventListener('click', () => {
  if (state.ws?.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify({ type: 'submit', data: {} }));
    document.getElementById('ai-status').textContent = 'Transcribing your answer…';
    document.getElementById('submit-btn').disabled = true;
    clearInterval(state.questionInterval);
  }
});
