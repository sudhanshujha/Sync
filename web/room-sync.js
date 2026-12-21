/* Room sync: line every listening device up by ear, so nobody has to drag a delay slider.

   The host's control page asks the PC to run a sync. The PC tells each listening device to play a short chirp
   at chosen moments on the shared clock, one device at a time. Each device schedules its chirp exactly the way
   it schedules music, so the chirp comes out of its speaker as late or early as its music does. The PC's
   microphone records the room and this file finds when each chirp actually arrived. The device heard latest
   sets the pace: every other device is told to wait the difference, so they all land together.

   Only differences between devices matter: the microphone's own delay and the host page's clock are the same
   for every chirp, so they cancel out.

   Works in the browser (window.RoomSync) and in Node for tests (module.exports). Keep SLOT_MS and ROUNDS in step
   with app/services/audio/sync.py. */
(function (root) {
  'use strict';

  var CHIRP_MS = 50, F0_HZ = 1500, F1_HZ = 6000;   // a quick upward sweep: short "tik", easy to time exactly
  var SLOT_MS = 700;          // each chirp gets its own slot, wider than any device's error
  var ROUNDS = 3;             // every device chirps this many times; the median is used
  var SEARCH_BEFORE_MS = 250, SEARCH_AFTER_MS = 450;   // where in its slot a chirp may land
  var MIN_SCORE = 8;          // how far a match must stand above the background to count as heard
  var EARLIEST_SHARE = 0.6;   // take the first peak this close to the best: the direct sound, not an echo
  var MAX_ADJUST_MS = 300;

  var cache = {};
  function chirp(rate) {
    if (cache[rate]) return cache[rate];
    var n = Math.round(CHIRP_MS / 1000 * rate), out = new Float32Array(n), dur = n / rate;
    var k = (F1_HZ - F0_HZ) / dur;
    for (var i = 0; i < n; i++) {
      var t = i / rate;
      out[i] = Math.sin(2 * Math.PI * (F0_HZ * t + k * t * t / 2)) * (0.5 - 0.5 * Math.cos(2 * Math.PI * i / (n - 1)));
    }
    return (cache[rate] = out);
  }

  // ---- sending: play one chirp on an AudioContext at `when` (ctx seconds).
  function play(ctx, when, volume) {
    var wave = chirp(ctx.sampleRate);
    var buf = ctx.createBuffer(1, wave.length, ctx.sampleRate);
    buf.getChannelData(0).set(wave);
    var src = ctx.createBufferSource(), gain = ctx.createGain();
    src.buffer = buf;
    gain.gain.value = volume === undefined ? 0.5 : volume;
    src.connect(gain);
    gain.connect(ctx.destination);
    src.start(Math.max(when, ctx.currentTime));
    return src;
  }

  // ---- hearing: in-place radix-2 FFT (re, im of length 2^k). inverse=true for the inverse, unscaled.
  function fft(re, im, inverse) {
    var n = re.length, i, j, k, len;
    for (i = 1, j = 0; i < n; i++) {
      var bit = n >> 1;
      for (; j & bit; bit >>= 1) j ^= bit;
      j ^= bit;
      if (i < j) { var tr = re[i]; re[i] = re[j]; re[j] = tr; var ti = im[i]; im[i] = im[j]; im[j] = ti; }
    }
    for (len = 2; len <= n; len <<= 1) {
      var ang = 2 * Math.PI / len * (inverse ? 1 : -1), wr = Math.cos(ang), wi = Math.sin(ang);
      for (i = 0; i < n; i += len) {
        var cr = 1, ci = 0;
        for (k = 0; k < len / 2; k++) {
          var a = i + k, b = a + len / 2;
          var xr = re[b] * cr - im[b] * ci, xi = re[b] * ci + im[b] * cr;
          re[b] = re[a] - xr; im[b] = im[a] - xi;
          re[a] += xr; im[a] += xi;
          var nr = cr * wr - ci * wi; ci = cr * wi + ci * wr; cr = nr;
        }
      }
    }
  }

  /** Find the chirp in samples[from .. to + chirp length). Returns {index, score} (index = first sample of the
      chirp) or null when nothing matches well enough. */
  function find(samples, rate, from, to) {
    var tpl = chirp(rate), m = tpl.length;
    from = Math.max(0, Math.floor(from));
    to = Math.min(samples.length - m, Math.floor(to));
    if (to <= from) return null;
    var span = to - from + m, size = 1;
    while (size < span + m) size <<= 1;
    var ar = new Float64Array(size), ai = new Float64Array(size), br = new Float64Array(size), bi = new Float64Array(size);
    for (var i = 0; i < span; i++) ar[i] = samples[from + i];
    for (i = 0; i < m; i++) br[i] = tpl[i];
    fft(ar, ai, false);
    fft(br, bi, false);
    // a * conj(b) is the cross-correlation. Keeping only its phase, inside the chirp's band (GCC-PHAT), makes
    // the peak sharp and stops loud music in the same band from swamping it.
    var lo = Math.floor(F0_HZ / rate * size), hi = Math.ceil(F1_HZ / rate * size);
    for (i = 0; i < size; i++) {
      var bin = i <= size / 2 ? i : size - i;
      if (bin < lo || bin > hi) { ar[i] = 0; ai[i] = 0; continue; }
      var r = ar[i] * br[i] + ai[i] * bi[i], im = ai[i] * br[i] - ar[i] * bi[i];
      var mag = Math.sqrt(r * r + im * im) + 1e-12;
      ar[i] = r / mag; ai[i] = im / mag;
    }
    fft(ar, ai, true);

    // Score = how far each lag's match stands above the typical (RMS) match across the search range.
    var count = to - from + 1, scores = new Float64Array(count), best = 0, sq = 0;
    for (var lag = 0; lag < count; lag++) { scores[lag] = Math.max(0, ar[lag]); sq += ar[lag] * ar[lag]; }
    var rms = Math.sqrt(sq / count) + 1e-12;
    for (lag = 0; lag < count; lag++) { scores[lag] /= rms; if (scores[lag] > best) best = scores[lag]; }
    if (best < MIN_SCORE) return null;
    var limit = best * EARLIEST_SHARE;
    for (lag = 0; lag < count; lag++) {
      if (scores[lag] < limit) continue;
      while (lag + 1 < count && scores[lag + 1] > scores[lag]) lag++;   // climb to this peak's top
      return { index: from + lag, score: scores[lag] };
    }
    return null;
  }

  function median(values) {
    var v = values.slice().sort(function (a, b) { return a - b; }), mid = v.length >> 1;
    return v.length % 2 ? v[mid] : (v[mid - 1] + v[mid]) / 2;
  }

  /** errors: {id: [ms each chirp was heard after it was due, or null if not heard]}. A device needs at least
      two of its chirps heard. Returns {adjust: {id: ms to add to its sync}, missed: [ids], spreadMs}. Every device
      is moved to match the latest one, so no device has to play earlier than it already can. */
  function plan(errors) {
    var heard = {}, missed = [], ids = Object.keys(errors);
    ids.forEach(function (id) {
      var got = (errors[id] || []).filter(function (x) { return typeof x === 'number' && isFinite(x); });
      if (got.length >= Math.min(2, ROUNDS)) heard[id] = median(got);
      else missed.push(id);
    });
    var found = Object.keys(heard), adjust = {};
    if (found.length < 2) return { adjust: adjust, missed: missed, spreadMs: 0 };
    var latest = Math.max.apply(null, found.map(function (id) { return heard[id]; }));
    var earliest = Math.min.apply(null, found.map(function (id) { return heard[id]; }));
    found.forEach(function (id) {
      adjust[id] = Math.round(Math.min(MAX_ADJUST_MS, latest - heard[id]));
    });
    return { adjust: adjust, missed: missed, spreadMs: Math.round(latest - earliest) };
  }

  var api = {
    CHIRP_MS: CHIRP_MS, SLOT_MS: SLOT_MS, ROUNDS: ROUNDS, MIN_SCORE: MIN_SCORE, MAX_ADJUST_MS: MAX_ADJUST_MS,
    SEARCH_BEFORE_MS: SEARCH_BEFORE_MS, SEARCH_AFTER_MS: SEARCH_AFTER_MS,
    chirp: chirp, play: play, find: find, plan: plan, median: median
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.RoomSync = api;
})(this);
