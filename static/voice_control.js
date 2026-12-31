/**
 * 100% Automatic Hands-Free Continuous Far-Field Voice Control + HD Male Robot Voice Player
 * - Starts AUTOMATICALLY on page load across ALL screens (/, /menu, /kitchen) — no button press needed
 *   once browser microphone permission is granted!
 * - Auto-resumes AudioContext + Mic + WebSpeech on any first screen touch & tab visibility restore
 * - Android Far-Field Audio (echoCancellation:false, noiseSuppression:false -> no 30cm VoIP mute gate)
 * - 3.6x / 5.2x Pre-Amp + Adaptive Noise-Floor VAD + Continuous 24/7 Self-Healing Listening Loop
 */
window.WaiterVoiceController = (function () {
  let audioCtx = null;
  let analyser = null;
  let preAmpNode = null;
  let rawMicStream = null;
  let boostedStream = null;
  let recorder = null;
  let chunks = [];
  let handsFree = true; // 100% AUTOMATIC HANDS-FREE ON BY DEFAULT!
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

  // Parallel browser SpeechRecognition (works even if AudioContext is initially suspended before first touch!)
  let webSpeechRec = null;
  let webSpeechRunning = false;
  let latestBrowserHint = '';
  let latestBrowserHintTs = 0;

  const GAIN_PRESETS = [
    { gain: 3.8, label: '3.8× (දුර සවන්දීම)' },
    { gain: 5.4, label: '5.4× (උපරිම මයික් බලය)' },
    { gain: 2.2, label: '2.2× (සාමාන්‍ය)' },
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
      talkBtn.textContent = recording ? '🔴 අසමින් සිටී...' : '🎙️ කෙලින්ම කතා කරන්න';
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
      try { currentAudioEl.pause(); } catch (_) {}
      currentAudioEl = null;
    }
  }

  function startParallelWebSpeechHint() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR || !handsFree) return;
    if (webSpeechRec && webSpeechRunning) return;
    try {
      if (!webSpeechRec) {
        webSpeechRec = new SR();
        webSpeechRec.continuous = true;
        webSpeechRec.interimResults = true;
        webSpeechRec.lang = 'si-LK';
        webSpeechRec.onstart = () => { webSpeechRunning = true; };
        webSpeechRec.onresult = (ev) => {
          for (let i = ev.resultIndex; i < ev.results.length; i++) {
            const t = (ev.results[i][0].transcript || '').trim();
            if (!t) continue;
            latestBrowserHint = t;
            latestBrowserHintTs = Date.now();
            // If AudioContext is still suspended (no screen touch yet) or MediaRecorder didn't trigger,
            // dispatch the finalized spoken command 100% automatically!
            const ctxSuspended = !audioCtx || audioCtx.state !== 'running';
            if (
              ev.results[i].isFinal &&
              handsFree &&
              !busy &&
              Date.now() >= postSpeakMuteUntil &&
              (ctxSuspended || !recording) &&
              (Date.now() - lastTurnSentTs > 1100)
            ) {
              latestBrowserHint = '';
              sendTextTurn(t);
            }
          }
        };
        webSpeechRec.onend = () => {
          webSpeechRunning = false;
          if (handsFree) {
            setTimeout(() => {
              if (handsFree && !webSpeechRunning) {
                try { webSpeechRec.start(); } catch (_) {}
              }
            }, 260);
          }
        };
        webSpeechRec.onerror = () => {
          webSpeechRunning = false;
        };
      }
      webSpeechRec.start();
    } catch (_) {}
  }

  function buildBoostedMicGraph(rawStream) {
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
      comp.threshold.value = -14;
      comp.knee.value = 10;
      comp.ratio.value = 4.0;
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
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!audioCtx && AC) audioCtx = new AC();
    if (audioCtx && audioCtx.state === 'suspended') {
      try { await audioCtx.resume(); } catch (_) {}
    }
    buildBoostedMicGraph(rawStream);
    handsFree = true;
    postSpeakMuteUntil = Date.now() + 700;
    startParallelWebSpeechHint();
    setStatus('🎙️ ස්වයංක්‍රීය හඬ සක්‍රීයයි — බොත්තම් නොඔබා කෙලින්ම කතා කරන්න!', 'listening');
    return true;
  }

  async function ensureMic(silent = false) {
    if (rawMicStream && rawMicStream.getAudioTracks().some((t) => t.readyState === 'live')) {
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
      startParallelWebSpeechHint();
      return true;
    } catch (err) {
      // Even if getUserMedia awaits gesture/permission, try WebSpeech & wait for first screen touch
      startParallelWebSpeechHint();
      setStatus('👆 පළමු වරට පමණක් තිරය ඕනෑම තැනක ස්පර්ශ කර Allow දෙන්න (ඉන්පසු 100% ස්වයංක්‍රීයයි)', 'waiting_gesture');
      if (!silent) {
        alert('මයික්‍රොෆෝනයට Allow ලබා දෙන්න (Chrome Site Settings -> Microphone -> Allow).\n(' + err.message + ')');
      }
      return false;
    }
  }

  let speakerVolume = 1.15;

  function adjustVolume(delta) {
    speakerVolume = Math.max(0.35, Math.min(1.6, speakerVolume + delta));
    return Math.round((speakerVolume / 1.15) * 100);
  }

  async function playMaleRobotAudio(b64, replyText, audioMime) {
    if (!b64) return;
    postSpeakMuteUntil = Date.now() + 14000;
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const rawBuf = bytes.buffer;

    if (audioCtx) {
      try {
        if (audioCtx.state === 'suspended') await audioCtx.resume();
        if (audioCtx.state === 'running') {
          const decoded = await audioCtx.decodeAudioData(rawBuf.slice(0));
          await new Promise((resolve) => {
            const src = audioCtx.createBufferSource();
            src.buffer = decoded;
            currentBufSource = src;

            // 1. Cut sub-80Hz tiny-speaker cone rattle
            const rumbleCut = audioCtx.createBiquadFilter();
            rumbleCut.type = 'highpass';
            rumbleCut.frequency.value = 80;

            // 2. Deep authoritative masculine chest resonance (145Hz baritone warmth)
            const deepChest = audioCtx.createBiquadFilter();
            deepChest.type = 'peaking';
            deepChest.frequency.value = 145;
            deepChest.Q.value = 1.05;
            deepChest.gain.value = 3.4;

            // 3. Carve out 340Hz boxy mud so Sinhala vowels never blur together
            const antiMud = audioCtx.createBiquadFilter();
            antiMud.type = 'peaking';
            antiMud.frequency.value = 340;
            antiMud.Q.value = 1.4;
            antiMud.gain.value = -2.4;

            // 4. Crisp Sinhala consonant & syllable articulation (2850Hz diction presence)
            const diction = audioCtx.createBiquadFilter();
            diction.type = 'peaking';
            diction.frequency.value = 2850;
            diction.Q.value = 0.9;
            diction.gain.value = 2.8;

            const volNode = audioCtx.createGain();
            volNode.gain.value = speakerVolume;

            // 5. Transparent brickwall limiter prevents any distortion/clipping
            const limiter = audioCtx.createDynamicsCompressor();
            limiter.threshold.value = -2.0;
            limiter.knee.value = 5;
            limiter.ratio.value = 8;
            limiter.attack.value = 0.002;
            limiter.release.value = 0.09;

            src.connect(rumbleCut);
            rumbleCut.connect(deepChest);
            deepChest.connect(antiMud);
            antiMud.connect(diction);
            diction.connect(volNode);
            volNode.connect(limiter);
            limiter.connect(audioCtx.destination);
            src.onended = () => {
              if (currentBufSource === src) currentBufSource = null;
              postSpeakMuteUntil = Date.now() + 380;
              resolve();
            };
            src.start(0);
          });
          return;
        }
      } catch (_) {}
    }

    try {
      const mime = audioMime || (b64.startsWith('UklGR') ? 'audio/wav' : 'audio/mpeg');
      const url = URL.createObjectURL(new Blob([rawBuf], { type: mime }));
      await new Promise((resolve) => {
        const audio = new Audio(url);
        audio.volume = Math.min(1.0, speakerVolume);
        currentAudioEl = audio;
        const done = () => {
          URL.revokeObjectURL(url);
          if (currentAudioEl === audio) currentAudioEl = null;
          postSpeakMuteUntil = Date.now() + 380;
          resolve();
        };
        audio.onended = done;
        audio.onerror = done;
        audio.play().catch(done);
      });
    } catch (_) {
      postSpeakMuteUntil = Date.now() + 320;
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
    latestBrowserHint = '';
    const mime = getSupportedAudioMime();
    try {
      recorder = mime
        ? new MediaRecorder(activeStream, { mimeType: mime, audioBitsPerSecond: 64000 })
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
      const hintFresh = (Date.now() - latestBrowserHintTs < 5500) ? latestBrowserHint.trim() : '';
      latestBrowserHint = '';

      if ((!chunks.length || dur < 250 || totalBytes < 350) && !hintFresh) {
        setStatus('🎙️ ස්වයංක්‍රීයව අසාගෙන සිටී — කෙලින්ම කතා කරන්න...', 'listening');
        return;
      }

      if (Date.now() - lastTurnSentTs < 700 && !wasManual) {
        setStatus('🎙️ ස්වයංක්‍රීයව අසාගෙන සිටී — කෙලින්ම කතා කරන්න...', 'listening');
        return;
      }

      lastTurnSentTs = Date.now();
      busy = true;
      setStatus(hintFresh ? `🧠 "${hintFresh}"...` : '🧠 රොබෝ සිරි හඬ හඳුනාගනිමින්...', 'thinking');
      const blob = new Blob(chunks, { type: recorder.mimeType || mime || 'audio/webm' });
      const fd = new FormData();
      if (totalBytes >= 300) fd.append('audio', blob, 'voice.webm');
      if (hintFresh) fd.append('text_hint', hintFresh);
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
            setStatus('🔊 ' + (data.reply || '').slice(0, 42), 'speaking');
            await playMaleRobotAudio(data.audio_b64, data.reply, data.audio_mime);
          }
        }
      } catch (_) {}

      busy = false;
      postSpeakMuteUntil = Math.max(postSpeakMuteUntil, Date.now() + 280);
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
      const dynamicThreshold = Math.max(0.013, Math.min(0.065, ambientNoiseFloor * 1.8 + 0.006));

      if (rms > dynamicThreshold) {
        lastLoudTs = now;
        if (!recording && handsFree) startRecordingPhrase(false);
      } else if (recording) {
        // Fast 760ms end-of-sentence pause so automatic voice turns feel instant & natural!
        const silenceWait = (manualTapActive && (now - recStartTs < 2400)) ? 1700 : 760;
        if (now - lastLoudTs > silenceWait || now - recStartTs > 10000) {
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
          setStatus('🔊 ' + (data.reply || '').slice(0, 42), 'speaking');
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
    startParallelWebSpeechHint();
    setStatus('🎙️ ස්වයංක්‍රීය හඬ සක්‍රීයයි — බොත්තම් නොඔබා කෙලින්ම කතා කරන්න!', 'listening');
    return true;
  }

  async function toggleHandsFree() {
    if (!handsFree || !rawMicStream) {
      return enableHandsFree(false);
    }
    handsFree = false;
    if (recording) stopRecordingPhrase();
    if (webSpeechRec) {
      try { webSpeechRec.stop(); } catch (_) {}
    }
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
        try { await fn(); } catch (_) {}
      } else if (handsFree) {
        await enableHandsFree(true);
      }
    };

    // Any touch/click/key anywhere on the screen unlocks AudioContext & Mic if browser held autoplay lock
    ['pointerdown', 'touchstart', 'keydown'].forEach((evt) => {
      window.addEventListener(evt, unlockHandler, { once: false, passive: true });
    });

    // Self-healing watchdog: keep mic, AudioContext & WebSpeech alive 24/7 even after screen sleep/wake!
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
      } else if (!webSpeechRunning) {
        startParallelWebSpeechHint();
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
      // Attempt 100% zero-touch automatic activation immediately on page load!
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
    sendTextTurn,
    playMaleRobotAudio,
    holdEchoMute,
    isHandsFree: () => handsFree,
  };
})();
