# pointfulness-upload-kit, by @pointfulness (https://www.tiktok.com/@pointfulness)
# Copyright (C) 2026 pointfulness
# Licensed under the GNU General Public License v3.0 or later. See LICENSE.
"""
Upload Export for DaVinci Resolve
---------------------------------
Renders the current timeline (or its In/Out range) at high quality, then
encodes an upload-ready MP4 with ffmpeg: 10-bit HDR10 (colours converted from
Rec.709, not just relabelled), standard SDR, or the TikTok route (SDR, HLG +
Dolby Vision, or HDR10, through tiktok_make.py), with optional vertical
framing, resolution, frame rate and bitrate. Your last settings are saved.

Install: copy this file into Resolve's Scripts/Utility folder (see the README),
then run it from Workspace > Scripts > Upload Export.
"""

# ============================== SETTINGS ==============================
# Default save folder (the window lets you pick another; it's remembered).
EXPORT_DIR = ""             # blank = <home>/Videos/TikTok (macOS: ~/Movies/TikTok)

# Folder containing ffmpeg and ffprobe. Blank = find them on PATH.
TOOLS_DIR = ""

# x265 / x264 speed/quality trade-off for the final encode.
ENCODER_PRESET = "medium"

# The "TikTok" colour choices hand the master to tiktok_make.py from this repo.
# Set ENGINE_SCRIPT to its full path, or set the TIKTOK_UPLOAD_KIT environment
# variable to the repo folder. ENGINE_PYTHON blank = python3 / python on PATH.
ENGINE_SCRIPT = ""
ENGINE_PYTHON = ""
# =====================================================================

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile

IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0


def _tool(name):
    exe = name + (".exe" if IS_WIN else "")
    if TOOLS_DIR:
        return os.path.join(TOOLS_DIR, exe)
    return shutil.which(name) or exe


def _config_dir():
    if IS_WIN:
        return os.environ.get("APPDATA") or os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support")
    return os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")


EXPORT_DIR = EXPORT_DIR or os.path.join(os.path.expanduser("~"), "Movies" if sys.platform == "darwin" else "Videos",
                                        "TikTok")
FFMPEG_EXE = _tool("ffmpeg")
FFPROBE_EXE = _tool("ffprobe")
if not ENGINE_SCRIPT and os.environ.get("TIKTOK_UPLOAD_KIT"):
    ENGINE_SCRIPT = os.path.join(os.environ["TIKTOK_UPLOAD_KIT"], "tiktok_make.py")
ENGINE_PYTHON = ENGINE_PYTHON or shutil.which("python3") or shutil.which("python") or ""
PREFS_FILE = os.path.join(_config_dir(), "resolve-upload-export.json")

# How SDR colours become HDR: Rec.709 (gamma 2.4) is converted into BT.2020/PQ.
# Each look is (white_nits, peak_nits, saturation), or None for standard SDR:
#   white_nits  brightness of mid/upper tones (203 = standard HDR reference white)
#   peak_nits   where your timeline's brightest white ends up; above white_nits the
#               highlights get stretched upward while shadows and midtones barely move
#   saturation  1.0 = accurate; higher pushes colours past Rec.709 into the wider
#               BT.2020 range that HDR phone screens can show
COLOR_CHOICES = ["HDR - Bright (accurate colors)", "HDR - Vivid (punchier colors, brighter highlights)",
                 "HDR - Extra Vivid (max pop)", "HDR - Natural (accurate colors)", "Standard SDR (no HDR)",
                 "TikTok - SDR (H.264)", "TikTok - HDR (HLG + Dolby Vision)",
                 "TikTok - HDR10 (PQ, no Dolby Vision)"]   # grade picked in the HDR grade row
COLOR_LOOKS = [(300, 300, 1.0), (280, 800, 1.25), (300, 1000, 1.45), (203, 203, 1.0), None, "sdr", "hdr", "hdr10"]
# HDR10 static metadata for the "HDR - ..." looks: a P3-D65 mastering display at 1000 nits, and
# content light from the look itself (MaxCLL = its peak, MaxFALL at most its white level).
MASTER_DISPLAY = "G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)"
# Frame choices, in the engine's names.
ENGINE_FRAMES = ["keep", "blur", "stretch2x", "fill"]

# TikTok HDR routes only: the grade on top of the timeline. J's linear gain clips everything
# above 1/gain to flat white and its sat 1.3 over-pushes reds/oranges (on one bright edit: 15% of
# pixels flat white, 5% of warm pixels pinned near-pure). A lower roll-off curve fixed that but
# lost the pop, so J+ keeps J's gain up to 65% of peak and only bends the top, with sat 1.15:
# same edit, mean 0.57 (J 0.58), flat white 5.6%, pinned reds 0.7%.
# Entries: (gain, sat, rolloff k, shoulder knee).
GRADE_CHOICES = ["J - punchy, clips highlights (gain 2.2, sat 1.3)",
                 "J+ - J brightness, soft whites (shoulder 0.65, sat 1.15)",
                 "J+ brighter whites (shoulder 0.70, sat 1.2)",
                 "Roll-off medium - dimmer, no clipping (k 1.5, sat 1.2)"]
GRADES = [(2.2, 1.3, None, None), (2.2, 1.15, None, 0.65), (2.2, 1.2, None, 0.70), (2.2, 1.2, 1.5, None)]

# TikTok routes only. HDR10 always encodes on the CPU (NVENC can't write HDR10 metadata).
ENCODER_CHOICES = ["CPU (slower, same quality)", "GPU - NVENC (fast, default; HDR10 uses CPU)"]

FRAME_CHOICES = ["Keep as is", "Vertical 1080x1920, blurred background",
                 "Vertical, stretched 2x tall (black bars)", "Vertical, stretched to fill 9:16"]
FRAME_FILTERS = [
    None,
    "[0:v]split[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
    "boxblur=30:2,eq=brightness=-0.05[bg];[b]scale=1080:1920:force_original_aspect_ratio=decrease[fg];"
    "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v]",
    # fit to 1080 wide, double the height (16:9 -> 1080x1216), centre on black 1080x1920
    "[0:v]scale=1080:'min(1920,trunc(2160*ih/iw/2)*2)',pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,setsar=1[v]",
    "[0:v]scale=1080:1920,setsar=1[v]",
]

# Resolution = size of the short side (1080 -> 1920x1080 or 1080x1920).
RES_CHOICES = ["Same as timeline", "720p", "1080p", "1440p", "4K (2160p)"]
RES_SHORT_SIDE = [None, 720, 1080, 1440, 2160]

FPS_CHOICES = ["Same as timeline", "60", "30", "24"]
FPS_VALUES = [None, 60, 30, 24]

# Untouched TikTok posts checked with tiktok_check.py served about 22-30 Mbps, one 77.7 Mbps.
BITRATE_CHOICES = ["10 Mbps", "15 Mbps", "20 Mbps", "30 Mbps", "40 Mbps",
                   "50 Mbps (TikTok target)", "80 Mbps"]
BITRATES = [10, 15, 20, 30, 40, 50, 80]

SDR_CODEC_CHOICES = ["H.264 (most compatible)", "H.265 / HEVC (smaller)"]   # HDR is always HEVC

AUDIO_CHOICES = ["AAC 320 kbps", "AAC 192 kbps", "No audio"]
AUDIO_KBPS = [320, 192, None]

DEFAULTS = {"frame": 0, "color": 0, "res": 0, "fps": 0, "bitrate": 5, "sdr_codec": 0, "audio": 0,
            "keep_sdr": False, "folder": EXPORT_DIR, "encoder": 1, "test_copies": False, "grade": 1}

# Intermediate render codecs, best first (matched against Resolve's codec names)
INTERMEDIATE_PREFS = [("mov", "ProRes 422 HQ"), ("mov", "DNxHR HQX"), ("mov", "DNxHR HQ"),
                      ("mov", "DNxHR SQ"), ("mp4", "H.264"), ("mov", "H.264")]

# --- Resolve objects (injected when run from the Scripts menu) ---
try:
    resolve
except NameError:
    import DaVinciResolveScript as dvr
    resolve = dvr.scriptapp("Resolve")
try:
    bmd
except NameError:
    import DaVinciResolveScript as bmd

fusion = resolve.Fusion()
ui = fusion.UIManager
disp = bmd.UIDispatcher(ui)


# ----------------------------- helpers -------------------------------

class UserError(Exception):
    pass


def probe_duration(path):
    r = subprocess.run([FFPROBE_EXE, "-v", "error", "-show_entries", "format=duration",
                        "-of", "json", path], capture_output=True, creationflags=CREATE_NO_WINDOW)
    data = json.loads(r.stdout.decode("utf-8", "replace") or "{}")
    return float(data.get("format", {}).get("duration") or 0)


def safe_name(text):
    return re.sub(r'[<>:"/\\|?*]+', "_", text).strip().rstrip(".") or "Export"


def unique_path(folder, base, ext):
    path = os.path.join(folder, base + ext)
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, "%s (%d)%s" % (base, n, ext))
        n += 1
    return path


def load_prefs():
    prefs = dict(DEFAULTS)
    try:
        with open(PREFS_FILE, encoding="utf-8") as fh:
            prefs.update(json.load(fh))
    except (OSError, ValueError):
        pass
    return prefs


def save_prefs(prefs):
    try:
        with open(PREFS_FILE, "w", encoding="utf-8") as fh:
            json.dump(prefs, fh, indent=2)
    except OSError:
        pass


HDR_TAGS = "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc:range=tv"
SDR_TAGS = "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"


LUT_SIZE = 65
REC709_TO_2020 = ((0.6274, 0.3293, 0.0433), (0.0691, 0.9195, 0.0114), (0.0164, 0.0880, 0.8956))


def pq_encode(nits):
    m1, m2, c1, c2, c3 = 0.1593017578125, 78.84375, 0.8359375, 18.8515625, 18.6875
    y = max(nits, 0.0) / 10000.0
    yp = y ** m1
    return ((c1 + c2 * yp) / (1 + c3 * yp)) ** m2


def write_sdr_to_pq_lut(path, look):
    """3D LUT: Rec.709 gamma 2.4 RGB -> BT.2020 PQ RGB for a (white, peak, saturation) look."""
    white, peak, sat = look
    boost = peak / float(white) - 1     # highlight expansion: L=1 -> peak nits, mids ~unchanged
    n = LUT_SIZE
    curve = [(i / (n - 1)) ** 2.4 for i in range(n)]
    rows = ["LUT_3D_SIZE %d" % n]
    for b in range(n):          # .cube order: red changes fastest
        for g in range(n):
            for r in range(n):
                lin = (curve[r], curve[g], curve[b])
                rgb = [sum(m * c for m, c in zip(row, lin)) for row in REC709_TO_2020]
                y = 0.2627 * rgb[0] + 0.6780 * rgb[1] + 0.0593 * rgb[2]
                if sat != 1.0:      # saturate in linear BT.2020, keeping luminance
                    rgb = [max(y + sat * (c - y), 0.0) for c in rgb]
                gain = white * (1 + boost * min(y, 1.0) ** 4)
                rows.append("%.6f %.6f %.6f" % tuple(pq_encode(gain * c) for c in rgb))
    with open(path, "w") as fh:
        fh.write("\n".join(rows) + "\n")


def hdr_color_chain(look, work_dir):
    """Filter chain that converts Resolve's Rec.709 frames into HDR10."""
    name = "sdr_to_pq_%d_%d_%d.cube" % (look[0], look[1], round(look[2] * 100))   # ffmpeg runs with cwd=work_dir
    if not os.path.isfile(os.path.join(work_dir, name)):
        write_sdr_to_pq_lut(os.path.join(work_dir, name), look)
    return ("scale=in_color_matrix=bt709:in_range=tv,format=gbrp16le,lut3d=file=%s:interp=tetrahedral,"
            "scale=out_color_matrix=bt2020:out_range=tv,format=yuv420p10le,%s" % (name, HDR_TAGS))


def video_map(opts, color_chain):
    """-map/-filter_complex args: framing -> resolution -> frame rate -> colour.

    Resolve's ProRes frames carry their own BT.709 colour tags, which newer ffmpeg
    builds prefer over -color_* options, so the frames themselves get relabelled
    (setparams changes the labels only, never the pixels).
    """
    post = []
    if opts["short_side"]:
        s = opts["short_side"]
        post.append("scale=w='if(gte(iw,ih),-2,%d)':h='if(gte(iw,ih),%d,-2)':flags=lanczos" % (s, s))
    if opts["fps"]:
        post.append("fps=%d" % opts["fps"])
    post += ["setsar=1", color_chain]
    frame = opts["frame_filter"]
    head = "[0:v:0]" if not frame else frame[:-len("[v]")] + "[f];[f]"
    args = ["-filter_complex", head + ",".join(post) + "[v]", "-map", "[v]"]
    if opts["audio_kbps"]:
        args += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "%dk" % opts["audio_kbps"], "-ar", "48000"]
    return args + ["-write_tmcd", "0"]


def rate_args(mbps):
    return ["-b:v", "%dM" % mbps, "-maxrate", "%dM" % int(mbps * 4 / 3), "-bufsize", "%dM" % (mbps * 2)]


def hdr_args(src, dst, opts, progress_file):
    """ffmpeg command: 10-bit HEVC HDR10 (Main 10, with mastering-display and content-light
    metadata), colours converted from Rec.709. Was 8-bit until 12/4/26, which bands in PQ."""
    work_dir = os.path.dirname(os.path.abspath(progress_file))
    white, peak, _ = opts["look"]
    return [FFMPEG_EXE, "-hide_banner", "-loglevel", "error", "-y", "-nostats", "-progress", progress_file,
            "-i", src] + video_map(opts, hdr_color_chain(opts["look"], work_dir)) + [
            "-c:v", "libx265", "-preset", ENCODER_PRESET, "-profile:v", "main10"] + rate_args(opts["mbps"]) + [
            "-pix_fmt", "yuv420p10le", "-tag:v", "hvc1",
            "-x265-params", "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:"
                            "hdr10=1:hdr10-opt=1:master-display=%s:max-cll=%d,%d:repeat-headers=1:log-level=error"
                            % (MASTER_DISPLAY, peak, min(white, peak)),
            "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
            "-color_range", "tv", "-movflags", "+faststart", dst]


def sdr_args(src, dst, opts, progress_file):
    """ffmpeg command: standard Rec.709 SDR in H.264 or HEVC."""
    if opts["sdr_hevc"]:
        codec = ["-c:v", "libx265", "-preset", ENCODER_PRESET, "-tag:v", "hvc1",
                 "-x265-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709:range=limited:log-level=error"]
    else:
        codec = ["-c:v", "libx264", "-preset", ENCODER_PRESET]
    return [FFMPEG_EXE, "-hide_banner", "-loglevel", "error", "-y", "-nostats", "-progress", progress_file,
            "-i", src] + video_map(opts, SDR_TAGS) + codec + rate_args(opts["mbps"]) + [
            "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-colorspace", "bt709", "-color_range", "tv", "-movflags", "+faststart", dst]


def engine_args(src, dst, opts, progress_file):
    """The maker engine on the rendered master; it writes its status to progress_file."""
    cmd = [ENGINE_PYTHON, "-I", "-X", "utf8", ENGINE_SCRIPT, src, "--route", opts["look"],
           "--variants", "A,B" if opts["test_copies"] else "A",
           "--mbps", str(opts["mbps"]),
           "--frame", ENGINE_FRAMES[opts["frame"]], "--out-dir", opts["folder"], "--name", opts["name"],
           "--status-file", progress_file]
    if opts["look"] in ("hdr", "hdr10"):
        gain, sat, rolloff, shoulder = opts["grade"]
        cmd += ["--gain", "%g" % gain, "--sat", "%g" % sat] + (["--rolloff", "%g" % rolloff] if rolloff else []) \
            + (["--shoulder", "%g" % shoulder] if shoulder else [])
    if opts["short_side"]:
        cmd += ["--res", str(opts["short_side"])]
    if opts["fps"]:
        cmd += ["--fps", str(opts["fps"])]
    if not opts["gpu"]:
        cmd.append("--cpu")
    cmd += ["--audio-kbps", str(opts["audio_kbps"])] if opts["audio_kbps"] else ["--no-audio"]
    return cmd


# ---------------------------- export job -----------------------------

def mark_range(timeline):
    """Timeline In/Out as absolute (in, out) frames, or None if not both set."""
    try:
        marks = timeline.GetMarkInOut() or {}
    except Exception:
        return None
    m = marks.get("video") or marks.get("audio") or {}
    if "in" not in m or "out" not in m:
        return None
    start = int(timeline.GetStartFrame() or 0)
    a, b = int(m["in"]), int(m["out"])
    if a < start:            # some versions report frames relative to timeline start
        a, b = a + start, b + start
    return (a, b) if b > a else None


class Export:
    """Resolve render -> ffmpeg encode (-> optional SDR copy), polled by a UI timer."""

    def __init__(self, project, timeline, opts):
        self.project = project
        self.timeline = timeline
        self.opts = opts
        self.work = tempfile.mkdtemp(prefix="resolve_upload_")
        self.job_id = None
        self.proc = None
        self.phase = None
        self.master = None
        self.duration = 0
        self.queue = []          # remaining (label, args_fn, dst) ffmpeg passes
        self.current = None
        self.outputs = []
        self.prev_page = None

    # -- phase 1: Resolve render --
    def _pick_codec(self):
        formats = self.project.GetRenderFormats() or {}
        for fmt, wanted in INTERMEDIATE_PREFS:
            if fmt not in formats.values():
                continue
            codecs = self.project.GetRenderCodecs(fmt) or {}
            for desc, codec in codecs.items():
                if wanted.lower() in desc.lower():
                    return fmt, codec, desc
        raise UserError("Couldn't find a high-quality render codec (ProRes, DNxHR or H.264).")

    def start(self):
        fmt, codec, desc = self._pick_codec()
        self.prev_page = resolve.GetCurrentPage()
        resolve.OpenPage("deliver")
        if not self.project.SetCurrentRenderFormatAndCodec(fmt, codec):
            raise UserError("Resolve rejected the render format %s / %s." % (fmt, desc))
        rng = mark_range(self.timeline)
        render = {"SelectAllFrames": True} if not rng else {"MarkIn": rng[0], "MarkOut": rng[1]}
        render.update({
            "TargetDir": self.work,
            "CustomName": "master",
            "ExportVideo": True,
            "ExportAudio": True,
        })
        ok = self.project.SetRenderSettings(render)
        if not ok:
            raise UserError("Resolve rejected the render settings.")
        has_subs = (self.timeline.GetTrackCount("subtitle") or 0) > 0
        self.project.SetRenderSettings({
            "ExportSubtitle": has_subs,
            "SubtitleFormat": "BurnIn",
        })
        self.job_id = self.project.AddRenderJob()
        if not self.job_id:
            raise UserError("Couldn't add a render job. Is a timeline open on the Deliver page?")
        if not self.project.StartRendering([self.job_id]):
            raise UserError("Resolve couldn't start rendering.")
        self.phase = "render"
        what = "In/Out range" if rng else "whole timeline"
        return "Rendering %s (%s)..." % (what, desc)

    def _poll_render(self):
        if self.project.IsRenderingInProgress():
            status = self.project.GetRenderJobStatus(self.job_id) or {}
            return "Rendering timeline... %s%%" % int(status.get("CompletionPercentage") or 0)
        status = self.project.GetRenderJobStatus(self.job_id) or {}
        if status.get("JobStatus") not in (None, "Complete"):
            raise UserError("Resolve render ended with status: %s" % status.get("JobStatus"))
        files = [os.path.join(self.work, f) for f in os.listdir(self.work)
                 if os.path.splitext(f)[1].lower() in (".mov", ".mp4", ".mxf")]
        if not files:
            raise UserError("Render finished but no file was found.")
        self.master = max(files, key=os.path.getsize)
        self.duration = probe_duration(self.master)
        self._cleanup_job()

        folder, name = self.opts["folder"], self.opts["name"]
        os.makedirs(folder, exist_ok=True)
        if isinstance(self.opts["look"], str):       # TikTok route: the engine does the rest
            self.queue = [("TikTok engine", engine_args, folder)]
        elif self.opts["look"] is None:
            self.queue = [("Encoding", sdr_args, unique_path(folder, name, ".mp4"))]
        else:
            self.queue = [("Encoding HDR", hdr_args, unique_path(folder, name, ".mp4"))]
            if self.opts["keep_sdr"]:
                self.queue.append(("Encoding SDR copy", sdr_args, unique_path(folder, name + " (SDR)", ".mp4")))
        return self._next_pass()

    # -- phase 2: ffmpeg passes --
    def _next_pass(self):
        if not self.queue:
            self.phase = "done"
            return None
        label, args_fn, dst = self.queue.pop(0)
        self.current = (label, dst, os.path.join(self.work, "progress.txt"))
        if os.path.exists(self.current[2]):
            os.remove(self.current[2])
        # stderr goes to a file: an unread pipe fills up and freezes ffmpeg
        log = open(os.path.join(self.work, "ffmpeg.log"), "wb")
        try:
            self.proc = subprocess.Popen(args_fn(self.master, dst, self.opts, self.current[2]),
                                         cwd=self.work, stdout=subprocess.DEVNULL, stderr=log,
                                         stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
                                         start_new_session=not IS_WIN)
        finally:
            log.close()
        self.phase = "encode"
        return label + "..."

    def _poll_engine(self):
        label, folder, progress = self.current
        try:
            with open(progress, encoding="utf-8", errors="replace") as fh:
                text = fh.read().strip()
        except OSError:
            text = ""
        if self.proc.poll() is None:
            return text or None
        if self.proc.returncode != 0 or not text.startswith("Done."):
            raise UserError(text or "The TikTok engine failed (exit code %d)." % self.proc.returncode)
        body, _, _ = text.partition("\n\nWARNING: ")
        # The engine's warnings (e.g. an HDR brightness mismatch) go on the final message.
        self.warnings = ["WARNING: " + w.strip() for w in text.split("\n\nWARNING: ")[1:]]
        names = [l.rsplit("  (", 1)[0] for l in body.splitlines()[1:] if l.strip()]
        self.outputs += [os.path.join(folder, n) for n in names if os.path.isfile(os.path.join(folder, n))]
        return self._next_pass()

    def _poll_encode(self):
        label, dst, progress = self.current
        if label == "TikTok engine":
            return self._poll_engine()
        if self.proc.poll() is None:
            try:
                with open(progress, encoding="utf-8", errors="replace") as fh:
                    times = re.findall(r"out_time_us=(\d+)", fh.read())
                if times and self.duration:
                    return "%s... %.0f%%" % (label, min(100.0, int(times[-1]) / 1e6 / self.duration * 100))
            except OSError:
                pass
            return None
        if self.proc.returncode != 0:
            try:
                with open(os.path.join(self.work, "ffmpeg.log"), encoding="utf-8", errors="replace") as fh:
                    err = fh.read().strip().splitlines()
            except OSError:
                err = []
            raise UserError("ffmpeg failed: " + (err[-1] if err else "exit code %d" % self.proc.returncode))
        self.outputs.append(dst)
        return self._next_pass()

    def poll(self):
        """Returns (status_text_or_None, finished_bool)."""
        if self.phase == "render":
            status = self._poll_render()
        elif self.phase == "encode":
            status = self._poll_encode()
        else:
            status = None
        return status, self.phase == "done"

    # -- teardown --
    def _cleanup_job(self):
        if self.job_id:
            try:
                self.project.DeleteRenderJob(self.job_id)
            except Exception:
                pass
            self.job_id = None
        if self.prev_page and self.prev_page != "deliver":
            resolve.OpenPage(self.prev_page)
            self.prev_page = None

    def cancel(self):
        if self.phase == "render" and self.project.IsRenderingInProgress():
            self.project.StopRendering()
        if self.proc and self.proc.poll() is None:
            # the whole process tree: the TikTok engine runs its own ffmpeg, which must stop too
            if IS_WIN:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                               capture_output=True, creationflags=CREATE_NO_WINDOW)
            else:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except OSError:
                    self.proc.kill()
            self.proc.wait()
            if self.current and os.path.isfile(self.current[1]):   # a folder for the TikTok engine
                os.remove(self.current[1])
        self._cleanup_job()

    def cleanup(self):
        shutil.rmtree(self.work, ignore_errors=True)


# -------------------------------- UI ---------------------------------

def label(text):
    return ui.Label({"Text": text, "Weight": 0, "MinimumSize": [80, 0]})


def combo_row(text, cid):
    return ui.HGroup({"Weight": 0}, [label(text), ui.ComboBox({"ID": cid})])


win = disp.AddWindow(
    {"ID": "UEWin", "WindowTitle": "Upload Export", "Geometry": [420, 280, 640, 550]},
    ui.VGroup({"Spacing": 8}, [
        ui.Label({"ID": "Timeline", "Text": "", "Weight": 0, "WordWrap": True}),
        ui.HGroup({"Weight": 0}, [label("File name"), ui.LineEdit({"ID": "Name"}),
                                  ui.Label({"Text": ".mp4", "Weight": 0})]),
        ui.HGroup({"Weight": 0}, [label("Save to"), ui.LineEdit({"ID": "Folder"}),
                                  ui.Button({"ID": "Browse", "Text": "Browse...", "Weight": 0})]),
        combo_row("Frame", "Frame"),
        combo_row("Color", "Color"),
        combo_row("HDR grade", "Grade"),
        combo_row("Resolution", "Res"),
        combo_row("Frame rate", "Fps"),
        combo_row("Bitrate", "Bitrate"),
        combo_row("SDR codec", "SdrCodec"),
        combo_row("Audio", "Audio"),
        combo_row("Encoder", "Encoder"),
        ui.CheckBox({"ID": "KeepSdr", "Text": "Also save an SDR copy (HDR exports only)", "Weight": 0}),
        ui.CheckBox({"ID": "TestCopies", "Text": "TikTok: also make test copy B (second audio track)",
                     "Weight": 0}),
        ui.HGroup({"Weight": 0}, [
            ui.Button({"ID": "OpenFolder", "Text": "Open folder", "Weight": 0, "MinimumSize": [110, 28]}),
            ui.Label({"Text": "", "Weight": 1}),
            ui.Button({"ID": "Go", "Text": "Export", "Weight": 0, "MinimumSize": [120, 28]}),
        ]),
        ui.Label({"ID": "Status", "Text": "Ready.", "WordWrap": True, "Weight": 1,
                  "Alignment": {"AlignTop": True, "AlignLeft": True}}),
    ]))
items = win.GetItems()

COMBOS = [("Frame", FRAME_CHOICES, "frame"), ("Color", COLOR_CHOICES, "color"), ("Res", RES_CHOICES, "res"),
          ("Fps", FPS_CHOICES, "fps"), ("Bitrate", BITRATE_CHOICES, "bitrate"),
          ("SdrCodec", SDR_CODEC_CHOICES, "sdr_codec"), ("Audio", AUDIO_CHOICES, "audio"),
          ("Encoder", ENCODER_CHOICES, "encoder"), ("Grade", GRADE_CHOICES, "grade")]
CONTROLS = [c[0] for c in COMBOS] + ["Name", "Folder", "Browse", "KeepSdr", "TestCopies"]

prefs = load_prefs()
for cid, choices, key in COMBOS:
    for text in choices:
        items[cid].AddItem(text)
    idx = prefs.get(key, DEFAULTS[key])
    items[cid].CurrentIndex = idx if isinstance(idx, int) and 0 <= idx < len(choices) else DEFAULTS[key]
items["KeepSdr"].Checked = bool(prefs.get("keep_sdr"))
items["TestCopies"].Checked = bool(prefs.get("test_copies"))
items["Folder"].Text = prefs.get("folder") or EXPORT_DIR

state = {"job": None, "busy": False}


def current_prefs():
    p = {key: int(items[cid].CurrentIndex) for cid, _, key in COMBOS}
    p["keep_sdr"] = bool(items["KeepSdr"].Checked)
    p["test_copies"] = bool(items["TestCopies"].Checked)
    p["folder"] = items["Folder"].Text.strip() or EXPORT_DIR
    return p


def current_project_timeline():
    project = resolve.GetProjectManager().GetCurrentProject()
    timeline = project.GetCurrentTimeline() if project else None
    return project, timeline


def describe_timeline(set_name=False):
    project, timeline = current_project_timeline()
    if not timeline:
        items["Timeline"].Text = "No timeline open. Open the timeline you want to export."
        return
    w = int(timeline.GetSetting("timelineResolutionWidth") or 0)
    h = int(timeline.GetSetting("timelineResolutionHeight") or 0)
    fps = timeline.GetSetting("timelineFrameRate")
    span = "In/Out range" if mark_range(timeline) else "whole timeline (no In/Out set)"
    items["Timeline"].Text = "Timeline: %s - %dx%d @ %s fps - %s" % (timeline.GetName(), w, h, fps, span)
    if set_name:
        items["Name"].Text = safe_name(timeline.GetName())


def set_status(text):
    items["Status"].Text = text


def set_running(running):
    items["Go"].Text = "Cancel" if running else "Export"
    for cid in CONTROLS:
        items[cid].Enabled = not running


def finish(message):
    job = state["job"]
    state["job"] = None
    timer.Stop()
    if job:
        job.cleanup()
    set_running(False)
    set_status(message)


def on_tick(ev):
    job = state["job"]
    if not job or state["busy"]:
        return
    state["busy"] = True
    try:
        status, done = job.poll()
        if status:
            set_status(status)
        if done:
            lines = ["%s  (%.0f MB)" % (os.path.basename(p), os.path.getsize(p) / 1e6) for p in job.outputs]
            finish("Done.\n" + "\n".join(lines + ["\n" + w for w in getattr(job, "warnings", [])]))
    except UserError as e:
        job.cancel()
        finish(str(e))
    except Exception as e:  # keep the window alive on unexpected errors
        job.cancel()
        finish("Error: %s" % e)
    finally:
        state["busy"] = False


def on_go(ev):
    if state["job"]:
        state["job"].cancel()
        finish("Cancelled.")
        return
    need = [("ffmpeg", FFMPEG_EXE), ("ffprobe", FFPROBE_EXE)]
    if isinstance(COLOR_LOOKS[int(items["Color"].CurrentIndex)], str):
        need += [("Python (ENGINE_PYTHON)", ENGINE_PYTHON), ("tiktok_make.py (ENGINE_SCRIPT)", ENGINE_SCRIPT)]
    missing = [name for name, path in need if not path or not os.path.isfile(path)]
    if missing:
        set_status("Can't find %s. Check TOOLS_DIR / ENGINE_* at the top of the script." % ", ".join(missing))
        return
    project, timeline = current_project_timeline()
    if not timeline:
        set_status("Open the timeline you want to export first.")
        return
    describe_timeline()
    p = current_prefs()
    save_prefs(p)
    opts = {
        "name": safe_name(items["Name"].Text or timeline.GetName()),
        "folder": p["folder"],
        "frame_filter": FRAME_FILTERS[p["frame"]],
        "look": COLOR_LOOKS[p["color"]],
        "short_side": RES_SHORT_SIDE[p["res"]],
        "fps": FPS_VALUES[p["fps"]],
        "mbps": BITRATES[p["bitrate"]],
        "sdr_hevc": p["sdr_codec"] == 1,
        "audio_kbps": AUDIO_KBPS[p["audio"]],
        "keep_sdr": p["keep_sdr"],
        "frame": p["frame"],
        "gpu": p["encoder"] == 1,
        "test_copies": p["test_copies"],
        "grade": GRADES[p["grade"]],
    }
    job = Export(project, timeline, opts)
    state["job"] = job
    set_running(True)
    try:
        set_status(job.start())
    except UserError as e:
        job.cancel()
        finish(str(e))
        return
    except Exception as e:
        job.cancel()
        finish("Couldn't start the render: %s" % e)
        return
    timer.Start()


def on_browse(ev):
    picked = fusion.RequestDir(items["Folder"].Text or EXPORT_DIR)
    if picked:
        items["Folder"].Text = os.path.normpath(picked)
        save_prefs(current_prefs())


def on_open_folder(ev):
    folder = items["Folder"].Text.strip() or EXPORT_DIR
    os.makedirs(folder, exist_ok=True)
    if IS_WIN:
        os.startfile(folder)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", folder])


def on_close(ev):
    if state["job"]:
        state["job"].cancel()
        state["job"].cleanup()
        state["job"] = None
    else:
        save_prefs(current_prefs())
    timer.Stop()
    disp.ExitLoop()


timer = ui.Timer({"ID": "UETimer", "Interval": 500})
win.On.UETimer.Timeout = on_tick
try:
    disp.On.Timeout = on_tick
except Exception:
    pass
win.On.Go.Clicked = on_go
win.On.Browse.Clicked = on_browse
win.On.OpenFolder.Clicked = on_open_folder
win.On.UEWin.Close = on_close

describe_timeline(set_name=True)
win.Show()
disp.RunLoop()
win.Hide()
