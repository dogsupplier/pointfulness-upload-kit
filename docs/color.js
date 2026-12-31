// The kit's color math, ported from tiktok_make.py. Keep the two in step.
// Copyright (C) 2026 pointfulness. GPL-3.0 or later, see LICENSE.

const PQ = { m1: 0.1593017578125, m2: 78.84375, c1: 0.8359375, c2: 18.8515625, c3: 18.6875 };
const HLG = { a: 0.17883277, b: 0.28466892, c: 0.55991073 };
const BT709_TO_2020 = [[0.627404, 0.329283, 0.043313], [0.069097, 0.919540, 0.011362], [0.016391, 0.088013, 0.895595]];
const LUMA_2020 = [0.2627, 0.6780, 0.0593];
const CRUSH = 0.01;

export function pqEncode(nits) {
  const y = (Math.max(nits, 0) / 10000) ** PQ.m1;
  return ((PQ.c1 + PQ.c2 * y) / (1 + PQ.c3 * y)) ** PQ.m2;
}

export function pqDecode(e) {
  const p = Math.max(e, 0) ** (1 / PQ.m2);
  return 10000 * (Math.max(p - PQ.c1, 0) / (PQ.c2 - PQ.c3 * p)) ** (1 / PQ.m1);
}

export function hlgInverse(e) {
  return e <= 0.5 ? (e * e) / 3 : (Math.exp((e - HLG.c) / HLG.a) + HLG.b) / 12;
}

function hlgEncode(e) {
  return e <= 1 / 12 ? Math.sqrt(3 * e) : HLG.a * Math.log(12 * e - HLG.b) + HLG.c;
}

/** Natural look, 0-100 -> how bright SDR white gets. */
export const naturalNits = (level) => 100 + 9 * level;

function cube(fn, n = 65) {
  const rows = [`LUT_3D_SIZE ${n}`];
  for (let b = 0; b < n; b++) for (let g = 0; g < n; g++) for (let r = 0; r < n; r++) {
    rows.push(fn(r, g, b).map((v) => v.toFixed(6)).join(' '));
  }
  return `${rows.join('\n')}\n`;
}

/** BT.709 SDR -> BT.2020 HDR with nothing graded, SDR white at `white` nits. */
export function naturalCube(white, pq, n = 65) {
  const lin = Array.from({ length: n }, (_, i) => (i / (n - 1)) ** 2.4);
  return cube((r, g, b) => {
    const nits = BT709_TO_2020.map((m) => white * (m[0] * lin[r] + m[1] * lin[g] + m[2] * lin[b]));
    if (pq) return nits.map(pqEncode);
    const y = nits.reduce((s, v, i) => s + v * LUMA_2020[i], 0) / 1000;
    const k = y > 0 ? y ** (1 / 1.2 - 1) / 1000 : 0;
    return nits.map((v) => hlgEncode(Math.min(k * v, 1)));
  }, n);
}

/** BT.2100 HLG -> PQ for a 1000-nit display. */
export function hlgToPqCube(n = 65) {
  const lin = Array.from({ length: n }, (_, i) => hlgInverse(i / (n - 1)));
  return cube((r, g, b) => {
    const rgb = [lin[r], lin[g], lin[b]];
    const y = rgb.reduce((s, v, i) => s + v * LUMA_2020[i], 0);
    const k = y > 0 ? 1000 * y ** 0.2 : 0;
    return rgb.map((v) => pqEncode(k * v));
  }, n);
}

/** Grade J+ as ffmpeg filters: gain 2.2, a soft shoulder above 65%, saturation 1.15. Gives HLG RGB. */
export function gradeJPlus() {
  const gain = 2.2, ko = 0.65, ki = ko / gain;
  const d = 1 - Math.exp((-gain * (1 - ki)) / (1 - ko));
  const lifted = `if(lte(val,${(ki * 1023).toFixed(3)}),val*${gain},`
    + `1023*(${ko}+${(1 - ko).toFixed(4)}*(1-exp(-${gain}*(val/1023-${ki.toFixed(5)})/${(1 - ko).toFixed(4)}))/${d.toFixed(6)}))`;
  const v = `clip((${lifted}-${(CRUSH * 1023).toFixed(2)})/${1 - CRUSH},0,1023)`;
  return `eq=saturation=1.15,format=gbrp10le,lutrgb=r='${v}':g='${v}':b='${v}'`;
}

/** 10-bit limited-range HLG luma code -> 12-bit PQ code (1000-nit display). */
export function hlgCodeToPq12(code) {
  const e = Math.min(Math.max((code - 64) / 876, 0), 1);
  return Math.round(pqEncode(1000 * hlgInverse(e) ** 1.2) * 4095);
}

const SHOT_DIFF = 72, SHOT_MIN = 12, SHOT_MAX = 240;

/** Per-frame luma stats ({min, avg, max, dif}, display order) -> shots with Dolby Vision levels. */
export function findShots(frames) {
  const cuts = [0];
  frames.forEach((f, i) => {
    if (i && f.dif > SHOT_DIFF && i - cuts[cuts.length - 1] >= SHOT_MIN) cuts.push(i);
  });
  cuts.push(frames.length);
  const shots = [];
  for (let c = 0; c + 1 < cuts.length; c++) {
    for (let a = cuts[c]; a < cuts[c + 1]; a += SHOT_MAX) {
      const seg = frames.slice(a, Math.min(cuts[c + 1], a + SHOT_MAX));
      shots.push({
        start: a,
        length: seg.length,
        min: hlgCodeToPq12(seg.reduce((m, f) => Math.min(m, f.min), Infinity)),
        max: hlgCodeToPq12(seg.reduce((m, f) => Math.max(m, f.max), 0)),
        avg: hlgCodeToPq12(seg.reduce((s, f) => s + f.avg, 0) / seg.length),
      });
    }
  }
  return shots;
}

/** MaxCLL / MaxFALL in nits from raw gbrp16le PQ frames of size x size pixels. */
export function contentLight(bytes, size) {
  const plane = size * size;
  const px = new Uint16Array(bytes.buffer, bytes.byteOffset, bytes.byteLength >> 1);
  const nits = Float64Array.from({ length: 4096 }, (_, i) => pqDecode((i * 16) / 65535));
  let maxCll = 0, maxFall = 0;
  for (let f = 0; f + 3 * plane <= px.length; f += 3 * plane) {
    let sum = 0;
    for (let i = f; i < f + plane; i++) {
      const v = nits[Math.max(px[i], px[i + plane], px[i + 2 * plane]) >> 4];
      sum += v;
      if (v > maxCll) maxCll = v;
    }
    maxFall = Math.max(maxFall, sum / plane);
  }
  return [maxCll, maxFall].map((v) => Math.min(1000, Math.ceil(v)));
}
