'use strict';

// Phase 3.5 — tab switch + face detection
// Phase 5    — frame capture (periodic + on violation)

const MODEL_URL        = '/static/models';
const FACE_CHECK_MS    = 4000;    // face detection every 4 s
const FRAME_PERIOD_MS  = 60000;   // identity frame every 60 s
const NO_FACE_GRACE    = 5;       // consecutive misses before flagging
const SCORE_THRESHOLD  = 0.3;
const STARTUP_GRACE_MS = 20000;   // wait 20s before any violations can fire
const JPEG_QUALITY     = 0.8;     // 80% — matches plan spec

let _getWs       = null;
let _getVideoEl  = null;
let _modelReady  = false;
let _noFaceCount = 0;
let _faceInterval  = null;
let _frameInterval = null;
let _startupGrace  = true;   // violations suppressed during startup


// ─── Public API ───────────────────────────────────────────────────────────────

function initProctoring(getWs, getVideoEl) {
  _getWs     = getWs;
  _getVideoEl = getVideoEl;

  // Suppress all violations for the first 20s while camera warms up
  _startupGrace = true;
  setTimeout(() => { _startupGrace = false; }, STARTUP_GRACE_MS);

  _initTabSwitch();
  _initFaceDetection();
  _startPeriodicFrames();
}

function stopProctoring() {
  clearInterval(_faceInterval);
  clearInterval(_frameInterval);
  _faceInterval  = null;
  _frameInterval = null;
  _modelReady    = false;
}


// ─── Tab switch ───────────────────────────────────────────────────────────────

function _initTabSwitch() {
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && !_startupGrace)
      _send('tab_switch', { timestamp: new Date().toISOString() });
  });
}


// ─── Face detection ───────────────────────────────────────────────────────────

async function _initFaceDetection() {
  if (typeof faceapi === 'undefined') {
    console.warn('[Proctoring] face-api.js not loaded — face detection disabled');
    return;
  }

  try {
    await faceapi.nets.tinyFaceDetector.loadFromUri(MODEL_URL);
    _modelReady   = true;
    _faceInterval = setInterval(_checkFace, FACE_CHECK_MS);
    _setFaceStatus('detected');
    console.log('[Proctoring] face detection ready');
  } catch (err) {
    console.error('[Proctoring] model load failed:', err);
  }
}

async function _checkFace() {
  if (!_modelReady) return;

  const video = _getVideoEl?.();
  if (!video || video.readyState < 2 || video.videoWidth === 0) return;

  let detections;
  try {
    detections = await faceapi.detectAllFaces(
      video,
      new faceapi.TinyFaceDetectorOptions({ scoreThreshold: SCORE_THRESHOLD })
    );
  } catch {
    return;
  }

  const count = detections.length;

  if (count === 0) {
    _noFaceCount++;
    _setFaceStatus('no_face');
    if (_noFaceCount >= NO_FACE_GRACE && !_startupGrace) {
      _noFaceCount = 0;
      _captureFrame('violation');
      _send('face_violation', { violation: 'no_face', timestamp: new Date().toISOString() });
    }
  } else if (count > 1) {
    _noFaceCount = 0;
    _setFaceStatus('multiple_faces');
    if (!_startupGrace) {
      _captureFrame('violation');
      _send('face_violation', { violation: 'multiple_faces', timestamp: new Date().toISOString() });
    }
  } else {
    _noFaceCount = 0;
    _setFaceStatus('detected');
  }
}


// ─── Frame capture ────────────────────────────────────────────────────────────

function _startPeriodicFrames() {
  // First frame after a short delay (give LiveKit time to start rendering)
  setTimeout(() => _captureFrame('periodic'), 5000);
  _frameInterval = setInterval(() => _captureFrame('periodic'), FRAME_PERIOD_MS);
}

function _captureFrame(reason) {
  const video = _getVideoEl?.();
  if (!video || video.readyState < 2 || video.videoWidth === 0) return;

  const canvas = document.createElement('canvas');
  // Cap at 1280×720 — sufficient for identity verification
  canvas.width  = Math.min(video.videoWidth,  1280);
  canvas.height = Math.min(video.videoHeight, 720);

  // drawImage reads raw pixel data — CSS transform: scaleX(-1) does NOT affect it.
  // We capture the real (unmirrored) camera feed, which is correct for proctoring.
  canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);

  canvas.toBlob((blob) => {
    if (!blob) return;
    const reader = new FileReader();
    reader.onloadend = () => {
      const b64 = reader.result.split(',')[1];
      _send('frame', {
        image_b64: b64,
        timestamp: new Date().toISOString(),
        reason,
      });
    };
    reader.readAsDataURL(blob);
  }, 'image/jpeg', JPEG_QUALITY);
}


// ─── Helpers ──────────────────────────────────────────────────────────────────

function _send(type, data) {
  const ws = _getWs?.();
  if (ws?.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type, data }));
  }
}

function _setFaceStatus(status) {
  const el = document.getElementById('face-status');
  if (!el) return;

  const states = {
    detected:       { text: 'Face detected',     color: '#22c55e', bg: '#0f2a1a' },
    no_face:        { text: 'No face detected',  color: '#f59e0b', bg: '#2a1f0a' },
    multiple_faces: { text: 'Multiple faces',    color: '#ef4444', bg: '#2a0a0a' },
  };

  const s = states[status] || states.detected;
  el.textContent      = s.text;
  el.style.color      = s.color;
  el.style.background = s.bg;
}
