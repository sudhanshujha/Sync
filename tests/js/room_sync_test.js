// Run: node tests/js/room_sync_test.js  (pytest runs it through tests/test_room_sync.py)
'use strict';
const assert = require('assert');
const RS = require('../../web/room-sync.js');

function rng(seed) { return () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296) * 2 - 1; }

/** A microphone recording: music, hiss, and chirps at the given times (s) with amplitudes, plus optional echoes. */
function room(rate, seconds, chirps, opts) {
  const o = Object.assign({ hiss: 0.02, music: 0.3, seed: 3, echo: 0 }, opts);
  const out = new Float32Array(Math.ceil(seconds * rate)), r = rng(o.seed), tpl = RS.chirp(rate);
  for (let i = 0; i < out.length; i++) {
    const t = i / rate;
    out[i] = o.hiss * r() + o.music * (Math.sin(2 * Math.PI * 196 * t) + 0.6 * Math.sin(2 * Math.PI * 2600 * t + 1)) / 1.6;
  }
  for (const c of chirps) {
    const add = (at, amp) => {
      const a = Math.round(at * rate);
      for (let i = 0; i < tpl.length && a + i < out.length; i++) out[a + i] += amp * tpl[i];
    };
    add(c.at, c.amp);
    if (o.echo) add(c.at + 0.012, c.amp * o.echo);     // a wall reflection 12 ms later
  }
  return out;
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

for (const rate of [48000, 44100]) {
  test(`finds a chirp to within 0.5 ms at ${rate} Hz`, () => {
    const at = 0.4137, s = room(rate, 1.2, [{ at, amp: 0.05 }]);
    const hit = RS.find(s, rate, 0.1 * rate, 0.9 * rate);
    assert(hit, 'not found');
    assert(Math.abs(hit.index / rate - at) * 1000 < 0.5, `off by ${(hit.index / rate - at) * 1000} ms`);
  });
}

test('picks the direct sound, not a louder echo', () => {
  const rate = 48000, at = 0.3, s = room(rate, 1, [{ at, amp: 0.04 }], { echo: 1.3 });
  const hit = RS.find(s, rate, 0, 0.8 * rate);
  assert(hit && Math.abs(hit.index / rate - at) * 1000 < 1, `got ${hit && hit.index / rate}`);
});

test('a quiet chirp under loud music is still found', () => {
  const rate = 48000, at = 0.52, s = room(rate, 1.2, [{ at, amp: 0.012 }], { music: 0.5, hiss: 0.03 });
  const hit = RS.find(s, rate, 0.2 * rate, 1.0 * rate);
  assert(hit && Math.abs(hit.index / rate - at) * 1000 < 1, `got ${hit && hit.index / rate}`);
});

test('nothing is found in music and hiss alone', () => {
  for (let seed = 1; seed <= 20; seed++) {
    const s = room(48000, 1, [], { seed, music: 0.5, hiss: 0.05 });
    assert.strictEqual(RS.find(s, 48000, 0, 0.9 * 48000), null, `false hit with seed ${seed}`);
  }
});

test('plan lines every device up with the latest one', () => {
  const p = RS.plan({ phone: [32, 30, 31], laptop: [10, 11, 9], tv: [180, 182, null] });
  assert.deepStrictEqual(p.adjust, { phone: 150, laptop: 171, tv: 0 });
  assert.deepStrictEqual(p.missed, []);
  assert.strictEqual(p.spreadMs, 171);
});

test('plan skips devices heard fewer than twice, and needs two devices', () => {
  const p = RS.plan({ a: [5, null, null], b: [20, 21, 22], c: [40, 41, 39] });
  assert.deepStrictEqual(p.missed, ['a']);
  assert.deepStrictEqual(p.adjust, { b: 19, c: 0 });
  const one = RS.plan({ a: [5, 6, 7], b: [null, null, null] });
  assert.deepStrictEqual(one.adjust, {});
  assert.deepStrictEqual(one.missed, ['b']);
});

test('plan caps a huge adjustment', () => {
  const p = RS.plan({ near: [0, 0, 0], far: [900, 900, 900] });
  assert.strictEqual(p.adjust.near, RS.MAX_ADJUST_MS);
});

test('a whole round: three devices, each chirping in its slot, recover their offsets', () => {
  const rate = 48000, slot = RS.SLOT_MS / 1000, lead = 0.5;
  const true_ = { a: 0.020, b: 0.145, c: -0.060 };        // how late each device really plays (s)
  const ids = Object.keys(true_), chirps = [];
  for (let r = 0; r < RS.ROUNDS; r++) ids.forEach((id, i) => {
    chirps.push({ at: lead + (r * ids.length + i) * slot + true_[id], amp: 0.03 });
  });
  const s = room(rate, lead + RS.ROUNDS * ids.length * slot + 1, chirps);
  const errors = {};
  for (let r = 0; r < RS.ROUNDS; r++) ids.forEach((id, i) => {
    const due = lead + (r * ids.length + i) * slot;
    const hit = RS.find(s, rate, (due - RS.SEARCH_BEFORE_MS / 1000) * rate, (due + RS.SEARCH_AFTER_MS / 1000) * rate);
    (errors[id] = errors[id] || []).push(hit ? (hit.index / rate - due) * 1000 : null);
  });
  const p = RS.plan(errors);
  assert.ok(Math.abs(p.adjust.a - 125) <= 1, JSON.stringify(p));
  assert.ok(Math.abs(p.adjust.c - 205) <= 1, JSON.stringify(p));
  assert.strictEqual(p.adjust.b, 0);
});

let failed = 0;
for (const [name, fn] of tests) {
  try { fn(); console.log('ok  ', name); } catch (e) { failed++; console.log('FAIL', name, '\n     ', e.message); }
}
if (failed) { console.log(`${failed} failed`); process.exit(1); }
console.log(`all ${tests.length} passed`);
