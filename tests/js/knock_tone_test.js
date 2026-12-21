// Run: node tests/js/knock_tone_test.js  (pytest runs it through tests/test_knock_tone.py)
'use strict';
const assert = require('assert');
const KT = require('../../web/knock-tone.js');

// A deterministic noise source, so a failure can be repeated.
function rng(seed) { return () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296) * 2 - 1; }

/** Microphone samples for a room: music in the low range, broadband hiss, and the knock tones from a phone. */
function room(rate, codes, opts) {
  const o = Object.assign({ toneAmp: 0.01, hiss: 0.02, music: 0.3, lead: 0.3, seed: 7, drop: -1, jitterMs: 0 }, opts);
  const per = (KT.TONE_MS + KT.GAP_MS) / 1000;
  const total = o.lead + codes.length * (KT.sequenceMs() / 1000 + 0.4) + 0.5;
  const out = new Float32Array(Math.ceil(total * rate));
  const r = rng(o.seed);
  for (let i = 0; i < out.length; i++) {
    const t = i / rate;
    out[i] = o.hiss * r() + o.music * (Math.sin(2 * Math.PI * 220 * t) + 0.5 * Math.sin(2 * Math.PI * 3300 * t)) / 1.5;
  }
  let start = o.lead;
  for (const code of codes) {
    const freqs = [KT.TONE_HZ[KT.SYMBOLS]].concat(code.map(k => KT.TONE_HZ[k]));
    freqs.forEach((hz, j) => {
      if (j === o.drop) return;
      const t0 = start + j * per + (j ? o.jitterMs / 1000 * (j % 2 ? 1 : -1) : 0);
      const a = Math.floor(t0 * rate), n = Math.floor(KT.TONE_MS / 1000 * rate), ramp = Math.floor(0.012 * rate);
      for (let i = 0; i < n; i++) {
        const env = Math.min(1, i / ramp, (n - i) / ramp);
        out[a + i] += o.toneAmp * env * Math.sin(2 * Math.PI * hz * i / rate);
      }
    });
    start += KT.sequenceMs() / 1000 + 0.4;
  }
  return out;
}

/** Feed the samples through analyse + Decoder the way the control page does: 1024-sample blocks every 20 ms. */
function hear(samples, rate) {
  const dec = new KT.Decoder(), found = [], hop = Math.round(rate * 0.02), block = 1024;
  for (let i = 0; i + block <= samples.length; i += hop) {
    const res = KT.analyse(samples.subarray(i, i + block), rate);
    const code = dec.push(res.symbol, i / rate * 1000);
    if (code) found.push(code.join(''));
  }
  return found;
}

const cases = [];
function test(name, fn) { cases.push([name, fn]); }

test('hears a code at 48 kHz over music and hiss', () => {
  assert.deepStrictEqual(hear(room(48000, [[3, 1, 7, 0]]), 48000), ['3170']);
});
test('hears a code at 44.1 kHz', () => {
  assert.deepStrictEqual(hear(room(44100, [[0, 5, 2, 6]]), 44100), ['0526']);
});
test('hears two guests one after the other', () => {
  assert.deepStrictEqual(hear(room(48000, [[1, 2, 3, 4], [7, 6, 5, 4]]), 48000), ['1234', '7654']);
});
test('tolerates 25 ms of timing wobble', () => {
  assert.deepStrictEqual(hear(room(48000, [[2, 4, 6, 1]], { jitterMs: 25 }), 48000), ['2461']);
});
test('a missing START tone gives nothing', () => {
  assert.deepStrictEqual(hear(room(48000, [[3, 1, 7, 0]], { drop: 0 }), 48000), []);
});
test('a missing symbol never yields a wrong code', () => {
  for (let drop = 1; drop <= 4; drop++) {
    const got = hear(room(48000, [[3, 1, 7, 0]], { drop }), 48000);
    assert.ok(got.every(c => c === '3170'), `drop ${drop} gave ${got}`);
  }
});
test('music and hiss alone give nothing', () => {
  assert.deepStrictEqual(hear(room(48000, [], { lead: 3 }), 48000), []);
});
test('a quiet phone further away is still heard', () => {
  assert.deepStrictEqual(hear(room(48000, [[5, 0, 3, 6]], { toneAmp: 0.006 }), 48000), ['5036']);
});
test('a phone too quiet to hear never gives a wrong code', () => {
  for (const amp of [0.001, 0.002, 0.003, 0.004, 0.005]) {
    for (let seed = 1; seed <= 20; seed++) {
      const got = hear(room(48000, [[5, 0, 3, 6]], { toneAmp: amp, seed }), 48000);
      assert.ok(got.every(c => c === '5036'), `amp ${amp} seed ${seed} gave ${got}`);
    }
  }
});

let failed = 0;
for (const [name, fn] of cases) {
  try { fn(); console.log('ok   ' + name); }
  catch (e) { failed++; console.log('FAIL ' + name + ': ' + e.message); }
}
process.exit(failed ? 1 : 0);
