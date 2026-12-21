/* Knock tones: a guest's phone plays its knock code as near-ultrasonic tones, and the host's control page
   hears them through the PC's microphone. That proves the guest is in the same room as the PC.

   A code is CODE_LENGTH symbols, each 0..SYMBOLS-1. On the air it is: a START tone, then one tone per symbol,
   each TONE_MS long with GAP_MS of silence after it. Frequencies sit at 17-18.8 kHz, above what most adults hear,
   but still inside what phone speakers and laptop microphones handle at 44.1 or 48 kHz.

   Works in the browser (window.KnockTone) and in Node for tests (module.exports). Keep SYMBOLS and CODE_LENGTH
   in step with app/core/door.py. */
(function (root) {
  'use strict';

  var SYMBOLS = 8, CODE_LENGTH = 4;
  var BASE_HZ = 17000, STEP_HZ = 200, START_HZ = 18800;
  var NOISE_HZ = [16300, 16600, 19300];     // reference points between and around the tones
  var TONE_MS = 120, GAP_MS = 80, RAMP_MS = 12;
  var MIN_SNR_DB = 12;        // a tone must stand this far above the noise reference...
  var MIN_LEAD_DB = 6;        // ...and this far above the next strongest tone
  var MIN_RUN = 2;            // frames in a row before a tone counts (rejects clicks)
  var TIMEOUT_MS = 700;
  var END_QUIET = 2;          // quiet blocks in a row that end a tone (the gap is about 4 blocks)       // after START, give up if the next symbol doesn't come

  function symbolHz(k) { return BASE_HZ + k * STEP_HZ; }
  var TONE_HZ = [];           // index SYMBOLS is the START tone
  for (var k = 0; k < SYMBOLS; k++) TONE_HZ.push(symbolHz(k));
  TONE_HZ.push(START_HZ);

  function sequenceMs() { return (CODE_LENGTH + 1) * (TONE_MS + GAP_MS); }

  // ---- sending: schedule one code on an AudioContext, starting at `when` (ctx seconds). Returns the end time.
  // `out` is the node to play into (default the speakers); disconnect it to cut tones already scheduled.
  function play(ctx, code, when, volume, out) {
    var t = Math.max(when || 0, ctx.currentTime + 0.05);
    var level = volume === undefined ? 0.5 : volume;
    var freqs = [START_HZ].concat(code.map(symbolHz));
    for (var i = 0; i < freqs.length; i++) {
      var osc = ctx.createOscillator(), gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = freqs[i];
      // Smooth edges: a hard start or stop would click, and clicks are audible.
      gain.gain.setValueAtTime(0, t);
      gain.gain.linearRampToValueAtTime(level, t + RAMP_MS / 1000);
      gain.gain.setValueAtTime(level, t + (TONE_MS - RAMP_MS) / 1000);
      gain.gain.linearRampToValueAtTime(0, t + TONE_MS / 1000);
      osc.connect(gain);
      gain.connect(out || ctx.destination);
      osc.start(t);
      osc.stop(t + TONE_MS / 1000 + 0.01);
      t += (TONE_MS + GAP_MS) / 1000;
    }
    return t;
  }

  // ---- hearing: Goertzel power at one frequency over a block of samples, in dB.
  function powerDb(samples, rate, hz) {
    var n = samples.length, w = 2 * Math.PI * hz / rate, c = 2 * Math.cos(w);
    var s1 = 0, s2 = 0;
    for (var i = 0; i < n; i++) {
      // Hann window keeps a loud tone from leaking into its neighbours 200 Hz away.
      var x = samples[i] * (0.5 - 0.5 * Math.cos(2 * Math.PI * i / (n - 1)));
      var s0 = x + c * s1 - s2;
      s2 = s1; s1 = s0;
    }
    var p = (s1 * s1 + s2 * s2 - c * s1 * s2) / (n * n);
    return 10 * Math.log10(p + 1e-20);
  }

  /** What one block of microphone samples holds: the strongest tone (0..SYMBOLS-1, SYMBOLS for START)
      or -1 for none, plus levels for a meter. */
  function analyse(samples, rate) {
    var levels = TONE_HZ.map(function (hz) { return powerDb(samples, rate, hz); });
    var noise = NOISE_HZ.map(function (hz) { return powerDb(samples, rate, hz); });
    noise.sort(function (a, b) { return a - b; });
    var floor = noise[1];                       // the median: one loud reference point can't fool it
    var best = -1, top = -Infinity, second = -Infinity;
    for (var i = 0; i < levels.length; i++) {
      if (levels[i] > top) { second = top; top = levels[i]; best = i; }
      else if (levels[i] > second) second = levels[i];
    }
    var snr = top - floor;
    var symbol = (snr >= MIN_SNR_DB && top - second >= MIN_LEAD_DB) ? best : -1;
    return { symbol: symbol, snr: snr };
  }

  /** Turns a stream of per-block symbols into codes. push(symbol, nowMs) returns a code array when one
      completes, otherwise null. */
  function Decoder() {
    this.reset();
    this.current = -1; this.run = 0; this.counted = false; this.quiet = 0;
  }
  Decoder.prototype.reset = function () { this.code = null; this.lastAt = 0; };
  Decoder.prototype.push = function (symbol, now) {
    if (this.code && now - this.lastAt > TIMEOUT_MS) this.reset();
    if (symbol < 0) {
      // One quiet block inside a tone is a dropout, not the gap after it: only END_QUIET in a row end a tone.
      // Otherwise a fading tone would count twice and turn 3-1-7-0 into a wrong code.
      if (++this.quiet >= END_QUIET) { this.current = -1; this.run = 0; this.counted = false; }
      return null;
    }
    this.quiet = 0;
    if (symbol !== this.current) { this.current = symbol; this.run = 0; this.counted = false; }
    this.run++;
    if (this.counted || this.run < MIN_RUN) return null;
    this.counted = true;                        // one tone counts once, however many blocks it spans
    if (symbol === SYMBOLS) { this.code = []; this.lastAt = now; return null; }
    if (!this.code) return null;                // a symbol with no START before it
    this.code.push(symbol);
    this.lastAt = now;
    if (this.code.length < CODE_LENGTH) return null;
    var done = this.code;
    this.reset();
    return done;
  };

  var api = { SYMBOLS: SYMBOLS, CODE_LENGTH: CODE_LENGTH, TONE_HZ: TONE_HZ, TONE_MS: TONE_MS, GAP_MS: GAP_MS,
              sequenceMs: sequenceMs, play: play, analyse: analyse, powerDb: powerDb, Decoder: Decoder };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.KnockTone = api;
})(this);
