// The page: picks a file, shows the choices, runs maker.js.
// Copyright (C) 2026 pointfulness. GPL-3.0 or later, see LICENSE.
import { naturalNits } from './color.js';
import { Cancelled, canConvert, convert, inspect, outputFps, outputSize, stop } from './maker.js';

const $ = (id) => document.getElementById(id);
const form = $('controls');
let source = null;       // { file, url, info }
let result = null;       // { file, url }
let wakeLock = null;

// ---- one screen at a time: empty, reading, ready, working, done
function show(state) {
  $('app').dataset.state = state;
  $('pick').hidden = state !== 'empty';
  $('player').hidden = $('filebar').hidden = state === 'empty';
  $('change').hidden = state === 'working' || state === 'reading';
  form.hidden = state !== 'ready';
  $('working').hidden = state !== 'working' && state !== 'reading';
  $('done').hidden = $('compare').hidden = state !== 'done';
}

function fail(error) {
  $('error').hidden = !error;
  $('error').textContent = error ? (error.message ?? String(error)) : '';
  if (error) console.error(error);
}

function progress(text, fraction) {
  if ($('step').textContent !== text) $('step').textContent = text;
  $('percent').textContent = fraction == null ? '' : `${Math.round(fraction * 100)}%`;
  if (fraction == null) $('bar').removeAttribute('value');
  else $('bar').value = fraction;
}

const megabytes = (bytes) => (bytes < 1e7 ? `${(bytes / 1e6).toFixed(1)}\u00a0MB` : `${Math.round(bytes / 1e6)}\u00a0MB`);
const clock = (s) => (s < 60 ? `${s.toFixed(1)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`);
const facts = (i, size) => [`${i.width} x ${i.height}`, `${+i.fps.toFixed(2)} fps`, clock(i.duration), i.hdr ?? 'SDR', megabytes(size)].join(', ');

function play(url) {
  $('nopreview').hidden = true;
  $('video').hidden = false;
  $('video').src = url;
}
function noPreview() {
  if (!$('video').getAttribute('src')) return;
  $('video').pause();
  $('video').hidden = true;
  $('nopreview').textContent = result
    ? "This browser can't play this HDR video. Save it and watch it on your phone."
    : "This browser can't play this file, but it can still convert it.";
  $('nopreview').hidden = false;
}
$('video').addEventListener('error', noPreview);
$('video').addEventListener('loadedmetadata', () => { if (!$('video').videoWidth) noPreview(); });   // sound only

function dropResult() {
  if (result) URL.revokeObjectURL(result.url);
  result = null;
}

// ---- picking a file
async function open(file) {
  fail(null);
  stop();
  dropResult();
  if (source) URL.revokeObjectURL(source.url);
  source = { file, url: URL.createObjectURL(file), info: null };
  const mine = source;
  $('name').textContent = file.name;
  $('facts').textContent = megabytes(file.size);
  $('assume').checked = false;
  play(source.url);
  progress('Reading your video', null);
  show('reading');
  try {
    const info = await inspect(file, (text, x) => { if (mine === source) progress(x < 1 ? text : 'Reading your video', x < 1 ? x : null); });
    if (mine !== source) return;
    source.info = info;
    $('facts').textContent = facts(info, file.size);
    refresh();
    show('ready');
  } catch (error) {
    if (error instanceof Cancelled || mine !== source) return;
    reset();
    fail(error);
  }
}

function reset() {
  stop();
  dropResult();
  if (source) URL.revokeObjectURL(source.url);
  source = null;
  $('file').value = '';
  $('video').removeAttribute('src');
  $('video').load();
  show('empty');
}

$('file').addEventListener('change', () => { if ($('file').files[0]) open($('file').files[0]); });
$('change').addEventListener('click', () => { fail(null); reset(); $('file').focus(); });
addEventListener('dragover', (e) => { e.preventDefault(); $('pick').classList.add('over'); });
addEventListener('dragleave', () => $('pick').classList.remove('over'));
addEventListener('drop', (e) => {
  e.preventDefault();
  $('pick').classList.remove('over');
  const file = e.dataTransfer.files[0];
  if (file && canConvert() && !['working', 'reading'].includes($('app').dataset.state)) open(file);
});

// ---- choices
const options = () => {
  const data = new FormData(form);
  return { route: data.get('route'), look: data.get('look') ?? 'jplus', level: Number($('level').value), mbps: Number($('mbps').value) };
};

function refresh() {
  const o = options(), { info } = source;
  const wrong = Boolean(info.hdr);
  $('already').hidden = !wrong;
  $('already-text').textContent = wrong
    ? `This video is already HDR (${info.hdr}). The kit starts from SDR, so export it again in SDR (Rec.709).` : '';
  $('look').hidden = o.route === 'sdr';
  $('light').hidden = o.look !== 'natural';
  $('nits').textContent = `${naturalNits(o.level)} nits`;
  $('level').setAttribute('aria-valuetext', $('nits').textContent);
  const [w, h] = outputSize(info);
  const size = (info.duration * (o.mbps + 0.32) * 1e6) / 8;
  $('plan').textContent = `Makes ${w} x ${h} at ${outputFps(info)} fps, up to about ${megabytes(size)}.`
    + (size > 5e8 ? ' That may be too much for a phone: a lower bitrate or a shorter video is safer.' : '');
  $('go').disabled = wrong && !$('assume').checked;
}
form.addEventListener('input', refresh);

// ---- converting
async function keepAwake(on) {
  try {
    if (on) wakeLock = await navigator.wakeLock?.request('screen');
    else { await wakeLock?.release(); wakeLock = null; }
  } catch { /* not allowed right now; the page says to keep the screen on */ }
}
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && $('app').dataset.state === 'working') keepAwake(true);
});
addEventListener('beforeunload', (e) => { if ($('app').dataset.state === 'working') e.preventDefault(); });

form.addEventListener('submit', async (e) => {
  e.preventDefault();
  fail(null);
  dropResult();
  $('video').pause();
  progress('Starting the encoder', null);
  show('working');
  $('cancel').focus();
  keepAwake(true);
  try {
    const { file, info } = await convert(source.file, source.info, options(), progress);
    result = { file, url: URL.createObjectURL(file) };
    $('done-facts').textContent = facts(info, file.size);
    show('done');
    compare(true);
    $('done-title').focus();
  } catch (error) {
    if (source) show('ready');
    if (!(error instanceof Cancelled)) fail(error);
  } finally {
    keepAwake(false);
  }
});
$('cancel').addEventListener('click', () => {
  if ($('app').dataset.state === 'reading') reset();
  else stop();
});
$('again').addEventListener('click', () => { dropResult(); play(source.url); show('ready'); });

function compare(after) {
  $('show-after').setAttribute('aria-pressed', after);
  $('show-before').setAttribute('aria-pressed', !after);
  play(after ? result.url : source.url);
}
$('show-after').addEventListener('click', () => compare(true));
$('show-before').addEventListener('click', () => compare(false));

// ---- saving: phones get the share sheet (Save Video puts it in Photos), computers a download
$('save').addEventListener('click', async () => {
  const { file, url } = result;
  if (matchMedia('(pointer: coarse)').matches && navigator.canShare?.({ files: [file] })) {
    try {
      await navigator.share({ files: [file] });
      return;
    } catch (error) {
      if (error.name === 'AbortError') return;      // closed the sheet
    }
  }
  const a = Object.assign(document.createElement('a'), { href: url, download: file.name });
  document.body.append(a);
  a.click();
  a.remove();
});

// ---- start: get the page isolated (see sw.js), or say why it can't convert
async function setUp() {
  if (canConvert()) { sessionStorage.removeItem('reloaded'); return; }
  try {
    await navigator.serviceWorker.register('sw.js');
    await navigator.serviceWorker.ready;
    if (!sessionStorage.getItem('reloaded')) {
      sessionStorage.setItem('reloaded', '1');
      location.reload();
      return;
    }
  } catch { /* no service workers here */ }
  $('blocked').textContent = "This browser can't run the encoder. If you opened this page inside TikTok, Instagram or Discord, open it in Safari or Chrome instead. Private windows can block it too.";
  $('blocked').hidden = false;
  $('file').disabled = true;
}
setUp();
