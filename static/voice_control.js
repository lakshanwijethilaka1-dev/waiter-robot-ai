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
  // CRITICAL XIAOMI/REDMI ANDROID FIX: Keep speakerCtx 100% separate from micCtx!
  // Sharing one AudioContext between createMediaStreamSource(mic) and destination routes audio to the tiny call earpiece.
  let speakerCtx = null;
  let micCtx = null;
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

  // Sentence-Queue Playback + Word-Sync + Real-Time Barge-In State
  let playbackQueue = [];
  let playbackRunId = 0;
  let isPlayingSpeech = false;
  let wordSyncTimer = null;
  let bargeInLoudFrames = 0;
  let playbackResolveFn = null;

  // Fallback WebSpeech ONLY used if getUserMedia mic stream is completely unavailable
  let fallbackSpeechRec = null;

  const GAIN_PRESETS = [
    { gain: 1.85, label: '1.8× (පැහැදිලි සවන්දීම)' },
    { gain: 2.8, label: '2.8× (දුර සවන්දීම)' },
    { gain: 1.3, label: '1.3× (සාමාන්‍ය)' },
  ];
  let gainIdx = 0;
  let utterancePeakRms = 0;
  let vadWarmupUntil = 0;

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
    onWordSync: () => {},
    onMicLevel: () => {},
    onStateChange: () => {},
    onFirstUnlock: null,
  };

  let audioUnlocked = false;
  let htmlAudioBlessed = false;
  let sharedAudioEl = null;

  function getPersistentAudioEl() {
    const domEl = document.getElementById('ttsAudio');
    if (domEl) return domEl;
    if (!sharedAudioEl) {
      sharedAudioEl = new Audio();
      sharedAudioEl.preload = 'auto';
    }
    return sharedAudioEl;
  }

  /**
   * Synchronously unlock dedicated Speaker AudioContext + persistent HTML5 <audio> inside a REAL user gesture!
   * Never call this from a non-gesture setTimeout.
   */
  function unlockAudioEngineSync(isRealGesture = true, playReadyChime = false) {
    if (!isRealGesture) return;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!speakerCtx && AC) {
        speakerCtx = new AC();
      }
      if (speakerCtx) {
        if (speakerCtx.state === 'suspended') {
          speakerCtx.resume().catch(() => {});
        }
        if (playReadyChime) {
          const now = speakerCtx.currentTime;
          const osc = speakerCtx.createOscillator();
          const g = speakerCtx.createGain();
          osc.type = 'sine';
          osc.frequency.setValueAtTime(523.25, now);
          osc.frequency.exponentialRampToValueAtTime(659.25, now + 0.09);
          g.gain.setValueAtTime(0.12, now);
          g.gain.exponentialRampToValueAtTime(0.001, now + 0.15);
          osc.connect(g);
          g.connect(speakerCtx.destination);
          osc.start(now);
          osc.stop(now + 0.16);
        } else if (!audioUnlocked) {
          const silentBuf = speakerCtx.createBuffer(1, 1, 22050);
          const silentSrc = speakerCtx.createBufferSource();
          silentSrc.buffer = silentBuf;
          silentSrc.connect(speakerCtx.destination);
          silentSrc.start(0);
        }
        audioUnlocked = true;
      }
    } catch (_) {}

    try {
      const el = getPersistentAudioEl();
      el.muted = false;
      el.volume = speakerVolume;
      const hasActiveBlob = Boolean(el.src && el.src.startsWith('blob:'));
      if (!htmlAudioBlessed && !isPlayingSpeech && !hasActiveBlob) {
        const blessUri = 'data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA';
        el.src = blessUri;
        const p = el.play();
        if (p && typeof p.then === 'function') {
          p.then(() => {
            htmlAudioBlessed = true;
            if (!isPlayingSpeech && el.src === blessUri) el.pause();
          }).catch(() => {});
        }
      }
    } catch (_) {}

    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!micCtx && AC) {
        micCtx = new AC();
      }
      if (micCtx && micCtx.state === 'suspended') {
        micCtx.resume().catch(() => {});
      }
    } catch (_) {}
  }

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
      if (btn.classList.contains('orb-btn')) {
        btn.textContent = handsFree ? 'ılı' : '🔇';
      } else {
        btn.textContent = handsFree ? '🟢 ස්වයංක්‍රීය හඬ: සක්‍රීයයි (AUTO)' : '🎤 ස්වයංක්‍රීය හඬ ON කරන්න';
      }
      btn.dataset.vstate = handsFree ? (stateName || 'listening') : '';
    }
    const talkBtn = cfg.talkNowButtonId ? document.getElementById(cfg.talkNowButtonId) : null;
    if (talkBtn) {
      if (talkBtn.classList.contains('cam-flip-mini')) {
        talkBtn.textContent = recording ? '🔴' : (isPlayingSpeech ? '⏹️' : '🎙️');
      } else {
        talkBtn.textContent = recording
          ? '🔴 අසමින් සිටී (යැවීමට ඔබන්න)'
          : (isPlayingSpeech ? '⏹️ බාධා කර කතා කරන්න (Barge-In)' : '🎙️ කෙලින්ම කතා කරන්න');
      }
      talkBtn.dataset.vstate = recording ? 'recording' : (handsFree ? 'listening' : '');
    }
    const st = document.getElementById(cfg.statusId);
    if (st) st.textContent = label;
    cfg.onStateChange(stateName || '', label);
  }

  function stopPlayback() {
    playbackRunId += 1;
    playbackQueue.length = 0;
    isPlayingSpeech = false;
    bargeInLoudFrames = 0;
    if (wordSyncTimer) {
      clearInterval(wordSyncTimer);
      wordSyncTimer = null;
    }
    if (currentBufSource) {
      try { currentBufSource.stop(); } catch (_) {}
      currentBufSource = null;
    }
    if (currentAudioEl) {
      try {
        currentAudioEl.onended = null;
        currentAudioEl.onerror = null;
        currentAudioEl.pause();
      } catch (_) {}
      currentAudioEl = null;
    }
    if (window.speechSynthesis) {
      try { window.speechSynthesis.cancel(); } catch (_) {}
    }
    if (playbackResolveFn) {
      const fn = playbackResolveFn;
      playbackResolveFn = null;
      try { fn(false); } catch (_) {}
    }
  }

  function bargeInInterrupt(notifyServer = true) {
    stopPlayback();
    postSpeakMuteUntil = 0;
    if (notifyServer) {
      fetch('/api/voice_barge_in', { method: 'POST' }).catch(() => {});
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

  let micRequestInFlight = null;
  let unlockInFlight = false;
  let pcmTapNode = null;
  let zeroSinkGain = null;
  let preRollRing = [];
  let preRollSamples = 0;
  let pcmRecChunks = [];
  let pcmRecSamples = 0;
  let zeroSignalFrames = 0;

  function encodeMonoWav16k(floatChunks, inputRate) {
    if (!floatChunks || !floatChunks.length) return null;
    let totalIn = 0;
    for (let i = 0; i < floatChunks.length; i++) totalIn += floatChunks[i].length;
    if (totalIn < 800) return null;

    const merged = new Float32Array(totalIn);
    let off = 0;
    for (let i = 0; i < floatChunks.length; i++) {
      merged.set(floatChunks[i], off);
      off += floatChunks[i].length;
    }

    const srcRate = inputRate && inputRate > 4000 ? inputRate : 48000;
    const dstRate = 16000;
    const ratio = srcRate / dstRate;
    const outLen = Math.max(1, Math.floor(merged.length / ratio));
    const wavBuf = new ArrayBuffer(44 + outLen * 2);
    const view = new DataView(wavBuf);

    const writeStr = (pos, str) => {
      for (let i = 0; i < str.length; i++) view.setUint8(pos + i, str.charCodeAt(i));
    };
    writeStr(0, 'RIFF');
    view.setUint32(4, 36 + outLen * 2, true);
    writeStr(8, 'WAVE');
    writeStr(12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, 1, true);
    view.setUint32(24, dstRate, true);
    view.setUint32(28, dstRate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, 'data');
    view.setUint32(40, outLen * 2, true);

    // Peak normalize softly if user spoke quietly from 1-2 meters away
    let peak = 0.001;
    for (let i = 0; i < merged.length; i += 4) {
      const a = Math.abs(merged[i]);
      if (a > peak) peak = a;
    }
    const normGain = peak < 0.35 ? Math.min(3.4, 0.72 / peak) : (peak > 0.98 ? 0.94 / peak : 1.0);

    let bytePos = 44;
    for (let i = 0; i < outLen; i++) {
      const srcIdx = Math.min(merged.length - 1, Math.floor(i * ratio));
      const s = Math.max(-1, Math.min(1, merged[srcIdx] * normGain));
      view.setInt16(bytePos, s < 0 ? s * 0x8000 : s * 0x7fff, true);
      bytePos += 2;
    }
    return new Blob([wavBuf], { type: 'audio/wav' });
  }

  function buildBoostedMicGraph(rawStream) {
    stopFallbackWebSpeech();
    rawMicStream = rawStream;
    boostedStream = rawStream;
    zeroSignalFrames = 0;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!micCtx && AC) micCtx = new AC();
    try {
      if (micCtx && micCtx.state === 'suspended') {
        micCtx.resume().catch(() => {});
      }
      if (pcmTapNode) {
        try { pcmTapNode.onaudioprocess = null; pcmTapNode.disconnect(); } catch (_) {}
      }
      if (zeroSinkGain) {
        try { zeroSinkGain.disconnect(); } catch (_) {}
      }

      const src = micCtx.createMediaStreamSource(rawStream);
      const hp = micCtx.createBiquadFilter();
      hp.type = 'highpass';
      hp.frequency.value = 85;

      preAmpNode = micCtx.createGain();
      preAmpNode.gain.value = GAIN_PRESETS[gainIdx].gain;

      analyser = micCtx.createAnalyser();
      analyser.fftSize = 256;

      // CRITICAL ANDROID CHROME FIX: Connect through a 0-gain sink to micCtx.destination so Chromium's
      // audio thread actively pulls live microphone PCM samples 24/7, while outputting 0.0 digital silence!
      pcmTapNode = micCtx.createScriptProcessor(2048, 1, 1);
      zeroSinkGain = micCtx.createGain();
      zeroSinkGain.gain.value = 0.0;

      const maxPreRoll = Math.round((micCtx.sampleRate || 48000) * 0.34);
      preRollRing = [];
      preRollSamples = 0;

      pcmTapNode.onaudioprocess = (ev) => {
        const inp = ev.inputBuffer.getChannelData(0);
        const copy = new Float32Array(inp.length);
        copy.set(inp);
        if (recording) {
          pcmRecChunks.push(copy);
          pcmRecSamples += copy.length;
        } else if (!isPlayingSpeech && Date.now() >= postSpeakMuteUntil) {
          preRollRing.push(copy);
          preRollSamples += copy.length;
          while (preRollSamples > maxPreRoll && preRollRing.length > 1) {
            preRollSamples -= preRollRing.shift().length;
          }
        }
      };

      src.connect(hp);
      hp.connect(preAmpNode);
      preAmpNode.connect(analyser);
      analyser.connect(pcmTapNode);
      pcmTapNode.connect(zeroSinkGain);
      zeroSinkGain.connect(micCtx.destination);
      vadWarmupUntil = Date.now() + 280;
    } catch (_) {}
    startVadLoop();
  }

  async function attachExistingAudioStream(inputStream) {
    if (!inputStream || !inputStream.getAudioTracks().length) return false;
    const audioOnlyStream = new MediaStream(inputStream.getAudioTracks());
    stopFallbackWebSpeech();
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!micCtx && AC) micCtx = new AC();
    if (micCtx && micCtx.state === 'suspended') {
      try { await micCtx.resume(); } catch (_) {}
    }
    buildBoostedMicGraph(audioOnlyStream);
    handsFree = true;
    postSpeakMuteUntil = Date.now() + 260;
    setStatus('🟢 සජීවී හඬ සක්‍රීයයි', 'listening');
    return true;
  }

  async function ensureMic(silent = false) {
    if (!silent) unlockAudioEngineSync(true, false);
    if (rawMicStream && rawMicStream.getAudioTracks().some((t) => t.readyState === 'live')) {
      stopFallbackWebSpeech();
      if (micCtx && micCtx.state === 'suspended') {
        try { await micCtx.resume(); } catch (_) {}
      }
      if (!analyser || !pcmTapNode) buildBoostedMicGraph(rawMicStream);
      return true;
    }
    if (micRequestInFlight) {
      return micRequestInFlight;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      startFallbackWebSpeechOnly();
      const isPlainHttpLan = location.protocol === 'http:' && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1';
      if (isPlainHttpLan) {
        setStatus(`🔒 මයික්/කැමරාව සඳහා https://${location.hostname}:8443 විවෘත කරන්න`, 'listening');
      } else {
        setStatus('⚠️ මෙම බ්‍රවුසරයේ මයික් පහසුකම අවහිර වී ඇත (HTTPS :8443 භාවිත කරන්න)', 'listening');
      }
      return false;
    }

    micRequestInFlight = (async () => {
      try {
        let rawStream = null;
        try {
          // Far-field omnidirectional mic mode (echoCancellation:false prevents Android's 25cm handset mute gate!)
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
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!micCtx && AC) micCtx = new AC();
        if (micCtx && micCtx.state === 'suspended') {
          try { await micCtx.resume(); } catch (_) {}
        }
        buildBoostedMicGraph(rawStream);
        return true;
      } catch (err) {
        if (!silent) {
          startFallbackWebSpeechOnly();
          const errName = (err && err.name) || '';
          if (errName === 'NotReadableError' || errName === 'TrackStartError') {
            setStatus('⚠️ වෙනත් App එකක් මයික් එක භාවිත කරයි — එය වසා තිරය ස්පර්ශ කරන්න', 'listening');
          } else {
            setStatus('👆 Chrome හි ඉහළ 🔒 ඔබා Microphone සහ Camera වලට Allow දෙන්න', 'listening');
          }
        }
        return false;
      } finally {
        micRequestInFlight = null;
      }
    })();

    return micRequestInFlight;
  }

  /**
   * Play a single sentence segment out of the Phone's Main Loudspeaker (STREAM_MUSIC):
   *   Tier 1: Pre-blessed HTML5 <audio id="ttsAudio"> (full Android STREAM_MUSIC loudspeaker volume!)
   *   Tier 2: Dedicated speaker-only WebAudio AudioContext (isolated from micCtx!)
   *   Tier 3: Browser speechSynthesis fallback
   */
  async function playSingleSegment(seg, segIdx, totalSegs, myRunId) {
    if (!seg || myRunId !== playbackRunId) return false;

    const b64 = seg.audio_b64 || '';
    const segText = seg.text || '';
    const words = Array.isArray(seg.words) && seg.words.length
      ? seg.words
      : segText.split(/\s+/).filter(Boolean);

    cfg.onWordSync({
      text: segText,
      words,
      activeWordIdx: 0,
      segIdx,
      totalSegs,
      done: false,
    });

    let rawBuf = null;
    if (b64) {
      try {
        const bin = atob(b64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        rawBuf = bytes.buffer;
      } catch (_) {
        rawBuf = null;
      }
    }
    const mime = seg.audio_mime || (b64.startsWith('UklGR') ? 'audio/wav' : 'audio/mpeg');

    let playedNative = false;

    // Tier 1: Persistent HTML5 <audio id="ttsAudio"> -> 100% full STREAM_MUSIC loudspeaker on Xiaomi/Redmi/Samsung!
    if (rawBuf && myRunId === playbackRunId) {
      try {
        const url = URL.createObjectURL(new Blob([rawBuf], { type: mime }));
        playedNative = await new Promise((resolve) => {
          playbackResolveFn = resolve;
          const audio = getPersistentAudioEl();
          audio.pause();
          audio.muted = false;
          audio.volume = speakerVolume;
          audio.src = url;
          currentAudioEl = audio;

          if (wordSyncTimer) clearInterval(wordSyncTimer);
          wordSyncTimer = setInterval(() => {
            if (myRunId !== playbackRunId || currentAudioEl !== audio) return;
            const dur = audio.duration && isFinite(audio.duration) ? audio.duration : Math.max(1.2, words.length * 0.34);
            const ratio = Math.max(0, Math.min(0.999, (audio.currentTime || 0) / Math.max(0.2, dur)));
            const wIdx = Math.min(words.length - 1, Math.floor(ratio * words.length));
            cfg.onWordSync({ text: segText, words, activeWordIdx: wIdx, segIdx, totalSegs, done: false });
          }, 55);

          const cleanup = (ok) => {
            if (wordSyncTimer) { clearInterval(wordSyncTimer); wordSyncTimer = null; }
            if (playbackResolveFn === resolve) playbackResolveFn = null;
            URL.revokeObjectURL(url);
            if (currentAudioEl === audio) currentAudioEl = null;
            resolve(ok);
          };
          audio.onended = () => cleanup(true);
          audio.onerror = () => cleanup(false);
          const playPromise = audio.play();
          if (playPromise && typeof playPromise.then === 'function') {
            playPromise.then(() => { htmlAudioBlessed = true; }).catch(() => cleanup(false));
          }
        });
      } catch (_) {
        playedNative = false;
      }
    }

    // Tier 2: Dedicated speaker-only WebAudio BufferSource (isolated from micCtx!)
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!playedNative && rawBuf && myRunId === playbackRunId && AC) {
      try {
        if (!speakerCtx) speakerCtx = new AC();
        if (speakerCtx.state === 'suspended') {
          await speakerCtx.resume();
        }
        if (speakerCtx.state === 'running') {
          const decoded = await speakerCtx.decodeAudioData(rawBuf.slice(0));
          if (myRunId !== playbackRunId) return false;
          const startedAt = speakerCtx.currentTime;
          const dur = Math.max(0.2, decoded.duration || 1.5);
          await new Promise((resolve) => {
            playbackResolveFn = resolve;
            const src = speakerCtx.createBufferSource();
            src.buffer = decoded;
            currentBufSource = src;
            const gainNode = speakerCtx.createGain();
            gainNode.gain.value = Math.min(1.5, speakerVolume * 1.25);
            src.connect(gainNode);
            gainNode.connect(speakerCtx.destination);

            if (wordSyncTimer) clearInterval(wordSyncTimer);
            wordSyncTimer = setInterval(() => {
              if (myRunId !== playbackRunId) return;
              const ratio = Math.max(0, Math.min(0.999, (speakerCtx.currentTime - startedAt) / dur));
              const wIdx = Math.min(words.length - 1, Math.floor(ratio * words.length));
              cfg.onWordSync({ text: segText, words, activeWordIdx: wIdx, segIdx, totalSegs, done: false });
            }, 55);

            src.onended = () => {
              if (wordSyncTimer) { clearInterval(wordSyncTimer); wordSyncTimer = null; }
              if (playbackResolveFn === resolve) playbackResolveFn = null;
              if (currentBufSource === src) currentBufSource = null;
              resolve(true);
            };
            src.start(0);
          });
          playedNative = true;
        }
      } catch (_) {
        playedNative = false;
      }
    }

    // Tier 3: Browser SpeechSynthesis fallback
    if (!playedNative && myRunId === playbackRunId && segText) {
      if (window.speechSynthesis) {
        try {
          const u = new SpeechSynthesisUtterance(segText);
          u.lang = 'si-LK';
          u.rate = 0.96;
          window.speechSynthesis.speak(u);
        } catch (_) {}
      }
      await new Promise((resolve) => {
        let wIdx = 0;
        wordSyncTimer = setInterval(() => {
          if (myRunId !== playbackRunId) { clearInterval(wordSyncTimer); resolve(); return; }
          cfg.onWordSync({ text: segText, words, activeWordIdx: wIdx, segIdx, totalSegs, done: false });
          wIdx += 1;
          if (wIdx >= words.length) {
            clearInterval(wordSyncTimer);
            wordSyncTimer = null;
            resolve();
          }
        }, 250);
      });
    }

    if (myRunId === playbackRunId && words.length) {
      cfg.onWordSync({
        text: segText,
        words,
        activeWordIdx: words.length - 1,
        segIdx,
        totalSegs,
        done: segIdx === totalSegs - 1,
      });
    }
    return playedNative;
  }

  /**
   * Queue & play ordered sentence segments sequentially with word-sync and live Barge-In support.
   */
  async function playSpeechSegments(segments, fallbackB64, fallbackText, fallbackMime) {
    stopPlayback();
    const list = Array.isArray(segments) && segments.length
      ? segments.slice()
      : (fallbackB64 ? [{ text: fallbackText || '', audio_b64: fallbackB64, audio_mime: fallbackMime }] : (fallbackText ? [{ text: fallbackText }] : []));
    if (!list.length) return;

    const myRunId = ++playbackRunId;
    playbackQueue = list.slice();
    isPlayingSpeech = true;
    bargeInLoudFrames = 0;

    for (let i = 0; i < list.length; i++) {
      if (myRunId !== playbackRunId || !isPlayingSpeech) break;
      const seg = list[i];
      setStatus(`🔊 (${seg.voice_engine || 'Sameera-HD'} ${i + 1}/${list.length}) ${(seg.text || '').slice(0, 36)}`, 'speaking');
      await playSingleSegment(seg, i, list.length, myRunId);
    }

    if (myRunId === playbackRunId) {
      isPlayingSpeech = false;
      playbackQueue.length = 0;
      postSpeakMuteUntil = Date.now() + 280;
      setStatus(
        handsFree ? '🎙️ ස්වයංක්‍රීයව අසාගෙන සිටී — කෙලින්ම කතා කරන්න...' : '🎤 ස්වයංක්‍රීය හඬ OFF',
        handsFree ? 'listening' : ''
      );
    }
  }

  async function playMaleRobotAudio(b64, replyText, audioMime, segments) {
    return playSpeechSegments(segments, b64, replyText, audioMime);
  }

  async function uploadRecordedPhrase(uploadBlob, filename, wasManual) {
    bargeInInterrupt(true);
    lastTurnSentTs = Date.now();
    busy = true;
    setStatus('🧠 ඔබ කියූ දේ තේරුම් ගනිමින්...', 'thinking');
    let data = null;
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const retryFd = new FormData();
        retryFd.append('audio', uploadBlob, filename);
        if (wasManual) retryFd.append('manual_tap', '1');
        retryFd.append('surface', cfg.surface);
        retryFd.append('table_id', String(cfg.getTableId() || 1));
        retryFd.append('cart', JSON.stringify(cfg.getCart() || []));
        const res = await fetch('/api/voice_audio', { method: 'POST', body: retryFd });
        if (!res.ok) break;
        data = await res.json();
        break;
      } catch (_) {
        if (attempt < 2) {
          setStatus('🔄 Wi-Fi සම්බන්ධ වෙමින්...', 'thinking');
          await new Promise((r) => setTimeout(r, 600 * (attempt + 1)));
        }
      }
    }

    busy = false;
    if (data && !data.ignore) {
      const hasAudio = (Array.isArray(data.speech_segments) && data.speech_segments.length) || Boolean(data.audio_b64 || data.reply);
      const speechPromise = hasAudio
        ? playSpeechSegments(data.speech_segments, data.audio_b64, data.reply, data.audio_mime)
        : Promise.resolve();
      cfg.onResponse(data, speechPromise);
      if (hasAudio) return;
    }

    postSpeakMuteUntil = Math.max(postSpeakMuteUntil, Date.now() + 240);
    setStatus(
      handsFree ? '🟢 සජීවීව සවන් දෙමින් සිටී' : '🎤 හඬ පාලනය OFF',
      handsFree ? 'listening' : ''
    );
  }

  function finalizeRecordedUtterance() {
    if (!recording) return;
    recording = false;
    const wasManual = manualTapActive;
    const peakSeen = utterancePeakRms;
    manualTapActive = false;
    utterancePeakRms = 0;
    const dur = Date.now() - recStartTs;

    const capturedPcm = pcmRecChunks.slice();
    const capturedSamples = pcmRecSamples;
    pcmRecChunks = [];
    pcmRecSamples = 0;

    if (recorder && recorder.state !== 'inactive') {
      try { recorder.onstop = null; recorder.stop(); } catch (_) {}
    }
    recorder = null;

    if (dur < 200 || (capturedSamples < 1400 && !chunks.length)) {
      setStatus('🟢 සජීවීව සවන් දෙමින් සිටී', 'listening');
      return;
    }

    if (!wasManual && peakSeen > 0 && peakSeen < ambientNoiseFloor * 1.32 + 0.0025) {
      ambientNoiseFloor = Math.max(0.003, Math.min(0.05, ambientNoiseFloor * 0.68 + peakSeen * 0.32));
      setStatus('🟢 සජීවීව සවන් දෙමින් සිටී', 'listening');
      return;
    }

    // Prefer pure 16kHz 16-bit mono RIFF WAV (includes 340ms pre-roll & works 100% even without ffmpeg on Pi!)
    const wavBlob = encodeMonoWav16k(capturedPcm, micCtx ? micCtx.sampleRate : 48000);
    if (wavBlob && wavBlob.size > 1200) {
      chunks = [];
      uploadRecordedPhrase(wavBlob, 'voice.wav', wasManual);
      return;
    }

    if (chunks.length) {
      const fallbackBlob = new Blob(chunks, { type: getSupportedAudioMime() || 'audio/webm' });
      chunks = [];
      if (fallbackBlob.size > 320) {
        uploadRecordedPhrase(fallbackBlob, 'voice.webm', wasManual);
        return;
      }
    }
    setStatus('🟢 සජීවීව සවන් දෙමින් සිටී', 'listening');
  }

  function startRecordingPhrase(isManualTap = false) {
    const hasLiveRaw = rawMicStream && rawMicStream.getAudioTracks().some((t) => t.readyState === 'live');
    const activeStream = hasLiveRaw ? rawMicStream : boostedStream;
    if (!activeStream || recording) return;
    if (isPlayingSpeech) {
      bargeInInterrupt(true);
    }
    if (isManualTap && busy) {
      stopPlayback();
      busy = false;
    }
    if (busy) return;
    if (!isManualTap && Date.now() < postSpeakMuteUntil) return;

    manualTapActive = !!isManualTap;
    chunks = [];
    // Seed PCM recording with 340ms pre-roll so the very first syllable spoken by the customer is NEVER clipped!
    pcmRecChunks = preRollRing.slice();
    pcmRecSamples = preRollSamples;
    preRollRing = [];
    preRollSamples = 0;

    const mime = getSupportedAudioMime();
    try {
      recorder = mime
        ? new MediaRecorder(activeStream, { mimeType: mime, audioBitsPerSecond: 96000 })
        : new MediaRecorder(activeStream);
      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunks.push(ev.data);
      };
      recorder.start(120);
    } catch (_) {
      recorder = null;
    }

    recStartTs = Date.now();
    lastLoudTs = Date.now();
    utterancePeakRms = 0;
    recording = true;
    setStatus('🔴 ඔබට සවන් දෙමින් සිටී...', 'recording');
  }

  function stopRecordingPhrase() {
    if (recording) {
      finalizeRecordedUtterance();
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
      const pct = Math.max(4, Math.min(100, Math.round(rms * 680)));
      cfg.onMicLevel(pct);
      if (cfg.meterBarId) {
        const bar = document.getElementById(cfg.meterBarId);
        if (bar) {
          bar.style.width = pct + '%';
          bar.style.background = recording ? '#ef4444' : (pct > 14 ? '#22c55e' : '#00e5ff');
        }
      }

      const now = Date.now();
      if (micCtx && micCtx.state === 'suspended') {
        if (audioUnlocked) micCtx.resume().catch(() => {});
        return;
      }

      // Self-healing watchdog: if Android WebAudio delivers flat-zero samples while mic track is live, rebuild graph!
      if (rms < 0.00002 && !isPlayingSpeech && audioUnlocked) {
        zeroSignalFrames += 1;
        if (zeroSignalFrames === 42 && rawMicStream && rawMicStream.getAudioTracks().some((t) => t.readyState === 'live')) {
          zeroSignalFrames = 0;
          try { buildBoostedMicGraph(rawMicStream); } catch (_) {}
          return;
        }
      } else {
        zeroSignalFrames = 0;
      }

      if (now < vadWarmupUntil && !recording) {
        ambientNoiseFloor = Math.max(0.003, Math.min(0.05, ambientNoiseFloor * 0.72 + rms * 0.28));
        return;
      }
      if (busy) return;

      // Software speaker-echo gate while Robot Siri speaks
      if (isPlayingSpeech) {
        bargeInLoudFrames = 0;
        postSpeakMuteUntil = Math.max(postSpeakMuteUntil, now + 360);
        return;
      }

      if (now < postSpeakMuteUntil) return;
      if (!handsFree && !recording) return;

      if (!recording) {
        if (rms <= ambientNoiseFloor * 1.45) {
          ambientNoiseFloor = Math.max(0.003, ambientNoiseFloor * 0.92 + rms * 0.08);
        } else {
          ambientNoiseFloor = Math.min(0.05, ambientNoiseFloor * 0.985 + rms * 0.015);
        }
      }

      const dynamicThreshold = Math.max(0.0065, Math.min(0.052, ambientNoiseFloor * 1.52 + 0.0032));

      if (!recording) {
        if (rms > dynamicThreshold && handsFree) {
          startRecordingPhrase(false);
          utterancePeakRms = rms;
        }
      } else {
        if (rms > utterancePeakRms) utterancePeakRms = rms;
        const activeSpeechLevel = Math.max(dynamicThreshold * 0.88, utterancePeakRms * 0.32);
        if (rms > activeSpeechLevel) {
          lastLoudTs = now;
        } else {
          const silenceWait = (manualTapActive && (now - recStartTs < 2400)) ? 1350 : 680;
          if (now - lastLoudTs > silenceWait || now - recStartTs > 6800) {
            stopRecordingPhrase();
          }
        }
      }
    }, 40);
  }

  async function sendTextTurn(text) {
    if (!text || !text.trim()) return;
    unlockAudioEngineSync(true, false);
    bargeInInterrupt(true);
    lastTurnSentTs = Date.now();
    if (speakerCtx && speakerCtx.state === 'suspended') {
      try { await speakerCtx.resume(); } catch (_) {}
    }
    busy = true;
    setStatus(`🧠 "${text.trim().slice(0, 30)}"...`, 'thinking');
    let data = null;
    try {
      const fd = new FormData();
      fd.append('text_hint', text.trim());
      fd.append('surface', cfg.surface);
      fd.append('table_id', String(cfg.getTableId() || 1));
      fd.append('cart', JSON.stringify(cfg.getCart() || []));
      const res = await fetch('/api/voice_audio', { method: 'POST', body: fd });
      data = await res.json();
    } catch (_) {}
    busy = false;
    if (data && !data.ignore) {
      const hasAudio = (Array.isArray(data.speech_segments) && data.speech_segments.length) || Boolean(data.audio_b64 || data.reply);
      const speechPromise = hasAudio
        ? playSpeechSegments(data.speech_segments, data.audio_b64, data.reply, data.audio_mime)
        : Promise.resolve();
      cfg.onResponse(data, speechPromise);
      if (hasAudio) return;
    }
    setStatus(
      handsFree ? '🟢 සජීවීව සවන් දෙමින් සිටී' : '🎤 හඬ පාලනය OFF',
      handsFree ? 'listening' : ''
    );
  }

  async function enableHandsFree(silent = false) {
    if (!silent) {
      unlockAudioEngineSync(true, false);
    }
    handsFree = true;
    const ok = await ensureMic(silent);
    if (!ok) return false;
    if (micCtx && micCtx.state === 'suspended' && !silent) {
      try { await micCtx.resume(); } catch (_) {}
    }
    postSpeakMuteUntil = Math.max(postSpeakMuteUntil, Date.now() + 300);
    if (micCtx && micCtx.state === 'suspended') {
      setStatus('👆 ආරම්භ කිරීමට තිරය එක්වරක් ස්පර්ශ කරන්න', 'listening');
    } else {
      setStatus('🟢 සජීවීව සවන් දෙමින් සිටී', 'listening');
    }
    return true;
  }

  async function unlockFromGesture(isRealGesture = true) {
    if (isRealGesture) {
      unlockAudioEngineSync(true, true);
    }
    return enableHandsFree(!isRealGesture);
  }

  async function toggleHandsFree() {
    unlockAudioEngineSync(true, false);
    if (!handsFree || !rawMicStream) {
      return enableHandsFree(false);
    }
    handsFree = false;
    if (recording) stopRecordingPhrase();
    bargeInInterrupt(true);
    stopFallbackWebSpeech();
    setStatus('🎤 හඬ පාලනය තාවකාලිකව OFF', '');
    return false;
  }

  async function tapToTalkNow() {
    unlockAudioEngineSync(true, false);
    if (isPlayingSpeech) {
      bargeInInterrupt(true);
    }
    handsFree = true;
    const ok = await ensureMic(false);
    if (!ok) {
      const inp = document.getElementById('voiceTextInput');
      if (inp) inp.focus();
      return;
    }
    if (recording) {
      stopRecordingPhrase();
    } else {
      startRecordingPhrase(true);
    }
  }

  function cycleMicGain() {
    unlockAudioEngineSync(true, false);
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

  function hasLiveMic() {
    return Boolean(
      rawMicStream &&
      rawMicStream.getAudioTracks().some((t) => t.readyState === 'live') &&
      (!micCtx || micCtx.state === 'running')
    );
  }

  function bindZeroClickAutoUnlock() {
    if (autoUnlockBound) return;
    autoUnlockBound = true;

    ['pointerdown', 'touchstart'].forEach((evt) => {
      window.addEventListener(evt, () => unlockAudioEngineSync(true, false), { once: false, passive: true });
    });

    const clickUnlockHandler = async () => {
      unlockAudioEngineSync(true, false);
      if (unlockInFlight) return;
      unlockInFlight = true;
      try {
        if (typeof cfg.onFirstUnlock === 'function') {
          const ok = await cfg.onFirstUnlock(false);
          if (ok && hasLiveMic() && audioUnlocked) cfg.onFirstUnlock = null;
        } else if (handsFree && !hasLiveMic()) {
          await enableHandsFree(false);
        }
      } catch (_) {
      } finally {
        unlockInFlight = false;
      }
    };

    ['click', 'keydown'].forEach((evt) => {
      window.addEventListener(evt, clickUnlockHandler, { once: false, passive: true });
    });

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && handsFree && rawMicStream) {
        if (micCtx && micCtx.state === 'suspended') micCtx.resume().catch(() => {});
        if (speakerCtx && speakerCtx.state === 'suspended' && audioUnlocked) speakerCtx.resume().catch(() => {});
      }
    });

    if (watchdogTimer) clearInterval(watchdogTimer);
    watchdogTimer = setInterval(() => {
      if (!handsFree || document.hidden) return;
      if (speakerCtx && speakerCtx.state === 'suspended' && audioUnlocked) {
        speakerCtx.resume().catch(() => {});
      }
      if (micCtx && micCtx.state === 'suspended' && audioUnlocked) {
        micCtx.resume().catch(() => {});
      }
    }, 2500);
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

    // Wait for the real user touch gesture on robot_head so Android Chrome opens Mic + Camera + AudioContext
    // in 'running' state with 100% live WebAudio samples (never create a suspended pre-gesture MediaStreamSource!).
    setStatus('👆 ආරම්භ කිරීමට තිරය එක්වරක් ස්පර්ශ කරන්න', 'listening');
  }

  return {
    init,
    unlockAudioEngineSync,
    unlockFromGesture,
    attachExistingAudioStream,
    enableHandsFree,
    toggleHandsFree,
    tapToTalkNow,
    cycleMicGain,
    adjustVolume,
    stopPlayback,
    bargeInInterrupt,
    sendTextTurn,
    playMaleRobotAudio,
    playSpeechSegments,
    holdEchoMute,
    hasLiveMic,
    isAudioAwake: () => Boolean(audioUnlocked && (!speakerCtx || speakerCtx.state === 'running')),
    getLastTurnTs: () => lastTurnSentTs,
    isHandsFree: () => handsFree,
    isSpeaking: () => isPlayingSpeech,
  };
})();
