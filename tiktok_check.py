#!/usr/bin/env python3
# pointfulness-upload-kit, by @pointfulness (https://www.tiktok.com/@pointfulness)
# Copyright (C) 2026 pointfulness
# Licensed under the GNU General Public License v3.0 or later. See LICENSE.
"""TikTok quality checker: did TikTok serve your upload untouched, or re-encode it?

  python tiktok_check.py <link> [<link> ...]   check posts, log each one
  python tiktok_check.py recheck               re-check every logged link, flag verdict changes
  options: --fast (skip the unique-frame fps pass)  --no-log  --json

Needs yt-dlp (with curl-cffi), ffprobe and ffmpeg on PATH.
Downloads go to a cache folder (Windows: %LOCALAPPDATA%\tiktok-check, macOS:
~/Library/Caches/tiktok-check, else ~/.cache/tiktok-check).
Log: checks.jsonl + check-log.md in $TIKTOK_LOG_DIR, or the current folder.
"""
import json, os, re, struct, subprocess, sys
from datetime import datetime, timezone

if os.name == 'nt':
    CACHE = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'tiktok-check')
elif sys.platform == 'darwin':
    CACHE = os.path.expanduser('~/Library/Caches/tiktok-check')
else:
    CACHE = os.path.join(os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'), 'tiktok-check')

LOG_DIR = os.environ.get('TIKTOK_LOG_DIR') or os.getcwd()
JSONL = os.path.join(LOG_DIR, 'checks.jsonl')
MDLOG = os.path.join(LOG_DIR, 'check-log.md')
PASS_MIN_KBPS = 8000  # single served stream at or above this = not TikTok's ladder

# Known method signatures: (label, regex over all tags + encoder strings)
SELLERS = [
    ('Vague (Forge/Nova)', r'vague-infinity|\bForge\b|\bNova\b'),
    ('RTX Fury', r'RTX Fury|rtxfury'),
    ('Kuronai', r'Kuronai'),
    ('Editing News? (EditingVC2)', r'EditingVC2'),
    ('4k-patcher-bot', r'4k-patcher'),
    ('Haze', r'\bHaze\b'),
]


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


# ---------- 1. what TikTok serves ----------
def fetch_info(url):
    r = run(['yt-dlp', '-J', '--no-warnings', url])
    if r.returncode != 0:
        raise RuntimeError('yt-dlp failed: ' + (r.stderr.strip().splitlines() or ['?'])[-1])
    return json.loads(r.stdout)


def served_formats(info):
    # Since late Nov 2026 yt-dlp lists each stream twice, as `<id>-0` and `<id>-1`
    # (same bitrate, two CDN copies). Count one per stream, or every single-stream
    # pass-through reads as a 2-rendition ladder.
    out, seen = [], set()
    for f in info.get('formats', []):
        if f.get('vcodec') in (None, 'none'):
            continue
        if f.get('format_id') == 'download' or 'watermark' in (f.get('format_note') or '').lower():
            continue
        base = re.sub(r'-\d+$', '', f.get('format_id') or '')
        if base in seen:
            continue
        seen.add(base)
        out.append(f)
    return out


# ---------- 2. container boxes ----------
CONT = {b'moov', b'trak', b'mdia', b'minf', b'stbl', b'edts'}


def parse_boxes(path):
    d = open(path, 'rb').read()
    res = {'size': len(d), 'mdat_end': 0, 'moov_at': None, 'tracks': [], 'mvhd': None}
    o = 0; extra = 0
    while o + 8 <= len(d):  # top level: find mdat end
        s, t = struct.unpack('>I4s', d[o:o + 8])
        if s == 1:
            s = struct.unpack('>Q', d[o + 8:o + 16])[0]
        elif s == 0:
            s = len(d) - o
        if s < 8:
            break
        if t == b'mdat':
            res['mdat_end'] = o + s
        elif t == b'moov' and res['moov_at'] is None:
            res['moov_at'] = o
        elif res['mdat_end'] and t not in (b'moov', b'free', b'skip', b'udta'):
            extra += s  # unexpected box after the media data
        o += s
    extra += max(0, len(d) - o)  # unparsed bytes at the very end
    cur = None

    def walk(o, e):
        nonlocal cur
        while o + 8 <= e:
            s, t = struct.unpack('>I4s', d[o:o + 8]); h = 8
            if s == 1:
                s = struct.unpack('>Q', d[o + 8:o + 16])[0]; h = 16
            elif s == 0:
                s = e - o
            if s < 8:
                return
            b = d[o + h:o + s]
            if t == b'trak':
                cur = {'type': '?', 'samples': 0, 'tiny': 0, 'max_off': 0, 'edit_list': False}
                res['tracks'].append(cur)
            if t in CONT:
                walk(o + h, o + s)
            elif t == b'mvhd':
                v = b[0]
                ts, du = struct.unpack('>IQ', b[20:32]) if v else struct.unpack('>II', b[12:20])
                res['mvhd'] = {'version': v, 'timescale': ts, 'duration': du,
                               'maxed': du in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF)}
            elif cur is not None and t == b'hdlr':
                cur['type'] = b[8:12].decode('latin1')
            elif cur is not None and t == b'mdhd':
                v = b[0]
                ts, du = struct.unpack('>IQ', b[20:32]) if v else struct.unpack('>II', b[12:20])
                cur['timescale'], cur['duration'] = ts, du
            elif cur is not None and t == b'stsz':
                ss, n = struct.unpack('>II', b[4:12]); cur['samples'] = n
                if ss == 0:
                    sz = struct.unpack(f'>{n}I', b[12:12 + 4 * n])
                    cur['tiny'] = sum(1 for x in sz if x <= 16)
                    cur['_sizes'] = sz
                else:
                    cur['_sizes'] = (ss,) * n
            elif cur is not None and t == b'stsc':
                n = struct.unpack('>I', b[4:8])[0]
                cur['_stsc'] = [struct.unpack('>III', b[8 + 12 * i:20 + 12 * i]) for i in range(n)]
            elif cur is not None and t in (b'stco', b'co64'):
                n = struct.unpack('>I', b[4:8])[0]
                fmt, w = ('>Q', 8) if t == b'co64' else ('>I', 4)
                offs = [struct.unpack(fmt, b[8 + w * i:8 + w * (i + 1)])[0] for i in range(n)]
                cur['max_off'] = max(offs) if offs else 0
                cur['_chunks'] = offs
                cur['chunks_past_mdat'] = sum(1 for x in offs if res['mdat_end'] and x >= res['mdat_end'])
            elif cur is not None and t == b'elst':
                cur['edit_list'] = True
            o += s

    walk(0, len(d))
    res['trailing'] = extra
    res['audio_tail'] = audio_tail(d, next((t for t in res['tracks'] if t['type'] == 'soun'), None))
    res['moov_after_mdat'] = res['moov_at'] is not None and res['moov_at'] >= res['mdat_end'] > 0
    for t in res['tracks']:
        for k in ('_sizes', '_stsc', '_chunks'):
            t.pop(k, None)
    # encoder settings SEI strings survive in the raw bitstream
    m = re.search(rb'x264 - core [\x20-\x7e]{0,1500}', d)
    res['x264'] = m.group().decode() if m else None
    m = re.search(rb'x265 \(build[\x20-\x7e]{0,1500}', d)
    res['x265'] = m.group().decode() if m else None
    return res


def audio_tail(d, track, n=4):
    """First syntax element of each of the audio track's last n AAC frames. Ordinary AAC-LC
    frames start with a channel element (SCE/CPE, ID 0/1); some upload tools rewrite the last
    frames to start with a Program Config Element (ID 5). Returns how many do, or None."""
    if not track or not all(k in track for k in ('_sizes', '_stsc', '_chunks')):
        return None
    sizes, runs, chunks = track['_sizes'], track['_stsc'], track['_chunks']
    if len(sizes) < n or not runs or not chunks:
        return None
    first_tail, sample, r, ids = len(sizes) - n, 0, 0, []
    for ci, off in enumerate(chunks, start=1):
        while r + 1 < len(runs) and runs[r + 1][0] <= ci:
            r += 1
        for _ in range(runs[r][1]):
            if sample >= len(sizes):
                break
            if sample >= first_tail and off < len(d):
                ids.append(d[off] >> 5)
            off += sizes[sample]
            sample += 1
    return {'pce_frames': sum(1 for i in ids if i == 5), 'checked': len(ids)} if ids else None


# ---------- 3. stream facts ----------
def probe(path):
    r = run(['ffprobe', '-v', 'error', '-print_format', 'json', '-show_streams', '-show_format', path])
    return json.loads(r.stdout)


def real_fps(path, duration):
    r = run(['ffmpeg', '-hide_banner', '-nostats', '-i', path, '-map', '0:v:0', '-vf', 'mpdecimate',
             '-f', 'null', '-'], timeout=600)
    m = re.findall(r'frame=\s*(\d+)', r.stderr)
    # with -nostats the summary line still carries the final count
    if not m:
        return None
    kept = int(m[-1])
    return round(kept / duration, 1) if duration else None


def hdr_label(v):
    tr = v.get('color_transfer') or ''
    dv = any('DOVI' in (sd.get('side_data_type') or '') for sd in v.get('side_data_list', []))
    dv = dv or (v.get('codec_tag_string') in ('dvh1', 'dvhe', 'dva1', 'dvav'))
    base = {'smpte2084': 'HDR10 (PQ)', 'arib-std-b67': 'HLG'}.get(tr, 'SDR')
    return base + (' + Dolby Vision' if dv else '')


# ---------- 4. put it together ----------
def check(url, fast=False):
    info = fetch_info(url)
    vid = str(info.get('id'))
    fmts = served_formats(info)
    best = max(fmts, key=lambda f: ((f.get('height') or 0), (f.get('tbr') or 0))) if fmts else None
    rep = {
        'checked': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
        'url': info.get('webpage_url') or url, 'id': vid,
        'uploader': info.get('uploader') or info.get('channel'),
        'posted': datetime.fromtimestamp(info['timestamp']).strftime('%Y-%m-%d') if info.get('timestamp') else None,
        'title': (info.get('title') or '')[:80],
        'duration': info.get('duration'),
        'renditions': [{'id': f.get('format_id'), 'res': f"{f.get('width')}x{f.get('height')}",
                        'vcodec': f.get('vcodec'), 'kbps': round(f['tbr']) if f.get('tbr') else None}
                       for f in fmts],
        'views': info.get('view_count'), 'likes': info.get('like_count'),
        'comments': info.get('comment_count'), 'shares': info.get('repost_count'),
    }
    if rep['views']:
        eng = sum(x or 0 for x in (rep['likes'], rep['comments'], rep['shares']))
        rep['engagement_pct'] = round(100 * eng / rep['views'], 2)

    # download the best served stream (not the watermarked one)
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, f'{vid}_{best["format_id"]}.mp4')
    if not os.path.exists(path):
        r = run(['yt-dlp', '--no-warnings', '-f', best['format_id'], '-o', path, rep['url']])
        if r.returncode != 0 or not os.path.exists(path):
            raise RuntimeError('download failed: ' + r.stderr.strip()[-300:])
    pr = probe(path)
    v = next(s for s in pr['streams'] if s['codec_type'] == 'video')
    auds = [s for s in pr['streams'] if s['codec_type'] == 'audio']
    dur = float(pr['format'].get('duration') or info.get('duration') or 0)
    kbps = round(os.path.getsize(path) * 8 / dur / 1000) if dur else None
    num, den = (v.get('avg_frame_rate') or '0/1').split('/')
    rep['served'] = {
        'format': best['format_id'], 'codec': f"{v.get('codec_name')} {v.get('profile') or ''}".strip(),
        'res': f"{v.get('width')}x{v.get('height')}", 'fps': round(int(num) / int(den), 2) if int(den) else None,
        'pix_fmt': v.get('pix_fmt'), 'hdr': hdr_label(v), 'kbps': kbps, 'audio_tracks': len(auds),
    }
    if not fast:
        rep['served']['real_fps'] = real_fps(path, dur)

    tags = dict(pr['format'].get('tags', {}))
    for s in pr['streams']:
        for k, val in (s.get('tags') or {}).items():
            if k.lower() in ('encoder', 'handler_name', 'comment'):
                tags[f"{s['codec_type']}.{k}"] = val
    boxes = parse_boxes(path)
    rep['tags'] = tags
    rep['boxes'] = {k: boxes[k] for k in ('mvhd', 'tracks', 'trailing')}
    rep['encoder_sei'] = boxes['x264'] or boxes['x265']

    # fingerprint
    blob = ' '.join(f'{k}={v}' for k, v in tags.items()) + ' ' + (rep['encoder_sei'] or '')
    fp = [name for name, rx in SELLERS if re.search(rx, blob, re.I)]
    tiktok_tags = bool(re.search(r'vid_md5|comment=vid:|aigc_info', blob)) or 'Lavf58.76.100' in blob
    if 'te_is_reencode' in blob:
        fp.append('TikTok-editor JSON (te_is_reencode=%s)' % (re.search(r'te_is_reencode\\?"?[:=]\\?"?(\d)', blob) or [None, '?'])[1])
    if auds and len(auds) >= 2:
        fp.append(f'{len(auds)} audio tracks')
    decoy = [t for t in boxes['tracks'] if t['type'] == 'soun' and t['samples'] and t['tiny'] > 0.5 * t['samples']]
    if decoy:
        fp.append(f'decoy audio track ({decoy[0]["tiny"]} tiny samples)')
    if boxes['mvhd'] and boxes['mvhd']['maxed']:
        fp.append('maxed mvhd duration')
    if boxes['trailing'] > 0:
        fp.append(f'{boxes["trailing"]} bytes after mdat')
    tail = boxes['audio_tail']
    rep['audio_tail'] = tail
    if tail and tail['pce_frames']:
        fp.append(f"{tail['pce_frames']} PCE frames at audio end (OBX-style audio patch)"
                  + (', moov at end' if boxes['moov_after_mdat'] else ''))
    if rep['encoder_sei']:
        fp.append('encoder recipe visible (SEI)')
    if tiktok_tags:
        fp.append("TikTok's own encode tags")
    rep['fingerprint'] = fp

    # verdict
    n = len(fmts)
    if n >= 2 or tiktok_tags:
        verdict = f'RE-ENCODED (TikTok ladder, {n} rendition{"s" if n != 1 else ""})'
    elif (kbps or 0) >= PASS_MIN_KBPS:
        verdict = 'PASS-THROUGH (single high-bitrate stream, non-TikTok encoder)'
    else:
        verdict = f'DOWNGRADED? (single stream at {kbps} kbps)'
    rep['verdict'] = verdict
    return rep


def fmt_num(x):
    if x is None:
        return '?'
    return f'{x/1e6:.1f}M' if x >= 1e6 else f'{x/1e3:.0f}K' if x >= 1e3 else str(x)


def print_report(r):
    s = r['served']
    print(f"\n{r['url']}")
    print(f"  @{r['uploader']}  posted {r['posted']}  {r['duration']}s  \"{r['title']}\"")
    print(f"  VERDICT: {r['verdict']}")
    print(f"  served:  {s['res']} {s['codec']} {s['pix_fmt']}  {s['hdr']}  {s['kbps']} kbps  "
          f"{s['fps']} fps" + (f" (unique-frame {s['real_fps']})" if s.get('real_fps') is not None else '')
          + f"  [{s['format']}]")
    print('  renditions: ' + ', '.join(f"{x['id']} {x['res']} {x['kbps'] or '?'}k" for x in r['renditions']))
    print(f"  traction: {fmt_num(r['views'])} views, {fmt_num(r['likes'])} likes, "
          f"{fmt_num(r['comments'])} comments, {fmt_num(r['shares'])} shares"
          + (f", engagement {r['engagement_pct']}%" if 'engagement_pct' in r else ''))
    print('  fingerprint: ' + ('; '.join(r['fingerprint']) or 'nothing unusual'))
    for k in ('artist', 'comment', 'encoder', 'video.encoder', 'description'):
        if k in r['tags']:
            print(f"    {k}: {str(r['tags'][k])[:160]}")
    if r['encoder_sei']:
        print(f"    SEI: {r['encoder_sei'][:300]}")


def log(r):
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(JSONL, 'a', encoding='utf-8') as f:
        f.write(json.dumps(r) + '\n')
    if not os.path.exists(MDLOG):
        with open(MDLOG, 'w', encoding='utf-8') as f:
            f.write('Every check, newest at the bottom. Full data per check is in `checks.jsonl`.\n\n'
                    '| checked | post | verdict | served | views | fingerprint |\n|---|---|---|---|---|---|\n')
    s = r['served']
    row = (f"| {r['checked'][:16].replace('T', ' ')} | [@{r['uploader']} {r['posted']}]({r['url']}) "
           f"| {r['verdict'].split(' (')[0]} | {s['res']} {s['hdr']} {s['kbps']}k "
           f"{s.get('real_fps') or s['fps']}fps | {fmt_num(r['views'])} "
           f"| {'; '.join(r['fingerprint']).replace('|', '/')} |\n")
    with open(MDLOG, 'a', encoding='utf-8') as f:
        f.write(row)


def main(argv):
    for stream in (sys.stdout, sys.stderr):     # emoji in captions crash a cp1252 console
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except AttributeError:
            pass
    fast = '--fast' in argv; nolog = '--no-log' in argv; as_json = '--json' in argv
    args = [a for a in argv if not a.startswith('--')]
    if not args:
        print(__doc__); return 1
    prev = {}
    if args == ['recheck']:
        if not os.path.exists(JSONL):
            print('nothing logged yet'); return 1
        for line in open(JSONL, encoding='utf-8'):
            r = json.loads(line); prev[r['url']] = r['verdict']
        args = list(prev)
        # recheck must see the live state, not a cached download
        for fn in os.listdir(CACHE) if os.path.isdir(CACHE) else []:
            os.remove(os.path.join(CACHE, fn))
    rc = 0
    for url in args:
        try:
            r = check(url, fast)
        except Exception as e:
            print(f'\n{url}\n  ERROR: {e}'); rc = 1; continue
        print(json.dumps(r, indent=1)) if as_json else print_report(r)
        old = prev.get(r['url'])
        if old and old.split(' (')[0] != r['verdict'].split(' (')[0]:
            print(f"  !! CHANGED since last check: {old}  ->  {r['verdict']}")
        if not nolog:
            log(r)
    return rc


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
