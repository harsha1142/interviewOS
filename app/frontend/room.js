'use strict';

const state = {
  slotId: null,
  sessionId: null,
  sessionInfo: null,
  livekitUrl: null,
  livekitToken: null,
  room: null,
  ws: null,
  // Session elapsed timer
  elapsedInterval: null,
  elapsedSeconds: 0,
  // Per-question countdown timer
  questionInterval: null,
  questionSeconds: 300,
  // Audio visualizer (mic only — no manual PCM capture needed with LiveKit Agent)
  audioCtx: null,
  analyser: null,
  animFrameId: null,
  audioKeepaliveInterval: null,
};

const QUESTION_LIMIT = 300;  // 5 min
const NUDGE_AT      = 180;   // 3 min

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

  // AudioContext for visualizer only — created inside user gesture
  state.audioCtx = new AudioContext();
  if (state.audioCtx.state === 'suspended') state.audioCtx.resume();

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
  state.livekitUrl   = data.livekit_url;
  state.livekitToken = data.token;
  state.sessionId    = data.session_id;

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
      // Visualizer only — LiveKit Agent handles the actual audio pipeline
      startVisualizer(publication.track.mediaStreamTrack);
    }
  });

  // Agent's TTS audio comes through as a subscribed track — autoplay it
  state.room.on(RoomEvent.TrackSubscribed, (track, publication, participant) => {
    if (track.kind === Track.Kind.Audio) {
      console.log('[LiveKit] Agent audio track subscribed from:', participant.identity);
      const el = track.attach();
      el.autoplay = true;
      document.body.appendChild(el);
      document.getElementById('ai-status').textContent = 'Alex is speaking…';
    }
  });

  // Agent sends question text + transcripts via LiveKit data messages
  state.room.on(RoomEvent.DataReceived, (data) => {
    try {
      const msg = JSON.parse(new TextDecoder().decode(data));
      console.log('[LiveKit] Data message:', msg.type);
      handleServerMessage(msg);
    } catch (e) {
      console.error('[LiveKit] Bad data message:', e);
    }
  });

  state.room.on(RoomEvent.TrackUnsubscribed, (track) => {
    if (track.kind === Track.Kind.Audio) {
      track.detach();
      showListening();
    }
  });

  state.room.on(RoomEvent.Disconnected, () => {
    console.warn('[LiveKit] Disconnected');
    stopVisualizer();
    const banner = document.getElementById('warning-banner');
    if (banner) {
      banner.textContent = 'Connection lost — please refresh the page to rejoin your interview.';
      banner.style.background = '#450a0a';
      banner.style.borderColor = '#7f1d1d';
      banner.style.color = '#fca5a5';
      banner.classList.remove('hidden');
    }
  });

  await state.room.connect(state.livekitUrl, state.livekitToken);
  await state.room.localParticipant.setCameraEnabled(true);
  await state.room.localParticipant.setMicrophoneEnabled(true);
}

// ─── Voice visualizer (mic only) ─────────────────────────────────────────────

function startVisualizer(mediaStreamTrack) {
  if (!state.audioCtx) state.audioCtx = new AudioContext();

  const stream = new MediaStream([mediaStreamTrack]);
  const source = state.audioCtx.createMediaStreamSource(stream);

  state.analyser = state.audioCtx.createAnalyser();
  state.analyser.fftSize = 256;
  source.connect(state.analyser);

  // Keep AudioContext alive
  state.audioKeepaliveInterval = setInterval(() => {
    if (state.audioCtx?.state === 'suspended') {
      state.audioCtx.resume().catch(() => {});
    }
  }, 1000);

  _drawVisualizer();
}

function stopVisualizer() {
  clearInterval(state.audioKeepaliveInterval);
  state.audioKeepaliveInterval = null;
  if (state.animFrameId) {
    cancelAnimationFrame(state.animFrameId);
    state.animFrameId = null;
  }
  state.analyser = null;
  state.audioCtx?.close();
  state.audioCtx = null;
}

function _drawVisualizer() {
  const canvas = document.getElementById('voice-canvas');
  if (!canvas || !state.analyser) return;
  canvas.width  = canvas.clientWidth  || 260;
  canvas.height = canvas.clientHeight || 48;
  const ctx    = canvas.getContext('2d');
  const bufLen = state.analyser.frequencyBinCount;
  const data   = new Uint8Array(bufLen);

  function draw() {
    state.animFrameId = requestAnimationFrame(draw);
    if (!state.analyser) return;
    state.analyser.getByteFrequencyData(data);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const barW = canvas.width / bufLen * 2.5;
    let x = 0;
    for (let i = 0; i < bufLen; i++) {
      const norm    = data[i] / 255;
      const barH    = norm * canvas.height;
      ctx.fillStyle = `rgba(79,126,247,${0.35 + norm * 0.65})`;
      ctx.fillRect(x, canvas.height - barH, barW, barH);
      x += barW + 1;
    }
  }
  draw();
}

// ─── WebSocket (proctoring + UI signals only) ─────────────────────────────────

function connectWebSocket() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const wsUrl = `${proto}//${location.host}/ws/${state.sessionId}`;
  console.log('[WS] Connecting to:', wsUrl);
  state.ws = new WebSocket(wsUrl);

  state.ws.addEventListener('open', () => console.log('[WS] Connected'));

  state.ws.addEventListener('message', (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === 'question') {
        console.log('[WS] Question:', msg.data.text.substring(0, 80));
      } else {
        console.log('[WS] Message:', msg.type);
      }
      handleServerMessage(msg);
    } catch (e) {
      console.error('[WS] Bad message:', ev.data, e);
    }
  });

  state.ws.addEventListener('close', (e) => console.log('[WS] Closed', e.code));
  state.ws.addEventListener('error', (e) => console.error('[WS] Error:', e));
}

function _sendWs(type, data = {}) {
  if (state.ws?.readyState === WebSocket.OPEN)
    state.ws.send(JSON.stringify({ type, data }));
}

// ─── Message handlers ─────────────────────────────────────────────────────────

function handleServerMessage(msg) {
  switch (msg.type) {

    case 'question':
      // Agent sent us the question text for display
      showQuestion(msg.data);
      break;

    case 'transcript':
      showTranscript(msg.data.text);
      break;

    case 'ai_thinking':
      document.getElementById('ai-status').textContent = 'Alex is thinking…';
      break;

    case 'question_nudge':
      showNudge(msg.data.message);
      break;

    case 'question_timeout':
      showNudge(msg.data.message, true);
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
  }
}

// ─── Question display ─────────────────────────────────────────────────────────

function showQuestion(data) {
  document.getElementById('question-text').textContent = data.text;
  document.getElementById('ai-status').textContent = 'Alex is speaking…';
  const indicator = document.getElementById('listening-indicator');
  if (indicator) indicator.classList.add('hidden');
  clearNudge();
  resetQuestionTimer();
}

function showListening() {
  document.getElementById('ai-status').textContent = 'Your turn — speak your answer';
  const indicator = document.getElementById('listening-indicator');
  if (indicator) indicator.classList.remove('hidden');
}

function showTranscript(text) {
  document.getElementById('question-text').innerHTML =
    `<span style="color:var(--muted);font-size:13px">You said:</span><br>${escapeHtml(text)}`;
  document.getElementById('ai-status').textContent = 'Processing your answer…';
}

// ─── Timers ───────────────────────────────────────────────────────────────────

function resetQuestionTimer() {
  clearInterval(state.questionInterval);
  state.questionSeconds = QUESTION_LIMIT;
  _renderQuestionTimer();
  state.questionInterval = setInterval(() => {
    state.questionSeconds = Math.max(0, state.questionSeconds - 1);
    _renderQuestionTimer();
    if (state.questionSeconds === NUDGE_AT) {
      showNudge('Take your time — Alex is listening.');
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
  stopVisualizer();
  if (typeof stopProctoring === 'function') stopProctoring();
  state.ws?.close();
  state.room?.disconnect();
  if (customMsg) {
    const el = document.getElementById('end-message');
    el.textContent = customMsg;
    el.style.color = '#ef4444';
  }
  show('screen-end');
}

function escapeHtml(str) {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}
