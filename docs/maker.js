// The maker, in the browser: the same steps as tiktok_make.py, run by FFmpeg compiled to WebAssembly.
// Copyright (C) 2026 pointfulness. GPL-3.0 or later, see LICENSE.
import { FFmpeg } from './vendor/ffmpeg/index.js';
import { contentLight, findShots, gradeJPlus, hlgToPqCube, naturalCube, naturalNits } from './color.js';
import { dolbyLevel, finishMp4 } from './mp4.js';

// GPL-2.0-or-later, source: https://github.com/ffmpegwasm/ffmpeg.wasm. Pinned by hash.
const CORE = 'https://cdn.jsdelivr.net/npm/@ffmpeg/core-mt@0.13.0/dist/esm/';
const CORE_FILES = {
  js: ['ffmpeg-core.js', 'text/javascript', 'sha384-3f9oBHRQ320FkkmfjdEJdNpVSp1441GkcTrw/wB89sl23S/3CazhBiRY1gyEfcHZ'],
  wasm: ['ffmpeg-core.wasm', 'application/wasm', 'sha384-RGc5oHE4sWnWMPfs3E+rEPwxImRzWLcvwGQ3AAX9FR/P7BXqlSk9KmpZ/Jv+Gwjp'],
};
const MASTER_DISPLAY = 'G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)';
const MAX_SHORT_SIDE = 1080;
const MAX_FPS = 60;
const STALL_MS = 90000;

export const canConvert = () => globalThis.crossOriginIsolated === true && typeof SharedArrayBuffer !== 'undefined';

export class Cancelled extends Error {}

let coreUrls = null;      // blob: URLs, kept so a second conversion doesn't download again
let engine = null;        // the running FFmpeg, or a promise for it
let run = 0;              // goes up on stop(), so work from before it can tell

const CORE_BYTES = 33022746;      // both files, unpacked (the download itself is about 10 MB)
let onDownload = null;            // (fraction) while the core downloads
let downloaded = 0;

async function coreFile([name, type, integrity]) {
  let response;
  try {
    response = await fetch(CORE + name, { integrity });
  } catch {
    throw new Error("Couldn't download the video encoder. Check your connection and try again.");
  }
  if (!response.ok) throw new Error(`Couldn't download the video encoder (error ${response.status}). Try again in a minute.`);
  const parts = [];
  try {
    const reader = response.body.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      parts.push(value);
      downloaded += value.length;
      onDownload?.(Math.min(1, downloaded / CORE_BYTES));
    }
  } catch {
    throw new Error('The download of the video encoder was interrupted. Check your connection and try again.');
  }
  return new Blob(parts, { type });
}

function start(onStatus) {
  onDownload = (x) => onStatus?.('Downloading the encoder (once)', x);
  engine ??= (async () => {
    if (!coreUrls) downloaded = 0;
    coreUrls ??= Promise.all([coreFile(CORE_FILES.js), coreFile(CORE_FILES.wasm)]).then((files) => files.map((f) => URL.createObjectURL(f)));
    let urls;
    try {
      urls = await coreUrls;
    } catch (error) {
      coreUrls = null;
      throw error;
    }
    const ff = new FFmpeg();
    ff.lines = [];
    ff.on('log', ({ message }) => { ff.lines.push(message); if (ff.lines.length > 200) ff.lines.shift(); });
    try {
      await ff.load({ coreURL: urls[0], wasmURL: urls[1] });
    } catch (error) {
      ff.terminate();
      throw new Error(`The video encoder couldn't start, usually because the browser is short on memory. Close other tabs and apps and try again. (${error?.message ?? error})`);
    }
    return ff;
  })();
  const mine = engine;
  mine.catch(() => { if (engine === mine) engine = null; });
  return mine;
}

/** Stops whatever runs and frees the encoder's memory (about 1 GB). */
export function stop() {
  run += 1;
  const old = engine;
  engine = null;
  old?.then((ff) => ff.terminate(), () => {});
}

async function exec(ff, args, onProgress) {
  let last = Date.now(), timer;
  const tick = ({ time }) => { last = Date.now(); onProgress?.(time / 1e6); };
  const noise = () => { last = Date.now(); };
  ff.on('progress', tick);
  ff.on('log', noise);
  ff.lines.length = 0;
  try {
    const code = await Promise.race([
      ff.exec(['-hide_banner', '-loglevel', 'error', '-y', ...args]),
      new Promise((_, reject) => {
        timer = setInterval(() => {
          if (Date.now() - last > STALL_MS) reject(new Error('The encoder stopped responding. Reload the page and try a shorter clip.'));
        }, 5000);
      }),
    ]);
    if (code !== 0) {
      const why = ff.lines.filter((l) => l.trim() && l !== 'Aborted()').slice(-2).join(' ');
      throw new Error(/memory|alloc/i.test(why)
        ? 'The browser ran out of memory. Try a shorter clip or a lower bitrate, and close other tabs.'
        : `The encoder failed. ${why}`);
    }
  } finally {
    clearInterval(timer);
    ff.off('progress', tick);
    ff.off('log', noise);
  }
}

async function withFile(ff, file, work) {
  const name = `in${(/\.[a-z0-9]{1,5}$/i.exec(file.name ?? '') ?? ['.mp4'])[0].toLowerCase()}`;
  await ff.createDir('/src').catch(() => {});
  await ff.mount('WORKERFS', { files: [new File([file], name)] }, '/src');   // read from disk, not copied into memory
  try {
    return await work(`/src/${name}`);
  } finally {
    await ff.unmount('/src').catch(() => {});
  }
}

async function readInfo(ff, path) {
  await ff.ffprobe(['-v', 'error', '-print_format', 'json', '-show_streams', '-show_format', '-o', 'info.json', path]);
  let info = {};
  try {
    info = JSON.parse(await ff.readFile('info.json', 'utf8'));
  } catch { /* handled below: no streams */ }
  const v = info.streams?.find((s) => s.codec_type === 'video' && !s.disposition?.attached_pic);
  if (!v) throw new Error("This file has no video that can be read here. Export it again as MP4 or MOV.");
  const rate = (s) => { const [n, d] = (s ?? '0/1').split('/').map(Number); return d ? n / d : 0; };
  const turned = Math.abs(v.side_data_list?.find((d) => d.rotation !== undefined)?.rotation ?? 0) % 180 === 90;
  const dolby = v.side_data_list?.some((d) => /DOVI/.test(d.side_data_type ?? '')) ?? false;
  return {
    width: turned ? v.height : v.width,
    height: turned ? v.width : v.height,
    fps: rate(v.avg_frame_rate) || rate(v.r_frame_rate),
    duration: Number(info.format?.duration) || 0,
    mbps: (Number(info.format?.bit_rate) || 0) / 1e6,
    codec: v.codec_name,
    tenBit: /10|12/.test(v.pix_fmt ?? ''),
    transfer: v.color_transfer,
    matrix: v.color_space,
    dolby,
    hdr: dolby ? 'Dolby Vision' : { smpte2084: 'HDR10', 'arib-std-b67': 'HLG' }[v.color_transfer] ?? null,
    audio: info.streams.some((s) => s.codec_type === 'audio'),
  };
}

export async function inspect(file, onStatus) {
  const mine = run;
  try {
    const ff = await start(onStatus);
    return await withFile(ff, file, (path) => readInfo(ff, path));
  } catch (error) {
    if (mine !== run) throw new Cancelled();
    throw error;
  }
}

export function outputSize({ width, height }) {
  const even = (x) => 2 * Math.round(x / 2);
  const short = Math.min(width, height);
  const k = Math.min(1, MAX_SHORT_SIDE / short);
  return [even(width * k), even(height * k)];
}

export const outputFps = ({ fps }) => Math.min(MAX_FPS, Math.round(fps) || 30);

function look(o) {
  if (o.look === 'natural') return 'format=gbrp16le,lut3d=file=natural.cube:interp=tetrahedral';
  return gradeJPlus() + (o.route === 'hdr10' ? ',format=gbrp16le,lut3d=file=hlg_to_pq.cube:interp=tetrahedral' : '');
}

const matrixIn = (info) => (['smpte170m', 'bt470bg'].includes(info.matrix) ? 'bt601' : 'bt709');

function videoFilter(o, info) {
  const [w, h] = outputSize(info);
  const chain = [
    `scale=${w}:${h}:flags=lanczos:in_color_matrix=${matrixIn(info)}:out_color_matrix=bt709`,
    `fps=${o.fps}`, 'setsar=1',
  ];
  if (o.route === 'sdr') {
    chain.push('scale=out_range=tv', 'format=yuv420p', 'setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv');
    return `[0:v:0]${chain.join(',')}[v]`;
  }
  const trc = o.route === 'hdr10' ? 'smpte2084' : 'arib-std-b67';
  chain.push(look(o), 'scale=out_color_matrix=bt2020:out_range=tv', 'format=yuv420p10le',
    `setparams=color_primaries=bt2020:color_trc=${trc}:colorspace=bt2020nc:range=tv`);
  if (o.route !== 'hdr') return `[0:v:0]${chain.join(',')}[v]`;
  return `[0:v:0]${chain.join(',')},split[v][m];`
    + '[m]scale=135:240:flags=area,signalstats,metadata=mode=print:file=stats.txt,nullsink';
}

function encoder(o) {
  const k = o.mbps * 1000, gop = o.fps * 2;
  if (o.route === 'sdr') {
    return ['-c:v', 'libx264', '-preset', 'veryfast', '-profile:v', 'high', '-b:v', `${k}k`, '-maxrate', `${k * 1.25}k`,
      '-bufsize', `${k * 2}k`, '-g', `${gop}`, '-keyint_min', `${gop}`, '-pix_fmt', 'yuv420p',
      '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv'];
  }
  const trc = o.route === 'hdr10' ? 'smpte2084' : 'arib-std-b67';
  const pools = Math.min(4, Math.max(1, navigator.hardwareConcurrency || 4));
  const x265 = [`bitrate=${k}`, `vbv-maxrate=${k * 1.2}`, `vbv-bufsize=${k * 1.2}`, `keyint=${gop}`, `min-keyint=${gop}`,
    'colorprim=bt2020', `transfer=${trc}`, 'colormatrix=bt2020nc', 'range=limited', 'repeat-headers=1',
    // explicit and small: the core has 64 threads in all, and the encode locks up if it runs out
    `pools=${pools}`, 'frame-threads=1', 'log-level=error'];
  if (o.route === 'hdr10') x265.push('hdr10=1', 'hdr10-opt=1', `master-display=${MASTER_DISPLAY}`, `max-cll=${o.light.join(',')}`);
  return ['-c:v', 'libx265', '-preset', 'ultrafast', '-profile:v', 'main10', '-pix_fmt', 'yuv420p10le', '-x265-params', x265.join(':'),
    '-color_primaries', 'bt2020', '-color_trc', trc, '-colorspace', 'bt2020nc', '-color_range', 'tv', '-tag:v', 'hvc1'];
}

function readStats(txt) {
  const frames = [];
  for (const line of txt.split('\n')) {
    if (line.startsWith('frame:')) frames.push({});
    const m = /signalstats\.(YMIN|YAVG|YMAX|YDIF)=([\d.]+)/.exec(line);
    if (m) frames[frames.length - 1][{ YMIN: 'min', YAVG: 'avg', YMAX: 'max', YDIF: 'dif' }[m[1]]] = Number(m[2]);
  }
  return frames;
}

let dolbyModule = null;
async function dolbyVision(frames, [width, height], fps) {
  dolbyModule ??= fetch(new URL('./vendor/dolby-vision.wasm', import.meta.url))
    .then((r) => r.arrayBuffer()).then((b) => WebAssembly.instantiate(b, {}));
  const { instance: { exports: dv } } = await dolbyModule;
  const make = (s, first) => {
    const n = dv.rpu(s.min, s.max, s.avg, first);
    if (!n) throw new Error('Making the Dolby Vision data failed.');
    return new Uint8Array(dv.memory.buffer, dv.out_ptr(), n).slice();
  };
  const units = [];                 // one per frame, in display order; frames of a shot share theirs
  for (const s of findShots(frames)) {
    const rest = make(s, 0);
    units.push(make(s, 1));
    for (let i = 1; i < s.length; i++) units.push(rest);
  }
  return { level: dolbyLevel(width, height, fps), frames: units.length, rpu: (i) => units[i] };
}

/** What's wrong with the finished file, if anything. */
function problems(route, info) {
  const out = [];
  const want = { sdr: 'bt709', hdr: 'arib-std-b67', hdr10: 'smpte2084' }[route];
  if (info.transfer !== want) out.push(`its color tag is ${info.transfer ?? 'missing'}, not ${want}`);
  if (route !== 'sdr' && !info.tenBit) out.push("it isn't 10-bit");
  if ((route === 'hdr') !== info.dolby) out.push(info.dolby ? 'it has Dolby Vision data it should not have' : 'the Dolby Vision data is missing');
  return out;
}

/**
 * @param o { route: 'hdr' | 'hdr10' | 'sdr', look: 'jplus' | 'natural', level: 0-100, mbps }
 * @param onStatus (text, fraction or null)
 */
export async function convert(file, info, options, onStatus) {
  const mine = run;
  const o = { ...options, fps: outputFps(info) };
  try {
    onStatus('Starting the encoder', null);
    const ff = await start(onStatus);
    if (o.route !== 'sdr') {
      if (o.look === 'natural') await ff.writeFile('natural.cube', naturalCube(naturalNits(o.level), o.route === 'hdr10'));
      else if (o.route === 'hdr10') await ff.writeFile('hlg_to_pq.cube', hlgToPqCube());
    }
    const part = (time) => (info.duration ? Math.min(1, Math.max(0, time / info.duration)) : null);
    const done = await withFile(ff, file, async (path) => {
      if (o.route === 'hdr10') {
        const size = 128;
        await exec(ff, ['-i', path, '-filter_complex',
          `[0:v:0]fps=5,scale=${size}:${size}:flags=area:in_color_matrix=${matrixIn(info)}:out_color_matrix=bt709,${look(o)},format=gbrp16le[v]`,
          '-map', '[v]', '-f', 'rawvideo', 'light.raw'], (t) => onStatus('Measuring brightness', part(t)));
        o.light = contentLight(await ff.readFile('light.raw'), size);
        await ff.deleteFile('light.raw');
      }
      onStatus('Converting', 0);
      await exec(ff, ['-i', path, '-filter_complex', videoFilter(o, info), '-map', '[v]', '-map', '0:a:0?', ...encoder(o),
        '-c:a', 'aac', '-b:a', '320k', '-ar', '48000', '-map_metadata', '-1', '-f', 'mp4', 'out.mp4'],
      (t) => onStatus('Converting', part(t)));
      onStatus('Finishing', null);
      const bytes = await ff.readFile('out.mp4');
      await ff.deleteFile('out.mp4');
      if (o.route !== 'hdr') return finishMp4(bytes);
      return finishMp4(bytes, await dolbyVision(readStats(await ff.readFile('stats.txt', 'utf8')), outputSize(info), o.fps));
    });
    const base = (file.name ?? 'video').replace(/\.[^.]+$/, '');
    const result = new File([done], `${base} [${{ sdr: 'SDR', hdr: 'HDR', hdr10: 'HDR10' }[o.route]}].mp4`, { type: 'video/mp4' });
    const check = await withFile(ff, result, (path) => readInfo(ff, path));
    const wrong = problems(o.route, check);
    if (wrong.length) throw new Error(`The finished file didn't pass its check: ${wrong.join('; ')}.`);
    return { file: result, info: check };
  } catch (error) {
    if (mine !== run) throw new Cancelled();
    throw error;
  } finally {
    if (mine === run) stop();
  }
}
