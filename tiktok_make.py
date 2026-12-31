#!/usr/bin/env python3
# pointfulness-upload-kit, by @pointfulness (https://www.tiktok.com/@pointfulness)
# Copyright (C) 2026 pointfulness
# Licensed under the GNU General Public License v3.0 or later. See LICENSE.
"""TikTok maker: turn a finished master into high-quality upload files.

    python tiktok_make.py master.mov                                # SDR (H.264), copy A
    python tiktok_make.py master.mov --route hdr                    # HLG + Dolby Vision; GPU (NVENC) by default, --cpu for x264/x265
    python tiktok_make.py master.mov --route hdr10                  # plain HDR10, no Dolby Vision (x265)
    python tiktok_make.py master.mov --route hdr --natural 50       # HDR with the edit's own colors and contrast

Steps: probe and measure the master; scale and set the frame rate;
color (SDR: Rec.709 as is; HDR: grade J = gain 2.2, saturation 1.3, bottom 1%
crushed, tagged 10-bit BT.2020 HLG; HDR10: the same grade J picture converted
to BT.2020 PQ as a 1000-nit HLG display would show it; --natural converts the
colors instead of grading them); encode at a high bitrate
with a 2 s keyframe interval (CPU x264/x265 or GPU NVENC; HDR10 always x265,
because NVENC can't write HDR10's mastering-display and MaxCLL/MaxFALL SEI);
HDR only: per-shot Dolby Vision profile 8.4 metadata measured from the graded
frames (dovi_tool); AAC audio; mux with MP4Box; then a check of every output.

Output: one file, <name> [SDR].mp4, [HDR].mp4 or [HDR10].mp4.

Tools: ffmpeg/ffprobe, plus dovi_tool (HDR route) and MP4Box. Found on PATH or
in the usual install folders (see find_tool). Python standard library only.
"""
import argparse, json, math, os, re, shutil, subprocess, sys, tempfile, time

IS_WIN = os.name == 'nt'
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0

# Where each tool usually lives, after PATH.
TOOL_DIRS = {
    'ffmpeg': [os.environ.get('FFMPEG_DIR', ''), '/opt/homebrew/opt/ffmpeg-full/bin', '/opt/homebrew/bin', '/usr/local/bin'],
    'ffprobe': [os.environ.get('FFMPEG_DIR', ''), '/opt/homebrew/opt/ffmpeg-full/bin', '/opt/homebrew/bin', '/usr/local/bin'],
    'dovi_tool': [os.path.join(os.environ.get('LOCALAPPDATA', ''), 'Programs', 'dovi_tool'), '/opt/homebrew/bin'],
    'MP4Box': [r'C:\Program Files\GPAC', '/opt/homebrew/bin', '/Applications/GPAC.app/Contents/MacOS'],
}

# Grade J (checked on a phone screen).
GAIN, SAT, CRUSH = 2.2, 1.3, 0.01

# Dolby Vision static values; per-shot L1 replaces the averages.
L6 = {"max_display_mastering_luminance": 1000, "min_display_mastering_luminance": 1,
      "max_content_light_level": 1000, "max_frame_average_light_level": 400}
SHOT_DIFF_10BIT = 72      # mean frame difference that starts a new shot (18 on 8-bit)
SHOT_MIN, SHOT_MAX = 12, 240

# HDR10 static metadata. Mastering display: the usual P3-D65, 1000 nits peak, 0.0001 black (x265
# units: primaries in 0.00002, luminance in 0.0001 nits). HLG at 1000 nits never goes above 1000.
HDR10_PEAK = 1000
MASTER_DISPLAY = 'G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)'
PQ_LUT = 'hlg_to_pq.cube'           # written into the work folder; ffmpeg runs there
NATURAL_LUT = 'natural.cube'        # same
# Linear BT.709 -> BT.2020 primaries (ITU-R BT.2087).
BT709_TO_2020 = ((0.627404, 0.329283, 0.043313), (0.069097, 0.919540, 0.011362), (0.016391, 0.088013, 0.895595))
PQ_M1, PQ_M2, PQ_C1, PQ_C2, PQ_C3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875


class Fail(Exception):
    pass


# ---------------------------------------------------------------- helpers

def nvenc_works(ff, encoder):
    """NVENC needs an NVIDIA GPU. ffmpeg builds list it either way (and Macs never have it), so
    encode one tiny frame to find out."""
    r = subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=black:s=256x256:d=0.1',
                        '-frames:v', '1', '-c:v', encoder] + (['-pix_fmt', 'p010le'] if 'hevc' in encoder else [])
                       + ['-f', 'null', '-'], capture_output=True, creationflags=CREATE_NO_WINDOW)
    return r.returncode == 0


def find_tool(name):
    exe = name + ('.exe' if IS_WIN else '')
    hit = shutil.which(name) or shutil.which(name.lower())
    if hit:
        return hit
    for d in filter(None, TOOL_DIRS.get(name, [])):
        for n in (exe, exe.lower()):
            p = os.path.join(d, n)
            if os.path.isfile(p):
                return p
    raise Fail(f"can't find {name}; install it or add it to PATH")


class Status:
    """Progress for the terminal and, optionally, a file the Resolve script polls."""
    def __init__(self, path=None):
        self.path = path

    def __call__(self, text, pct=None):
        line = text if pct is None else f'{text}... {pct:.0f}%'
        print(line, flush=True)
        if self.path:
            try:
                with open(self.path, 'w', encoding='utf-8') as fh:
                    fh.write(line)
            except OSError:
                pass


def run(cmd, cwd=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding='utf-8', errors='replace',
                       creationflags=CREATE_NO_WINDOW)
    if check and r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise Fail(f'{os.path.basename(cmd[0])} failed: ' + ' | '.join(tail))
    return r


def run_ffmpeg(ff, args, cwd, status, label, duration):
    """ffmpeg with a progress readout; stderr goes to a file so the pipe never fills."""
    prog = os.path.join(cwd, 'progress.txt')
    if os.path.exists(prog):
        os.remove(prog)
    with open(os.path.join(cwd, 'ffmpeg.log'), 'wb') as log:
        p = subprocess.Popen([ff, '-hide_banner', '-loglevel', 'error', '-y', '-nostats', '-progress', prog] + args,
                             cwd=cwd, stdout=subprocess.DEVNULL, stderr=log, stdin=subprocess.DEVNULL,
                             creationflags=CREATE_NO_WINDOW)
        while p.poll() is None:
            time.sleep(0.5)
            try:
                with open(prog, encoding='utf-8', errors='replace') as fh:
                    t = re.findall(r'out_time_us=(\d+)', fh.read())
                if t and duration:
                    status(label, min(100.0, int(t[-1]) / 1e6 / duration * 100))
            except OSError:
                pass
    if p.returncode != 0:
        with open(os.path.join(cwd, 'ffmpeg.log'), encoding='utf-8', errors='replace') as fh:
            err = fh.read().strip().splitlines()
        raise Fail(f'ffmpeg ({label}) failed: ' + (err[-1] if err else f'exit {p.returncode}'))


def probe(fp, path):
    r = run([fp, '-v', 'error', '-print_format', 'json', '-show_streams', '-show_format', path])
    return json.loads(r.stdout)


def fps_of(stream):
    n, d = (stream.get('avg_frame_rate') or stream.get('r_frame_rate') or '0/1').split('/')
    return float(n) / float(d) if float(d) else 0.0


def even(x):
    return int(round(x / 2)) * 2


def hdr_kind(stream):
    """What makes this stream HDR already ('PQ', 'HLG' or 'Dolby Vision'), or None."""
    if any('DOVI' in (sd.get('side_data_type') or '') for sd in stream.get('side_data_list', [])):
        return 'Dolby Vision'
    return {'smpte2084': 'PQ', 'arib-std-b67': 'HLG'}.get(stream.get('color_transfer'))


def require_sdr(stream, o):
    """Every route starts from an SDR master; lifting HDR a second time wrecks it. Tags can be wrong,
    so --assume-sdr (or a yes in the terminal) goes ahead anyway."""
    kind = hdr_kind(stream)
    if not kind or o.assume_sdr:
        return
    print(f'This video is already HDR ({kind}). The kit needs an SDR (Rec.709) export.', flush=True)
    if sys.stdin and sys.stdin.isatty():
        try:
            if input('If it is really SDR with the wrong tag, type y to continue [n]: ').strip().lower() in ('y', 'yes'):
                return
        except EOFError:
            pass
    raise Fail(f'the master is already HDR ({kind}). Export it as SDR (Rec.709) and try again. '
               'If it is really SDR with the wrong tag, use --assume-sdr.')


# ---------------------------------------------------------------- measure

def measure(fp, src, cwd):
    """Brightness of the master at 2 fps, low res: mean, dark share (8-bit Y')."""
    r = run([fp, '-v', 'error', '-f', 'lavfi', '-i',
             f"movie={os.path.basename(src)},fps=2,scale=160:-2:flags=area,format=gray,signalstats",
             '-show_entries', 'frame_tags=lavfi.signalstats.YAVG', '-of', 'json'], cwd=cwd)
    avg = [float(f['tags']['lavfi.signalstats.YAVG']) for f in json.loads(r.stdout).get('frames', [])
           if 'lavfi.signalstats.YAVG' in f.get('tags', {})]
    if not avg:
        return None
    mean = sum(avg) / len(avg) / 255
    return {'mean': mean}


# ---------------------------------------------------------------- filters

def shoulder_expr(gain, ko):
    """gain*x up to output ko, then an exponential shoulder into peak with the same slope at the
    knee (no hard clip). Keeps J's brightness below the knee; bright areas keep detail above it."""
    ki = ko / gain
    d = 1 - math.exp(-gain * (1 - ki) / (1 - ko))
    return (f"if(lte(val,{ki * 1023:.3f}),val*{gain},"
            f"1023*({ko}+{1 - ko:.4f}*(1-exp(-{gain}*(val/1023-{ki:.5f})/{1 - ko:.4f}))/{d:.6f}))")


def grade_j_rgb(gain, pq=False, sat=SAT, rolloff=None, shoulder=None):
    """Grade J in 10-bit RGB: saturation 1.3 first, then gain, then crush the bottom 1%. The result
    is an HLG signal; with pq=True it's converted to PQ (still RGB).
    Linear gain clips everything above 1/gain of the signal to HLG peak: on a bright edit (mean
    0.34) grade J put 42% of the average frame at peak white, which read as washed out.
    rolloff=k replaces the gain with f(v) = (1 - e^(-k v)) / (1 - e^(-k)): midtones lift about as
    much (k 2.0 ~ linear 1.5) but highlights bend into peak instead of clipping (6% at peak).
    The roll-off loses J's pop, so shoulder=ko keeps the linear gain up to output ko and only bends
    the top: "J+" = gain 2.2, shoulder 0.65, sat 1.15 kept that edit's mean at 0.57 (J 0.58) and
    cut flat white 15.2% -> 5.6%, pinned near-pure reds/oranges 5.2% -> 0.7%."""
    if shoulder:
        lifted = shoulder_expr(gain, shoulder)
    elif rolloff:
        lifted = f"1023*(1-exp(-{rolloff}*val/1023))/(1-exp(-{rolloff}))"
    else:
        lifted = f"clip(val*{gain},0,1023)"
    v = f"clip(({lifted}-{CRUSH * 1023:.2f})/{1 - CRUSH},0,1023)"
    rgb = f"eq=saturation={sat},format=gbrp10le,lutrgb=r='{v}':g='{v}':b='{v}'"
    return rgb + (f",format=gbrp16le,lut3d=file={PQ_LUT}:interp=tetrahedral" if pq else '')


def hlg_oetf(e):
    a, b, c = 0.17883277, 0.28466892, 0.55991073
    return math.sqrt(3 * e) if e <= 1 / 12 else a * math.log(12 * e - b) + c


def natural_nits(intensity):
    """--natural 0-100 -> how bright SDR white gets: 100 nits (as SDR) to 1000."""
    return 100 + 9 * intensity


def write_natural_lut(path, white, pq, n=65):
    """3D LUT, BT.709 SDR -> BT.2020 HDR with nothing graded: BT.1886 decode (gamma 2.4), real
    primaries conversion, SDR white at `white` nits, then PQ, or HLG for a 1000-nit display
    (inverse OOTF, system gamma 1.2). Both show the same picture on a 1000-nit screen."""
    lin = [(i / (n - 1)) ** 2.4 for i in range(n)]
    rows = ['LUT_3D_SIZE %d' % n]
    for b in range(n):              # .cube order: red changes fastest
        for g in range(n):
            for r in range(n):
                nits = [white * (m[0] * lin[r] + m[1] * lin[g] + m[2] * lin[b]) for m in BT709_TO_2020]
                if pq:
                    out = [pq_encode(x) for x in nits]
                else:
                    y = (0.2627 * nits[0] + 0.6780 * nits[1] + 0.0593 * nits[2]) / 1000
                    k = y ** (1 / 1.2 - 1) / 1000 if y > 0 else 0.0
                    out = [hlg_oetf(min(k * x, 1.0)) for x in nits]
                rows.append('%.6f %.6f %.6f' % tuple(out))
    with open(path, 'w') as fh:
        fh.write('\n'.join(rows) + '\n')


def grade_rgb(o):
    """The chosen HDR look, SDR YUV in, RGB out (PQ on the HDR10 route, otherwise HLG)."""
    if o.natural is not None:
        return f"format=gbrp16le,lut3d=file={NATURAL_LUT}:interp=tetrahedral"
    return grade_j_rgb(o.gain, o.route == 'hdr10', o.sat, o.rolloff, o.shoulder)


def grade_hdr(o):
    """The chosen look, to 10-bit BT.2020 YUV tagged HLG (Dolby Vision route) or PQ (HDR10 route)."""
    trc = 'smpte2084' if o.route == 'hdr10' else 'arib-std-b67'
    return (grade_rgb(o) + ",scale=out_color_matrix=bt2020:out_range=tv,format=yuv420p10le,"
            f"setparams=color_primaries=bt2020:color_trc={trc}:colorspace=bt2020nc:range=tv")


def pq_encode(nits):
    y = (max(nits, 0.0) / 10000) ** PQ_M1
    return ((PQ_C1 + PQ_C2 * y) / (1 + PQ_C3 * y)) ** PQ_M2


def pq_decode(e):
    p = max(e, 0.0) ** (1 / PQ_M2)
    return 10000 * (max(p - PQ_C1, 0.0) / (PQ_C2 - PQ_C3 * p)) ** (1 / PQ_M1)


def hlg_inverse_oetf(e):
    a, b, c = 0.17883277, 0.28466892, 0.55991073
    return e * e / 3 if e <= 0.5 else (math.exp((e - c) / a) + b) / 12


def write_hlg_to_pq_lut(path, n=65):
    """3D LUT, BT.2100 HLG -> PQ for a 1000-nit display (the reference HLG-to-PQ conversion):
    inverse OETF per channel, then the OOTF on luminance (system gamma 1.2), then PQ. So the HDR10
    file shows what the Dolby Vision route's HLG picture shows on a 1000-nit screen."""
    lin = [hlg_inverse_oetf(i / (n - 1)) for i in range(n)]
    rows = ['LUT_3D_SIZE %d' % n]
    for b in range(n):              # .cube order: red changes fastest
        for g in range(n):
            for r in range(n):
                rgb = (lin[r], lin[g], lin[b])
                ys = 0.2627 * rgb[0] + 0.6780 * rgb[1] + 0.0593 * rgb[2]
                k = HDR10_PEAK * ys ** 0.2 if ys > 0 else 0.0
                rows.append('%.6f %.6f %.6f' % tuple(pq_encode(k * c) for c in rgb))
    with open(path, 'w') as fh:
        fh.write('\n'.join(rows) + '\n')


def content_light(ff, o, link, cwd, status):
    """HDR10 MaxCLL and MaxFALL in nits, measured from the graded PQ frames (5 fps, squeezed to
    128x128: stretching changes neither the peak nor the average much): MaxCLL = brightest
    max(R,G,B) of any pixel, MaxFALL = brightest frame average of it. Downscaling averages tiny
    highlights away, so MaxCLL can read a little low."""
    status('Measuring HDR10 brightness')
    chain = (f"[0:v:0]fps=5,scale=128:128:flags=area:in_color_matrix=bt709:out_color_matrix=bt709,"
             f"{grade_rgb(o)},format=gbrp16le[v]")
    r = subprocess.run([ff, '-hide_banner', '-loglevel', 'error', '-i', os.path.basename(link),
                        '-filter_complex', chain, '-map', '[v]', '-f', 'rawvideo', '-'],
                       cwd=cwd, capture_output=True, creationflags=CREATE_NO_WINDOW)
    if r.returncode != 0 or not r.stdout:
        raise Fail('HDR10 brightness measurement failed: ' + r.stderr.decode('utf-8', 'replace').strip()[-200:])
    import array
    px = array.array('H')
    px.frombytes(r.stdout)
    if sys.byteorder != 'little':
        px.byteswap()
    nits = [pq_decode(i / 65535) for i in range(0, 65536, 16)]      # 4096-step table, plenty for nits
    plane = 128 * 128
    max_cll = max_fall = 0.0
    for f in range(0, len(px) // (3 * plane)):
        g = px[3 * f * plane:(3 * f + 1) * plane]
        b = px[(3 * f + 1) * plane:(3 * f + 2) * plane]
        rr = px[(3 * f + 2) * plane:(3 * f + 3) * plane]
        top = [nits[max(x, y, z) >> 4] for x, y, z in zip(g, b, rr)]
        max_cll = max(max_cll, max(top))
        max_fall = max(max_fall, sum(top) / plane)
    return min(HDR10_PEAK, int(math.ceil(max_cll))), min(HDR10_PEAK, int(math.ceil(max_fall)))


def video_filter(o, src_w, src_h):
    chain = []
    if o.res:
        s = o.res
        chain.append(f"scale=w='if(gte(iw,ih),-2,{s})':h='if(gte(iw,ih),{s},-2)':flags=lanczos"
                     + (":in_color_matrix=bt709:out_color_matrix=bt709" if o.route != 'sdr' else ''))
    elif o.route != 'sdr':
        chain.append("scale=in_color_matrix=bt709:out_color_matrix=bt709")
    chain.append(f'fps={o.fps}')
    chain.append('setsar=1')
    # Colour tags go on the frames themselves: encoders take the frames' tags over
    # -color_* options, and a master's own tags (e.g. PQ) would otherwise leak through.
    chain.append(grade_hdr(o) if o.route != 'sdr' else
                 'format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv')
    return '[0:v:0]' + ','.join(chain) + '[v]'


def encoder_args(o):
    k = o.mbps * 1000
    gop = int(round(o.fps * 2))
    if o.route == 'sdr':
        tags = ['-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv']
        if o.gpu:
            return ['-c:v', 'h264_nvenc', '-preset', 'p7', '-tune', 'hq', '-profile:v', 'high', '-rc', 'vbr',
                    '-b:v', f'{k}k', '-maxrate', f'{int(k * 1.25)}k', '-bufsize', f'{k * 2}k',
                    '-g', str(gop), '-pix_fmt', 'yuv420p'] + tags
        return ['-c:v', 'libx264', '-preset', 'slow', '-profile:v', 'high', '-b:v', f'{k}k',
                '-maxrate', f'{int(k * 1.25)}k', '-bufsize', f'{k * 2}k', '-g', str(gop), '-keyint_min', str(gop),
                '-pix_fmt', 'yuv420p'] + tags
    if o.route == 'hdr10':
        # Always x265: NVENC has no way to write the mastering-display and content-light SEI.
        # Same rate control as the HLG route; hdr10=1 writes both SEI messages in every IDR.
        x265 = (f'bitrate={k}:vbv-maxrate={int(k * 1.2)}:vbv-bufsize={int(k * 1.2)}:keyint={gop}:min-keyint={gop}:'
                'colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:'
                f'hdr10=1:hdr10-opt=1:master-display={MASTER_DISPLAY}:max-cll={o.max_cll},{o.max_fall}:'
                'repeat-headers=1:hrd=0:aud=0:log-level=error')
        return ['-c:v', 'libx265', '-preset', 'fast', '-profile:v', 'main10', '-pix_fmt', 'yuv420p10le',
                '-x265-params', x265, '-color_primaries', 'bt2020', '-color_trc', 'smpte2084',
                '-colorspace', 'bt2020nc', '-color_range', 'tv']
    tags = ['-color_primaries', 'bt2020', '-color_trc', 'arib-std-b67', '-colorspace', 'bt2020nc', '-color_range', 'tv']
    if o.gpu:
        return ['-c:v', 'hevc_nvenc', '-preset', 'p7', '-tune', 'hq', '-profile:v', 'main10', '-rc', 'vbr',
                '-b:v', f'{k}k', '-maxrate', f'{int(k * 1.2)}k', '-bufsize', f'{int(k * 1.2)}k',
                '-g', str(gop), '-pix_fmt', 'p010le'] + tags
    x265 = (f'bitrate={k}:vbv-maxrate={int(k * 1.2)}:vbv-bufsize={int(k * 1.2)}:keyint={gop}:min-keyint={gop}:'
            'colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc:range=limited:repeat-headers=1:'
            'hrd=0:aud=0:log-level=error')
    return ['-c:v', 'libx265', '-preset', 'fast', '-pix_fmt', 'yuv420p10le', '-x265-params', x265] + tags


# ---------------------------------------------------------------- Dolby Vision

def hlg_to_pq12(code10):
    """10-bit limited-range HLG luma code -> 12-bit PQ code (1000-nit display, system gamma 1.2)."""
    e = min(max((code10 - 64) / 876, 0.0), 1.0)
    a, b, c = 0.17883277, 0.28466892, 0.55991073
    lin = e * e / 3 if e <= 0.5 else (math.exp((e - c) / a) + b) / 12
    nits = 1000 * lin ** 1.2
    m1, m2, c1, c2, c3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
    y = (nits / 10000) ** m1
    return int(round(((c1 + c2 * y) / (1 + c3 * y)) ** m2 * 4095))


def dv_config(fp, hevc, cwd, status):
    """Per-shot L1 metadata measured from the graded frames."""
    status('Measuring shots for Dolby Vision')
    r = run([fp, '-v', 'error', '-f', 'lavfi', '-i',
             f"movie={os.path.basename(hevc)},scale=135:240:flags=area,signalstats",
             '-show_entries', 'frame_tags=lavfi.signalstats.YMIN,lavfi.signalstats.YAVG,'
             'lavfi.signalstats.YMAX,lavfi.signalstats.YDIF', '-of', 'json'], cwd=cwd)
    frames = []
    for f in json.loads(r.stdout).get('frames', []):
        t = f.get('tags', {})
        frames.append(tuple(float(t.get('lavfi.signalstats.' + k, 0)) for k in ('YMIN', 'YAVG', 'YMAX', 'YDIF')))
    if not frames:
        raise Fail('no frames measured for Dolby Vision')
    # shot boundaries
    cuts, last = [0], 0
    for i, (_, _, _, dif) in enumerate(frames):
        if i and dif > SHOT_DIFF_10BIT and i - last >= SHOT_MIN:
            cuts.append(i); last = i
    cuts.append(len(frames))
    shots = []
    for s, e in zip(cuts, cuts[1:]):
        for a in range(s, e, SHOT_MAX):
            seg = frames[a:min(e, a + SHOT_MAX)]
            shots.append({"start": a, "duration": len(seg), "metadata_blocks": [{"Level1": {
                "min_pq": hlg_to_pq12(min(x[0] for x in seg)),
                "max_pq": hlg_to_pq12(max(x[2] for x in seg)),
                "avg_pq": hlg_to_pq12(sum(x[1] for x in seg) / len(seg))}}]})
    return {"cm_version": "V29", "length": len(frames), "profile": "8.4", "level6": L6, "shots": shots}


# ---------------------------------------------------------------- mux

def mux(mp4box, video, audio, out, o, cwd):
    vopt = f':fps={o.fps}' + {'hdr': ':dvp=8.4:hdr=none:hvc1', 'hdr10': ':hvc1'}.get(o.route, '')
    cmd = [mp4box, '-add', os.path.basename(video) + vopt]
    if audio:
        cmd += ['-add', os.path.basename(audio)]
    cmd += ['-new', out]
    run(cmd, cwd=cwd)


# ---------------------------------------------------------------- check

def check(fp, path, route):
    info = probe(fp, path)
    v = next(s for s in info['streams'] if s['codec_type'] == 'video')
    n_audio = sum(1 for s in info['streams'] if s['codec_type'] == 'audio')
    dv = any('DOVI' in (sd.get('side_data_type') or '') for sd in v.get('side_data_list', []))
    kbps = int(float(info['format'].get('bit_rate') or 0) / 1000)
    problems = []
    if route == 'hdr':
        if v.get('color_transfer') != 'arib-std-b67':
            problems.append(f"transfer is {v.get('color_transfer')}, not HLG")
        if not dv:
            problems.append('no Dolby Vision record')
    if route == 'hdr10':
        if v.get('color_transfer') != 'smpte2084':
            problems.append(f"transfer is {v.get('color_transfer')}, not PQ")
        if dv:
            problems.append('has a Dolby Vision record (HDR10 should have none)')
        if v.get('pix_fmt') != 'yuv420p10le':
            problems.append(f"pixel format is {v.get('pix_fmt')}, not 10-bit")
        # the HDR10 SEI shows up as side data on the first decoded frame
        r = run([fp, '-v', 'error', '-select_streams', 'v:0', '-read_intervals', '%+#1', '-show_frames',
                 '-show_entries', 'frame=side_data_list', '-of', 'json', path])
        kinds = {sd.get('side_data_type') for f in json.loads(r.stdout).get('frames', [])
                 for sd in f.get('side_data_list', [])}
        for need in ('Mastering display metadata', 'Content light level metadata'):
            if need not in kinds:
                problems.append(f'no {need.lower()}')
    return {'file': os.path.basename(path), 'size_mb': round(os.path.getsize(path) / 1e6, 1),
            'res': f"{v['width']}x{v['height']}", 'fps': round(fps_of(v), 2), 'codec': v.get('codec_name'),
            'bit_depth': v.get('bits_per_raw_sample') or v.get('pix_fmt'), 'kbps': kbps,
            'transfer': v.get('color_transfer'), 'dolby_vision': dv, 'audio_tracks': n_audio,
            'problems': problems}


# ---------------------------------------------------------------- main

def make(o):
    status = Status(o.status_file)
    ff, fp = find_tool('ffmpeg'), find_tool('ffprobe')
    mp4box = find_tool('MP4Box')
    dovi = find_tool('dovi_tool') if o.route == 'hdr' else None
    src = os.path.abspath(o.master)
    if not os.path.isfile(src):
        raise Fail(f'no such file: {src}')
    info = probe(fp, src)
    v = next((s for s in info['streams'] if s['codec_type'] == 'video'), None)
    if not v:
        raise Fail('the master has no video stream')
    require_sdr(v, o)
    has_audio = any(s['codec_type'] == 'audio' for s in info['streams']) and not o.no_audio
    duration = float(info['format'].get('duration') or 0)
    o.fps = o.fps or round(fps_of(v)) or 60

    work = tempfile.mkdtemp(prefix='tiktok_make_')
    link = os.path.join(work, 'master' + os.path.splitext(src)[1].lower())
    try:
        os.link(src, link)          # cheap, and keeps ffmpeg's movie= filter free of path escaping
    except OSError:
        shutil.copy2(src, link)
    warnings = []      # repeated in the final status, which is all the Resolve window shows
    try:
        m = measure(fp, link, work)
        if m:
            print(f"Master: {v['width']}x{v['height']} {fps_of(v):.2f} fps, {duration:.1f} s, "
                  f"mean Y' {m['mean']:.2f}", flush=True)
            # Grade J's gain 2.2 was tuned on a dark edit (mean 0.19). J+ (--shoulder) and --rolloff
            # already keep bright edits from blowing out, so only a dark edit warns with those.
            bright, dark = m['mean'] > 0.45, m['mean'] < 0.12
            if o.route != 'sdr' and o.natural is None and (dark or (bright and not o.rolloff and not o.shoulder)):
                fix = ('use grade J+ (--shoulder 0.65 --sat 1.15) or a lower --gain' if bright
                       else f"try --gain {min(2.6, 0.42 / max(m['mean'], 0.01)):.1f}")
                warnings.append(
                    f"Brightness: this master's mean level is {m['mean']:.2f} (the HDR grade was tuned on 0.19), "
                    f"so it may look {'blown out' if bright else 'dark'}. Check it on a phone first, or {fix}.")
                print('  WARNING: ' + warnings[-1], flush=True)

        if o.route != 'sdr' and o.natural is not None:
            white = natural_nits(o.natural)
            write_natural_lut(os.path.join(work, NATURAL_LUT), white, pq=o.route == 'hdr10')
            print(f'Natural grade, intensity {o.natural}: SDR white at {white} nits', flush=True)
        if o.route == 'hdr10':
            write_hlg_to_pq_lut(os.path.join(work, PQ_LUT))
            o.max_cll, o.max_fall = content_light(ff, o, link, work, status)
            print(f'HDR10: MaxCLL {o.max_cll} nits, MaxFALL {o.max_fall} nits'
                  + (' (encoding on the CPU: NVENC can\'t write HDR10 metadata)' if o.gpu else ''), flush=True)
            o.gpu = False
        if o.gpu and not nvenc_works(ff, 'h264_nvenc' if o.route == 'sdr' else 'hevc_nvenc'):
            print('No NVIDIA GPU encoder available (NVENC), so encoding on the CPU instead.', flush=True)
            o.gpu = False
        ext = '.h264' if o.route == 'sdr' else '.hevc'
        vid = os.path.join(work, 'video' + ext)
        run_ffmpeg(ff, ['-i', os.path.basename(link), '-filter_complex', video_filter(o, v['width'], v['height']),
                        '-map', '[v]', '-an'] + encoder_args(o) + ['-f', ext[1:], os.path.basename(vid)],
                   work, status, 'Encoding video' + (' (GPU)' if o.gpu else ''), duration)

        if o.route == 'hdr':
            cfg = dv_config(fp, vid, work, status)
            with open(os.path.join(work, 'dv.json'), 'w') as fh:
                json.dump(cfg, fh)
            status(f"Dolby Vision: {len(cfg['shots'])} shots over {cfg['length']} frames")
            run([dovi, 'generate', '-j', 'dv.json', '-o', 'RPU.bin'], cwd=work)
            run([dovi, 'inject-rpu', '-i', os.path.basename(vid), '--rpu-in', 'RPU.bin', '-o', 'video_dv.hevc'], cwd=work)
            vid = os.path.join(work, 'video_dv.hevc')

        aud = None
        if has_audio:
            status('Encoding audio')
            aud = os.path.join(work, 'audio.m4a')
            run([ff, '-hide_banner', '-loglevel', 'error', '-y', '-i', os.path.basename(link), '-vn', '-map', '0:a:0',
                 '-c:a', 'aac', '-b:a', f'{o.audio_kbps}k', '-ar', '48000', os.path.basename(aud)], cwd=work)

        os.makedirs(o.out_dir, exist_ok=True)
        base = o.name or os.path.splitext(os.path.basename(src))[0]
        tag = {'hdr': 'HDR', 'hdr10': 'HDR10'}.get(o.route, 'SDR')
        status('Packaging')
        dst = os.path.join(o.out_dir, f'{base} [{tag}].mp4')
        mux(mp4box, vid, aud, os.path.join(work, 'out.mp4'), o, work)
        shutil.move(os.path.join(work, 'out.mp4'), dst)

        status('Checking the file')
        report = [check(fp, dst, o.route)]
        for r in report:
            print(f"  {r['file']}: {r['res']} {r['fps']} fps {r['codec']} {r['kbps']} kbps, transfer {r['transfer']}, "
                  f"DV {'yes' if r['dolby_vision'] else 'no'}, audio tracks {r['audio_tracks']}, "
                  f"{r['size_mb']} MB"
                  + (f"  PROBLEM: {'; '.join(r['problems'])}" if r['problems'] else ''), flush=True)
        if o.json:
            print(json.dumps(report, indent=1))
        warnings += [f"{r['file']}: {'; '.join(r['problems'])}" for r in report if r['problems']]
        status('Done.\n' + '\n'.join(f"{r['file']}  ({r['size_mb']:.0f} MB)" for r in report)
               + ''.join(f'\n\nWARNING: {w}' for w in warnings))
        return report
    finally:
        if not o.keep_work:
            shutil.rmtree(work, ignore_errors=True)


def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('master')
    ap.add_argument('--route', choices=['sdr', 'hdr', 'hdr10'], default='sdr',
                    help='sdr: H.264 Rec.709; hdr: HLG + Dolby Vision 8.4; hdr10: PQ + HDR10 metadata, no Dolby Vision')
    ap.add_argument('--res', type=int, choices=[720, 1080, 1440, 2160], help='short side; default: keep')
    ap.add_argument('--fps', type=int, help='default: the master\'s, rounded')
    ap.add_argument('--mbps', type=int, default=50)
    # GPU is the default: in a 4K test at 28 Mbps NVENC matched x264/x265 within 0.2 VMAF and ran
    # about 3x faster than x265 fast.
    ap.add_argument('--cpu', dest='gpu', action='store_false', help='x264/x265 (fast) instead of NVENC')
    ap.add_argument('--gpu', dest='gpu', action='store_true', default=True, help=argparse.SUPPRESS)
    ap.add_argument('--gain', type=float, default=GAIN, help='HDR grade gain (grade J: 2.2)')
    ap.add_argument('--sat', type=float, default=SAT, help='HDR grade saturation (grade J: 1.3)')
    ap.add_argument('--rolloff', type=float, help='HDR grade: highlight roll-off curve of strength k instead of '
                                                  'the linear --gain (no clipping; k 1.0 soft, 1.5 medium, 2.0 strong)')
    ap.add_argument('--shoulder', type=float, help='HDR grade: keep the linear --gain up to this output level '
                                                   '(0-1), then bend into peak instead of clipping (J+: 0.65)')
    ap.add_argument('--natural', type=int, nargs='?', const=50, metavar='0-100',
                    help="HDR without a grade: keeps the edit's own colors and contrast and only makes it brighter "
                         '(0 = as bright as SDR, 100 = whites at 1000 nits; default 50). Replaces the grade options')
    ap.add_argument('--assume-sdr', action='store_true',
                    help='the master is SDR even though it is tagged HDR (otherwise HDR masters are refused)')
    ap.add_argument('--audio-kbps', type=int, default=320)
    ap.add_argument('--no-audio', action='store_true')
    ap.add_argument('--out-dir', default=os.path.join(
        os.path.expanduser('~'), 'Movies' if sys.platform == 'darwin' else 'Videos', 'TikTok'))
    ap.add_argument('--name')
    ap.add_argument('--status-file', help='write the latest status line here (for the Resolve script)')
    ap.add_argument('--keep-work', action='store_true')
    ap.add_argument('--json', action='store_true')
    o = ap.parse_args(argv)
    if o.natural is not None:
        if not 0 <= o.natural <= 100:
            ap.error('--natural goes from 0 to 100')
        if o.route == 'sdr':
            ap.error('--natural is an HDR look; add --route hdr or --route hdr10')
        if o.shoulder or o.rolloff or o.gain != GAIN or o.sat != SAT:
            ap.error("--natural can't be combined with --gain, --sat, --shoulder or --rolloff")
    return o


if __name__ == '__main__':
    opts = parse(sys.argv[1:])
    try:
        make(opts)
    except Fail as e:
        Status(opts.status_file)(f'Error: {e}')
        sys.exit(1)
