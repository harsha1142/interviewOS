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
  // Audio capture + visualizer
  audioCtx: null,
  audioProcessor: null,
  analyser: null,
  animFrameId: null,
  audioKeepaliveInterval: null,
  // Dedicated TTS player — separate from mic AudioContext
  ttsPlayer: null,
  ttsObjectUrl: null,
};

const QUESTION_LIMIT = 300;  // 5 min in seconds
const NUDGE_AT      = 180;   // 3 min — matches backend

// Returns a data URL for a minimal valid 1-sample silent WAV (46 bytes).
// Used to pre-unlock the <audio> TTS player inside a user gesture.
function _silentWavDataUrl() {
  const buf = new ArrayBuffer(46);
  const v   = new DataView(buf);
  const u   = new Uint8Array(buf);
  u.set([82,73,70,70], 0);  v.setUint32(4, 38, true);      // RIFF
  u.set([87,65,86,69], 8);                                   // WAVE
  u.set([102,109,116,32], 12); v.setUint32(16, 16, true);   // fmt
  v.setUint16(20, 1, true);    v.setUint16(22, 1, true);    // PCM, mono
  v.setUint32(24, 8000, true); v.setUint32(28, 16000, true);// 8 kHz, byte rate
  v.setUint16(32, 2, true);    v.setUint16(34, 16, true);   // block align, 16-bit
  u.set([100,97,116,97], 36);  v.setUint32(40, 2, true);    // data, 2 bytes
  // 2 bytes of silence remain zero
  const blob = new Blob([buf], { type: 'audio/wav' });
  return URL.createObjectURL(blob);
}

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

  // AudioContext for mic capture + visualizer — created inside user gesture.
  state.audioCtx = new AudioContext();
  if (state.audioCtx.state === 'suspended') state.audioCtx.resume();

  // Dedicated <audio> element for TTS playback — completely separate from the
  // mic AudioContext so echo cancellation works correctly.
  // We must call .play() with a real audio source *inside* this gesture handler
  // or Chrome will block all future .play() calls on this element.
  // Play a real silent WAV (1 sample, inaudible) inside this gesture handler.
  // This registers the element with Chrome's autoplay policy so all future
  // .play() calls succeed without needing another user gesture.
  state.ttsPlayer = new Audio();
  state.ttsPlayer.src = _silentWavDataUrl();
  state.ttsPlayer.play().catch(() => {});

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
    // Show a non-dismissible banner so the candidate knows to refresh.
    // The session stays in IN_PROGRESS on the backend so they can rejoin.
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

// ─── Audio capture ─────────────────────────────────────────────────────────────
// Captures raw PCM (int16, mono, 16 kHz) and streams to backend via WebSocket.
// Stopped while AI is speaking (backend drops chunks, but we also stop sending).

const TARGET_SR = 16000;

function startAudioCapture(mediaStreamTrack) {
  if (state.audioProcessor) return;
  if (!state.audioCtx) state.audioCtx = new AudioContext();

  const stream = new MediaStream([mediaStreamTrack]);
  const source = state.audioCtx.createMediaStreamSource(stream);

  // Analyser for the voice visualizer
  state.analyser = state.audioCtx.createAnalyser();
  state.analyser.fftSize = 256;
  source.connect(state.analyser);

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

  // Muted gain node keeps ScriptProcessor firing without echoing mic to speakers
  const mute = state.audioCtx.createGain();
  mute.gain.value = 0;
  source.connect(state.audioProcessor);
  state.audioProcessor.connect(mute);
  mute.connect(state.audioCtx.destination);

  // Chrome can silently suspend an AudioContext after a period of inactivity.
  // If that happens the ScriptProcessor stops firing and no PCM is sent.
  // This interval detects and recovers from suspension every second.
  state.audioKeepaliveInterval = setInterval(() => {
    if (state.audioCtx?.state === 'suspended') {
      state.audioCtx.resume().catch(() => {});
    }
  }, 1000);

  startVisualization();
}

function stopAudioCapture() {
  clearInterval(state.audioKeepaliveInterval);
  state.audioKeepaliveInterval = null;
  if (state.animFrameId) {
    cancelAnimationFrame(state.animFrameId);
    state.animFrameId = null;
  }
  state.analyser = null;
  state.audioProcessor?.disconnect();
  state.audioProcessor = null;
  state.audioCtx?.close();
  state.audioCtx = null;
}

function startVisualization() {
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
      const norm      = data[i] / 255;
      const barH      = norm * canvas.height;
      ctx.fillStyle   = `rgba(79,126,247,${0.35 + norm * 0.65})`;
      ctx.fillRect(x, canvas.height - barH, barW, barH);
      x += barW + 1;
    }
  }
  draw();
}

// ─── WebSocket ────────────────────────────────────────────────────────────────

function connectWebSocket() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const wsUrl = `${proto}//${location.host}/ws/${state.sessionId}`;
  console.log('[WS] Connecting to:', wsUrl);
  state.ws = new WebSocket(wsUrl);

  state.ws.addEventListener('open', () => {
    console.log('[WS] Connected');
  });

  state.ws.addEventListener('message', (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      // Log with actual data for debugging
      if (msg.type === 'question') {
        console.log('[WS] Question Q' + msg.data.question_number + ':', msg.data.text.substring(0, 100));
      } else if (msg.type === 'transcript') {
        console.log('[WS] Transcript received:', JSON.stringify(msg.data));
      } else {
        console.log('[WS] Message received:', msg.type, msg);
      }
      handleServerMessage(msg);
    }
    catch (e) {
      console.error('[WS] Bad WS message:', ev.data, e);
    }
  });

  state.ws.addEventListener('close', (e) => {
    console.log('[WS] Closed', e.code, e.reason);
  });

  state.ws.addEventListener('error', (e) => {
    console.error('[WS] Error:', e);
  });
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
  document.getElementById('question-text').textContent = data.text;

  if (data.audio_b64) {
    document.getElementById('ai-status').textContent = 'Alex is speaking…';
  } else {
    // Backend tried TTS but it failed, or TTS was skipped — make it obvious
    document.getElementById('ai-status').textContent =
      'Alex asked: (audio unavailable — please read above)';
  }

  clearNudge();
  resetQuestionTimer();

  if (data.audio_b64) {
    playAudio(data.audio_b64);
  } else {
    document.getElementById('submit-btn').disabled = false;
  }
}

function _sendWs(type) {
  if (state.ws?.readyState === WebSocket.OPEN)
    state.ws.send(JSON.stringify({ type, data: {} }));
}

function playAudio(b64) {
  console.log('[TTS] playAudio called, b64 length:', b64.length);
  document.getElementById('submit-btn').disabled = true;

  // Revoke any previous object URL to avoid memory leaks
  if (state.ttsObjectUrl) {
    URL.revokeObjectURL(state.ttsObjectUrl);
    state.ttsObjectUrl = null;
  }

  const player = state.ttsPlayer;
  if (!player) {
    console.error('[TTS] ERROR: ttsPlayer not initialized');
    _readyForAnswer();
    return;
  }

  try {
    const binary = atob(b64);
    const bytes  = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);

    const blob = new Blob([bytes], { type: 'audio/wav' });
    state.ttsObjectUrl = URL.createObjectURL(blob);
    console.log('[TTS] Blob created:', blob.size, 'bytes, URL:', state.ttsObjectUrl);

    // Stop any currently playing TTS before starting a new one
    player.pause();
    player.currentTime = 0;

    function onDone() {
      console.log('[TTS] onDone called');
      // 300 ms buffer so any room echo fully clears before mic recording resumes
      setTimeout(() => {
        _sendWs('ai_speaking_end');
        _readyForAnswer();
      }, 300);
    }

    player.onended = onDone;
    player.onerror = (e) => {
      console.error('[TTS] Player error:', e);
      onDone();
    };
    player.src = state.ttsObjectUrl;
    console.log('[TTS] Set player src, about to call play()');

    _sendWs('ai_speaking_start');
    player.play()
      .then(() => console.log('[TTS] play() succeeded'))
      .catch((e) => {
        console.error('[TTS] play() failed:', e);
        onDone();
      });
  } catch (e) {
    console.error('[TTS] Exception in playAudio:', e);
    _readyForAnswer();
  }
}

function _readyForAnswer() {
  document.getElementById('ai-status').textContent = 'Your turn — speak your answer';
  document.getElementById('submit-btn').disabled = false;
}

function showTranscript(text) {
  const isNoSpeech = text === '[no speech detected]';

  if (isNoSpeech) {
    document.getElementById('question-text').innerHTML =
      `<span style="color:var(--danger);font-size:14px">⚠ No audio detected.</span>` +
      `<br><span style="color:var(--muted);font-size:13px">` +
      `Check that your microphone is not muted, then speak your answer and click Submit again.` +
      `</span>`;
    document.getElementById('ai-status').textContent = 'Mic issue — please retry';
    // Re-enable submit so the candidate can try again
    document.getElementById('submit-btn').disabled = false;
  } else {
    document.getElementById('question-text').innerHTML =
      `<span style="color:var(--muted);font-size:13px">You said:</span><br>${escapeHtml(text)}`;
    document.getElementById('ai-status').textContent = 'Processing your answer…';
  }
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
  if (state.ttsPlayer) { state.ttsPlayer.pause(); state.ttsPlayer = null; }
  if (state.ttsObjectUrl) { URL.revokeObjectURL(state.ttsObjectUrl); state.ttsObjectUrl = null; }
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
    console.log('[SUBMIT] User clicked Submit button');
    // Safety net: ensure backend exits ai_speaking mode before processing the answer
    _sendWs('ai_speaking_end');
    state.ws.send(JSON.stringify({ type: 'submit', data: {} }));
    document.getElementById('ai-status').textContent = 'Transcribing your answer…';
    document.getElementById('submit-btn').disabled = true;
    clearInterval(state.questionInterval);
  }
});
