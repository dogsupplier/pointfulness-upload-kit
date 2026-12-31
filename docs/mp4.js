// Rewrites the MP4 that ffmpeg made: index first, so it can start playing before it has fully
// loaded, and for Dolby Vision one metadata unit (RPU) added to every frame plus the dvvC box.
// Copyright (C) 2026 pointfulness. GPL-3.0 or later, see LICENSE.

const CONTAINERS = new Set(['moov', 'trak', 'mdia', 'minf', 'stbl', 'edts', 'udta']);
const text = (u8, at) => String.fromCharCode(u8[at], u8[at + 1], u8[at + 2], u8[at + 3]);
const view = (u8) => new DataView(u8.buffer, u8.byteOffset, u8.byteLength);

function concat(parts) {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let at = 0;
  for (const p of parts) { out.set(p, at); at += p.length; }
  return out;
}

function box(type, ...body) {
  const size = 8 + body.reduce((n, p) => n + p.length, 0);
  const head = new Uint8Array(8);
  view(head).setUint32(0, size);
  for (let i = 0; i < 4; i++) head[4 + i] = type.charCodeAt(i);
  return concat([head, ...body]);
}

function* boxes(u8, start = 0, end = u8.length) {
  const dv = view(u8);
  for (let at = start; at + 8 <= end;) {
    let size = dv.getUint32(at), head = 8;
    if (size === 1) { size = Number(dv.getBigUint64(at + 8)); head = 16; }
    if (size === 0) size = end - at;
    if (size < head || at + size > end) throw new Error('The encoder wrote a broken MP4.');
    yield { type: text(u8, at + 4), body: u8.subarray(at + head, at + size), at, size };
    at += size;
  }
}

const parse = (u8) => [...boxes(u8)].map(({ type, body }) => (
  CONTAINERS.has(type) ? { type, kids: parse(body) } : { type, body }));
const build = (node) => box(node.type, ...(node.kids ? node.kids.map(build) : [node.body]));
const find = (node, ...path) => path.reduce((n, t) => n?.kids?.find((k) => k.type === t), node);

function u32s(values, ...head) {
  const out = new Uint8Array(4 * (head.length + values.length));
  const dv = view(out);
  [head, values].flat().forEach((v, i) => dv.setUint32(4 * i, v));
  return out;
}

/** Sample sizes, chunk layout and display order of one track. */
function readTrack(trak) {
  const stbl = find(trak, 'mdia', 'minf', 'stbl');
  const table = (type) => stbl.kids.find((k) => k.type === type)?.body;
  const sz = view(table('stsz')), count = sz.getUint32(8), same = sz.getUint32(4);
  const sizes = Array.from({ length: count }, (_, i) => same || sz.getUint32(12 + 4 * i));
  const wide = !table('stco');
  const co = view(table('stco') ?? table('co64'));
  const offsets = Array.from({ length: co.getUint32(4) }, (_, i) => (
    wide ? Number(co.getBigUint64(8 + 8 * i)) : co.getUint32(8 + 4 * i)));
  const sc = view(table('stsc')), runs = sc.getUint32(4);
  const perChunk = [];
  for (let r = 0; r < runs; r++) {
    const last = r + 1 < runs ? sc.getUint32(8 + 12 * (r + 1)) - 1 : offsets.length;
    for (let c = sc.getUint32(8 + 12 * r); c <= last; c++) perChunk.push(sc.getUint32(12 + 12 * r));
  }
  return { stbl, table, sizes, offsets, perChunk, kind: text(find(trak, 'mdia', 'hdlr').body, 8) };
}

/** For each sample in file order, its position in display order (B-frames are stored out of order). */
function displayOrder({ table, sizes }) {
  const expand = (type, signed) => {
    const out = [];
    const b = table(type);
    if (!b) return null;
    const dv = view(b);
    for (let i = 0, n = dv.getUint32(4); i < n; i++) {
      const value = signed ? dv.getInt32(12 + 8 * i) : dv.getUint32(12 + 8 * i);
      for (let k = dv.getUint32(8 + 8 * i); k > 0; k--) out.push(value);
    }
    return out;
  };
  const step = expand('stts'), shift = expand('ctts', true);
  let t = 0;
  const pts = sizes.map((_, i) => { const p = t + (shift ? shift[i] : 0); t += step[i]; return p; });
  const rank = new Array(sizes.length);
  pts.map((p, i) => [p, i]).sort((a, b) => a[0] - b[0]).forEach(([, i], pos) => { rank[i] = pos; });
  return rank;
}

/** Dolby Vision level for a picture size and rate (Dolby's profile and level table). */
export function dolbyLevel(width, height, fps) {
  const rate = width * height * fps;
  const limits = [22118400, 27648000, 49766400, 62208000, 124416000, 199065600, 248832000, 398131200, 497664000];
  const i = limits.findIndex((max) => rate <= max);
  return i < 0 ? 10 : i + 1;
}

/** Adds the profile 8.4 (HLG base layer) configuration to the video's sample description. */
function addDolbyBox(stsd, level) {
  const [entry] = boxes(stsd, 8);
  const config = new Uint8Array(24);
  config.set([1, 0, (8 << 1) | (level >> 5), ((level & 31) << 3) | 0b101, 4 << 4]);
  return concat([stsd.subarray(0, 8), box(entry.type, entry.body, box('dvvC', config))]);
}

/**
 * @param file  the MP4 from ffmpeg
 * @param dolby null, or { level, rpu(displayIndex) -> NAL unit bytes, frames }
 * @returns Blob
 */
export function finishMp4(file, dolby = null) {
  const top = [...boxes(file)];
  const moov = { type: 'moov', kids: parse(top.find((b) => b.type === 'moov').body) };
  const brands = [top.find((b) => b.type === 'ftyp').body];
  if (dolby) brands.push(new TextEncoder().encode('dby1'));
  const ftyp = box('ftyp', ...brands);
  const tracks = moov.kids.filter((k) => k.type === 'trak').map(readTrack);

  // Every chunk of every track in file order, with its samples.
  const chunks = [];
  for (const track of tracks) {
    let s = 0;
    track.offsets.forEach((at, c) => {
      chunks.push({ track, c, at, first: s, count: track.perChunk[c] });
      s += track.perChunk[c];
    });
    if (s !== track.sizes.length) throw new Error('The encoder wrote a broken MP4.');
  }
  chunks.sort((a, b) => a.at - b.at);

  const parts = [];
  let length = 0;
  const push = (bytes) => { parts.push(bytes); length += bytes.length; };
  const video = dolby && tracks.find((t) => t.kind === 'vide');
  const order = video && displayOrder(video);
  if (video && video.sizes.length !== dolby.frames) {
    throw new Error(`Dolby Vision data covers ${dolby.frames} frames, but the video has ${video.sizes.length}.`);
  }
  for (const { track, c, at, first, count } of chunks) {
    let from = at;
    track.offsets[c] = length;                          // inside mdat for now
    for (let s = first; s < first + count; s++) {
      const size = track.sizes[s];
      push(file.subarray(from, from + size));
      from += size;
      if (track === video) {
        const nal = dolby.rpu(order[s]);
        push(concat([u32s([nal.length]), nal]));
        track.sizes[s] = size + 4 + nal.length;
      }
    }
  }

  const layout = (base) => {
    for (const t of tracks) {
      t.stbl.kids = t.stbl.kids.map((k) => {
        if (k.type === 'stco' || k.type === 'co64') return { type: 'stco', body: u32s(t.offsets.map((o) => o + base), 0, t.offsets.length) };
        if (k.type === 'stsz') return { type: 'stsz', body: u32s(t.sizes, 0, 0, t.sizes.length) };
        return k;
      });
    }
    return build(moov);
  };
  if (video) {
    const stsd = video.stbl.kids.find((k) => k.type === 'stsd');
    stsd.body = addDolbyBox(stsd.body, dolby.level);
  }
  const base = ftyp.length + layout(0).length + 8;      // the index has the same size either way
  if (base + length > 0xffffffff) throw new Error('The result is over 4 GB. Use a lower bitrate or a shorter video.');
  const mdat = u32s([length + 8, 0x6d646174]);
  return new Blob([ftyp, layout(base), mdat, ...parts], { type: 'video/mp4' });
}
