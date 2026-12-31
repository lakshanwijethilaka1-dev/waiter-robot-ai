/**
 * 100% Automatic Hands-Free Continuous Voice Control + Pure Studio Human Male Voice Player
 * Key Android Hardware Fixes:
 *   1. NEVER runs webkitSpeechRecognition simultaneously with getUserMedia! (Running both at once on
 *      Android causes SpeechRecognizer to steal the mic hardware & chop speaker audio every 260ms.)
 *   2. echoCancellation:false & noiseSuppression:false prevents Android's 30cm VoIP near-talk mute gate.
 *   3. Plays synthesized human voice through clean native HTML5 Blob <audio> first (zero artificial EQ
 *      phase distortion, zero clipping, zero double-playback echo!).
 */
window.WaiterVoiceController = (function () {
  let audioCtx = null;
  let analyser = null;
  let preAmpNode = null;
  let rawMicStream = null;
  let boostedStream = null;
  let recorder = null;
  let chunks = [];
  let handsFree = true;
  let recording = false;
  let manualTapActive = false;
  let busy = false;
  let postSpeakMuteUntil = 0;
  let ambientNoiseFloor = 0.007;
  let lastLoudTs = 0;
  let recStartTs = 0;
  let lastTurnSentTs = 0;
  let vadTimer = null;
  let watchdogTimer = null;
  let currentBufSource = null;
  let currentAudioEl = null;
  let autoUnlockBound = false;
  let speakerVolume = 1.0;

  // Fallback WebSpeech ONLY used if getUserMedia mic stream is completely unavailable
  let fallbackSpeechRec = null;

  const GAIN_PRESETS = [
    { gain: 3.6, label: '3.6× (දුර සවන්දීම)' },
    { gain: 5.0, label: '5.0× (උපරිම මයික් බලය)' },
    { gain: 2.0, label: '2.0× (සාමාන්‍ය)' },
  ];
  let gainIdx = 0;

  let cfg = {
    autoStart: true,
    buttonId: 'voiceToggleBtn',
    talkNowButtonId: '',
    gainButtonId: '',
    meterBarId: '',
    statusId: 'voiceStatusText',
    surface: 'robot_head',
    getTableId: () => 1,
    getCart: () => [],
    onResponse: () => {},
    onMicLevel: () => {},
    onStateChange: () => {},
    onFirstUnlock: null,
  };

  function adjustVolume(delta) {
    speakerVolume = Math.max(0.25, Math.min(1.0, speakerVolume + delta));
    if (currentAudioEl) currentAudioEl.volume = speakerVolume;
    return Math.round(speakerVolume * 100);
  }

  function getSupportedAudioMime() {
    if (!window.MediaRecorder) return '';
    const types = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg'];
    for (const t of types) {
      try {
        if (MediaRecorder.isTypeSupported(t)) return t;
      } catch (_) {}
    }
    return '';
  }

  function setStatus(label, stateName) {
    const btn = document.getElementById(cfg.buttonId);
    if (btn) {
      btn.textContent = handsFree ? '🟢 ස්වයංක්‍රීය හඬ: සක්‍රීයයි (AUTO)' : '🎤 ස්වයංක්‍රීය හඬ ON කරන්න';
      btn.dataset.vstate = handsFree ? (stateName || 'listening') : '';
    }
    const talkBtn = cfg.talkNowButtonId ? document.getElementById(cfg.talkNowButtonId) : null;
    if (talkBtn) {
      talkBtn.textContent = recording ? '🔴 අසමින් සිටී (යැවීමට ඔබන්න)' : '🎙️ කෙලින්ම කතා කරන්න';
      talkBtn.dataset.vstate = recording ? 'recording' : (handsFree ? 'listening' : '');
    }
    const st = document.getElementById(cfg.statusId);
    if (st) st.textContent = label;
    cfg.onStateChange(stateName || '', label);
  }

  function stopPlayback() {
    if (currentBufSource) {
      try { currentBufSource.stop(); } catch (_) {}
      currentBufSource = null;
    }
    if (currentAudioEl) {
      try {
        currentAudioEl.pause();
        currentAudioEl.src = '';
      } catch (_) {}
      currentAudioEl = null;
    }
  }

  function stopFallbackWebSpeech() {
    if (fallbackSpeechRec) {
      try {
        fallbackSpeechRec.onend = null;
        fallbackSpeechRec.stop();
      } catch (_) {}
      fallbackSpeechRec = null;
    }
  }

  function startFallbackWebSpeechOnly() {
    // ONLY run when getUserMedia is NOT holding the microphone!
    if (rawMicStream && rawMicStream.getAudioTracks().some((t) => t.readyState === 'live')) {
      stopFallbackWebSpeech();
      return;
    }
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR || fallbackSpeechRec || !handsFree) return;
    try {
      fallbackSpeechRec = new SR();
      fallbackSpeechRec.continuous = true;
      fallbackSpeechRec.interimResults = false;
      fallbackSpeechRec.lang = 'si-LK';
      fallbackSpeechRec.onresult = (ev) => {
        const last = ev.results[ev.results.length - 1];
        if (last && last.isFinal) {
          const t = (last[0].transcript || '').trim();
          if (t && handsFree && !busy && Date.now() >= postSpeakMuteUntil) {
            sendTextTurn(t);
          }
        }
      };
      fallbackSpeechRec.onend = () => {
        fallbackSpeechRec = null;
        const hasLiveMic = rawMicStream && rawMicStream.getAudioTracks().some((t) => t.readyState === 'live');
        if (handsFree && !hasLiveMic) {
          setTimeout(() => startFallbackWebSpeechOnly(), 800);
        }
      };
      fallbackSpeechRec.onerror = () => {};
      fallbackSpeechRec.start();
    } catch (_) {
      fallbackSpeechRec = null;
    }
  }

  function buildBoostedMicGraph(rawStream) {
    stopFallbackWebSpeech();
    rawMicStream = rawStream;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!audioCtx && AC) audioCtx = new AC();
    try {
      const src = audioCtx.createMediaStreamSource(rawStream);
      const hp = audioCtx.createBiquadFilter();
      hp.type = 'highpass';
      hp.frequency.value = 85;

      preAmpNode = audioCtx.createGain();
      preAmpNode.gain.value = GAIN_PRESETS[gainIdx].gain;

      const comp = audioCtx.createDynamicsCompressor();
      comp.threshold.value = -12;
      comp.knee.value = 10;
      comp.ratio.value = 3.5;
      comp.attack.value = 0.003;
      comp.release.value = 0.15;

      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;

      const dest = audioCtx.createMediaStreamDestination();
      src.connect(hp);
      hp.connect(preAmpNode);
      preAmpNode.connect(comp);
      comp.connect(analyser);
      comp.connect(dest);

      boostedStream = dest.stream && dest.stream.getAudioTracks().length ? dest.stream : rawStream;
    } catch (_) {
      boostedStream = rawStream;
    }
    startVadLoop();
  }

  async function attachExistingAudioStream(rawStream) {
    if (!rawStream || !rawStream.getAudioTracks().length) return false;
    stopFallbackWebSpeech();
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!audioCtx && AC) audioCtx = new AC();
    if (audioCtx && audioCtx.state === 'suspended') {
      try { await audioCtx.resume(); } catch (_) {}
    }
    buildBoostedMicGraph(rawStream);
    handsFree = true;
    postSpeakMuteUntil = Date.now() + 600;
    setStatus('🎙️ ස්වයංක්‍රීය හඬ සක්‍රීයයි — "මෙනු එක", "චිකන් කොත්තු 2ක්", "ෆ්‍රී මේස" කෙලින්ම කියන්න!', 'listening');
    return true;
  }

  async function ensureMic(silent = false) {
    if (rawMicStream && rawMicStream.getAudioTracks().some((t) => t.readyState === 'live')) {
      stopFallbackWebSpeech();
      if (audioCtx && audioCtx.state === 'suspended') {
        try { await audioCtx.resume(); } catch (_) {}
      }
      if (!boostedStream) buildBoostedMicGraph(rawMicStream);
      return true;
    }
    if (location.protocol !== 'https:' && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1') {
      location.replace(`https://${location.hostname}:8443${location.pathname}${location.search}`);
      return false;
    }
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!audioCtx && AC) audioCtx = new AC();
      if (audioCtx && audioCtx.state === 'suspended') {
        try { await audioCtx.resume(); } catch (_) {}
      }

      let rawStream = null;
      try {
        rawStream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: false,
            noiseSuppression: false,
            autoGainControl: true,
            channelCount: 1,
          },
        });
      } catch (_) {
        rawStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      }
      buildBoostedMicGraph(rawStream);
      return true;
    } catch (err) {
      startFallbackWebSpeechOnly();
      setStatus('👆 පළමු වතාවට පමණක් තිරය ස්පර්ශ කර Microphone Allow දෙන්න', 'waiting_gesture');
      if (!silent) {
        alert('මයික්‍රොෆෝනයට Allow ලබා දෙන්න (Chrome Site Settings -> Microphone -> Allow).\n(' + err.message + ')');
      }
      return false;
    }
  }

  /**
   * 100% Pure Unaltered Human Voice Playback (ZERO artificial EQ phase distortion, ZERO double-echo!)
   */
  async function playMaleRobotAudio(b64, replyText, audioMime) {
    if (!b64) return;
    stopPlayback();
    postSpeakMuteUntil = Date.now() + 15000;

    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const rawBuf = bytes.buffer;
    const mime = audioMime || (b64.startsWith('UklGR') ? 'audio/wav' : 'audio/mpeg');

    // Primary Path: Pure Native HTML5 Audio Element (uses Android's native clear voice speaker path with ZERO DSP coloration!)
    let playedNative = false;
    try {
      const url = URL.createObjectURL(new Blob([rawBuf], { type: mime }));
      playedNative = await new Promise((resolve) => {
        const audio = new Audio(url);
        audio.volume = speakerVolume;
        currentAudioEl = audio;
        const cleanup = (ok) => {
          URL.revokeObjectURL(url);
          if (currentAudioEl === audio) currentAudioEl = null;
          if (ok) postSpeakMuteUntil = Date.now() + 360;
          resolve(ok);
        };
        audio.onended = () => cleanup(true);
        audio.onerror = () => cleanup(false);
        audio.play().catch(() => cleanup(false));
      });
    } catch (_) {
      playedNative = false;
    }
    if (playedNative) return;

    // Fallback Path: Clean Unity-Gain WebAudio (zero artificial filters!)
    if (audioCtx) {
      try {
        if (audioCtx.state === 'suspended') await audioCtx.resume();
        const decoded = await audioCtx.decodeAudioData(rawBuf.slice(0));
        await new Promise((resolve) => {
          const src = audioCtx.createBufferSource();
          src.buffer = decoded;
          currentBufSource = src;
          const gainNode = audioCtx.createGain();
          gainNode.gain.value = speakerVolume;
          src.connect(gainNode);
          gainNode.connect(audioCtx.destination);
          src.onended = () => {
            if (currentBufSource === src) currentBufSource = null;
            postSpeakMuteUntil = Date.now() + 360;
            resolve();
          };
          src.start(0);
        });
      } catch (_) {
        postSpeakMuteUntil = Date.now() + 300;
      }
    }
  }

  function startRecordingPhrase(isManualTap = false) {
    const activeStream = (audioCtx && audioCtx.state === 'running' && boostedStream)
      ? boostedStream
      : (rawMicStream || boostedStream);
    if (!activeStream || recording) return;
    if (isManualTap && busy) {
      stopPlayback();
      busy = false;
    }
    if (busy) return;
    if (!isManualTap && Date.now() < postSpeakMuteUntil) return;

    manualTapActive = !!isManualTap;
    chunks = [];
    const mime = getSupportedAudioMime();
    try {
      recorder = mime
        ? new MediaRecorder(activeStream, { mimeType: mime, audioBitsPerSecond: 96000 })
        : new MediaRecorder(activeStream);
    } catch (_) {
      try {
        recorder = new MediaRecorder(rawMicStream || activeStream);
      } catch (e2) {
        return;
      }
    }

    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) chunks.push(ev.data);
    };

    recorder.onstop = async () => {
      recording = false;
      const wasManual = manualTapActive;
      manualTapActive = false;
      const dur = Date.now() - recStartTs;
      const totalBytes = chunks.reduce((acc, b) => acc + (b.size || 0), 0);

      if (!chunks.length || dur < 260 || totalBytes < 380) {
        setStatus('🎙️ ස්වයංක්‍රීයව අසාගෙන සිටී — කෙලින්ම කතා කරන්න...', 'listening');
        return;
      }

      lastTurnSentTs = Date.now();
      busy = true;
      setStatus('🧠 ඔබ කියූ දේ හඳුනාගනිමින්...', 'thinking');
      const blob = new Blob(chunks, { type: recorder.mimeType || mime || 'audio/webm' });
      const fd = new FormData();
      fd.append('audio', blob, 'voice.webm');
      if (wasManual) fd.append('manual_tap', '1');
      fd.append('surface', cfg.surface);
      fd.append('table_id', String(cfg.getTableId() || 1));
      fd.append('cart', JSON.stringify(cfg.getCart() || []));

      try {
        const res = await fetch('/api/voice_audio', { method: 'POST', body: fd });
        const data = await res.json();
        if (data && !data.ignore) {
          cfg.onResponse(data);
          if (data.audio_b64) {
            setStatus(`🔊 (${data.voice_engine || 'HD'}) ${(data.reply || '').slice(0, 38)}`, 'speaking');
            await playMaleRobotAudio(data.audio_b64, data.reply, data.audio_mime);
          }
        }
      } catch (_) {}

      busy = false;
      postSpeakMuteUntil = Math.max(postSpeakMuteUntil, Date.now() + 300);
      setStatus(
        handsFree ? '🎙️ ස්වයංක්‍රීයව අසාගෙන සිටී — කෙලින්ම කතා කරන්න...' : '🎤 ස්වයංක්‍රීය හඬ OFF',
        handsFree ? 'listening' : ''
      );
    };

    recStartTs = Date.now();
    lastLoudTs = Date.now();
    recording = true;
    recorder.start(100);
    setStatus('🔴 ඔබ කතා කරනවා ඇසේ...', 'recording');
  }

  function stopRecordingPhrase() {
    if (recorder && recording && recorder.state !== 'inactive') {
      try { recorder.stop(); } catch (_) {}
    }
  }

  function startVadLoop() {
    if (vadTimer) clearInterval(vadTimer);
    const timeBuf = new Uint8Array(256);
    vadTimer = setInterval(() => {
      if (!analyser) return;
      analyser.getByteTimeDomainData(timeBuf);
      let sumSq = 0;
      for (let i = 0; i < timeBuf.length; i++) {
        const v = (timeBuf[i] - 128) / 128;
        sumSq += v * v;
      }
      const rms = Math.sqrt(sumSq / timeBuf.length);
      const pct = Math.max(4, Math.min(100, Math.round(rms * 580)));
      cfg.onMicLevel(pct);
      if (cfg.meterBarId) {
        const bar = document.getElementById(cfg.meterBarId);
        if (bar) {
          bar.style.width = pct + '%';
          bar.style.background = recording ? '#ef4444' : (pct > 16 ? '#22c55e' : '#00e5ff');
        }
      }

      const now = Date.now();
      if (busy || now < postSpeakMuteUntil) return;
      if (!handsFree && !recording) return;

      if (!recording && rms < ambientNoiseFloor * 1.9) {
        ambientNoiseFloor = Math.max(0.004, ambientNoiseFloor * 0.96 + rms * 0.04);
      }
      const dynamicThreshold = Math.max(0.013, Math.min(0.062, ambientNoiseFloor * 1.8 + 0.006));

      if (rms > dynamicThreshold) {
        lastLoudTs = now;
        if (!recording && handsFree) startRecordingPhrase(false);
      } else if (recording) {
        const silenceWait = (manualTapActive && (now - recStartTs < 2400)) ? 1700 : 800;
        if (now - lastLoudTs > silenceWait || now - recStartTs > 9500) {
          stopRecordingPhrase();
        }
      }
    }, 45);
  }

  async function sendTextTurn(text) {
    if (!text || !text.trim()) return;
    lastTurnSentTs = Date.now();
    if (!audioCtx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) audioCtx = new AC();
    }
    if (audioCtx && audioCtx.state === 'suspended') {
      try { await audioCtx.resume(); } catch (_) {}
    }
    busy = true;
    setStatus(`🧠 "${text.trim().slice(0, 30)}"...`, 'thinking');
    try {
      const fd = new FormData();
      fd.append('text_hint', text.trim());
      fd.append('surface', cfg.surface);
      fd.append('table_id', String(cfg.getTableId() || 1));
      fd.append('cart', JSON.stringify(cfg.getCart() || []));
      const res = await fetch('/api/voice_audio', { method: 'POST', body: fd });
      const data = await res.json();
      if (data && !data.ignore) {
        cfg.onResponse(data);
        if (data.audio_b64) {
          setStatus(`🔊 (${data.voice_engine || 'HD'}) ${(data.reply || '').slice(0, 38)}`, 'speaking');
          await playMaleRobotAudio(data.audio_b64, data.reply, data.audio_mime);
        }
      }
    } catch (_) {}
    busy = false;
    setStatus(
      handsFree ? '🎙️ ස්වයංක්‍රීයව අසාගෙන සිටී — කෙලින්ම කතා කරන්න...' : '🎤 ස්වයංක්‍රීය හඬ OFF',
      handsFree ? 'listening' : ''
    );
  }

  async function enableHandsFree(silent = false) {
    handsFree = true;
    const ok = await ensureMic(silent);
    if (!ok) return false;
    postSpeakMuteUntil = Math.max(postSpeakMuteUntil, Date.now() + 400);
    setStatus('🎙️ ස්වයංක්‍රීය හඬ සක්‍රීයයි — බොත්තම් නොඔබා කෙලින්ම කතා කරන්න!', 'listening');
    return true;
  }

  async function toggleHandsFree() {
    if (!handsFree || !rawMicStream) {
      return enableHandsFree(false);
    }
    handsFree = false;
    if (recording) stopRecordingPhrase();
    stopFallbackWebSpeech();
    setStatus('🎤 ස්වයංක්‍රීය හඬ තාවකාලිකව OFF (නැවත ON කිරීමට ඔබන්න)', '');
    return false;
  }

  async function tapToTalkNow() {
    handsFree = true;
    const ok = await ensureMic(false);
    if (!ok) return;
    if (recording) {
      stopRecordingPhrase();
    } else {
      startRecordingPhrase(true);
    }
  }

  function cycleMicGain() {
    gainIdx = (gainIdx + 1) % GAIN_PRESETS.length;
    const p = GAIN_PRESETS[gainIdx];
    if (preAmpNode) preAmpNode.gain.value = p.gain;
    const gBtn = cfg.gainButtonId ? document.getElementById(cfg.gainButtonId) : null;
    if (gBtn) gBtn.textContent = '🎚️ මයික්: ' + p.label;
    return p;
  }

  function holdEchoMute(ms) {
    postSpeakMuteUntil = Math.max(postSpeakMuteUntil, Date.now() + (ms || 1500));
  }

  function bindZeroClickAutoUnlock() {
    if (autoUnlockBound) return;
    autoUnlockBound = true;

    const unlockHandler = async () => {
      if (audioCtx && audioCtx.state === 'suspended') {
        try { await audioCtx.resume(); } catch (_) {}
      }
      if (typeof cfg.onFirstUnlock === 'function') {
        const fn = cfg.onFirstUnlock;
        cfg.onFirstUnlock = null;
        try { await fn(false); } catch (_) {}
      } else if (handsFree) {
        await enableHandsFree(true);
      }
    };

    ['pointerdown', 'touchstart', 'keydown'].forEach((evt) => {
      window.addEventListener(evt, unlockHandler, { once: false, passive: true });
    });

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && handsFree) {
        enableHandsFree(true);
      }
    });

    if (watchdogTimer) clearInterval(watchdogTimer);
    watchdogTimer = setInterval(() => {
      if (!handsFree || document.hidden) return;
      if (audioCtx && audioCtx.state === 'suspended') {
        audioCtx.resume().catch(() => {});
      }
      const deadTrack = !rawMicStream || !rawMicStream.getAudioTracks().some((t) => t.readyState === 'live');
      if (deadTrack) {
        ensureMic(true);
      }
    }, 3500);
  }

  function init(options) {
    cfg = Object.assign(cfg, options || {});
    const btn = document.getElementById(cfg.buttonId);
    if (btn) btn.addEventListener('click', () => toggleHandsFree());
    const talkBtn = cfg.talkNowButtonId ? document.getElementById(cfg.talkNowButtonId) : null;
    if (talkBtn) talkBtn.addEventListener('click', () => tapToTalkNow());
    const gBtn = cfg.gainButtonId ? document.getElementById(cfg.gainButtonId) : null;
    if (gBtn) gBtn.addEventListener('click', () => cycleMicGain());

    bindZeroClickAutoUnlock();

    if (cfg.autoStart !== false) {
      setTimeout(async () => {
        if (typeof cfg.onFirstUnlock === 'function') {
          try {
            const ok = await cfg.onFirstUnlock(true);
            if (ok) cfg.onFirstUnlock = null;
          } catch (_) {}
        } else {
          await enableHandsFree(true);
        }
      }, 120);
    }
  }

  return {
    init,
    attachExistingAudioStream,
    enableHandsFree,
    toggleHandsFree,
    tapToTalkNow,
    cycleMicGain,
    adjustVolume,
    stopPlayback,
    sendTextTurn,
    playMaleRobotAudio,
    holdEchoMute,
    isHandsFree: () => handsFree,
  };
})();
