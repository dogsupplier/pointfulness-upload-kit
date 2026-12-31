# pointfulness-upload-kit, by @pointfulness (https://www.tiktok.com/@pointfulness)
# Copyright (C) 2026 pointfulness
# Licensed under the GNU General Public License v3.0 or later. See LICENSE.
"""
Upload Export for DaVinci Resolve
---------------------------------
Renders the current timeline (or its In/Out range) to a high-quality master,
then hands it to tiktok_make.py from this repo: SDR, HDR (HLG + Dolby Vision)
or HDR10, at the resolution, frame rate and bitrate you pick. Your last
settings are saved.

Install: copy this file into Resolve's Scripts/Utility folder (see the README),
then run it from Workspace > Scripts > Upload Export. Free Resolve up to 21.0.x
runs it; from 21.1, Python scripts need Resolve Studio.
"""

# ============================== SETTINGS ==============================
# Default save folder (the window lets you pick another; it's remembered).
EXPORT_DIR = ""             # blank = <home>/Videos/TikTok (macOS: ~/Movies/TikTok)

# Folder containing ffmpeg and ffprobe. Blank = find them on PATH.
TOOLS_DIR = ""

# Full path to tiktok_make.py, or set the TIKTOK_UPLOAD_KIT environment variable
# to this repo's folder. ENGINE_PYTHON blank = python3 / python on PATH.
ENGINE_SCRIPT = ""
ENGINE_PYTHON = ""

# The kit refuses masters that are already HDR. True = your timeline is SDR even though
# Resolve tags its renders as HDR.
ASSUME_SDR = False
# =====================================================================

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile

IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0


# Resolve on macOS starts with a bare PATH (/usr/bin:/bin...), so Homebrew's tools aren't on it.
EXTRA_DIRS = [] if IS_WIN else ["/opt/homebrew/bin", "/usr/local/bin"]


def _which(name):
    return shutil.which(name, path=os.pathsep.join(EXTRA_DIRS + [os.environ.get("PATH", "")])) or ""


def _tool(name):
    exe = name + (".exe" if IS_WIN else "")
    if TOOLS_DIR:
        return os.path.join(TOOLS_DIR, exe)
    return _which(name)


def _config_dir():
    if IS_WIN:
        return os.environ.get("APPDATA") or os.path.expanduser("~")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support")
    return os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")


EXPORT_DIR = EXPORT_DIR or os.path.join(os.path.expanduser("~"), "Movies" if sys.platform == "darwin" else "Videos",
                                        "TikTok")
if not ENGINE_SCRIPT and os.environ.get("TIKTOK_UPLOAD_KIT"):
    ENGINE_SCRIPT = os.path.join(os.environ["TIKTOK_UPLOAD_KIT"], "tiktok_make.py")


def _find_python():
    # Windows: the py launcher first. A bare "python3" / "python" there is often Microsoft Store's
    # WindowsApps shortcut, which opens the Store instead of running anything.
    for name in (["py", "python"] if IS_WIN else ["python3", "python"]):
        hit = _which(name)
        if hit and "windowsapps" not in hit.lower():
            return hit
    return ""


ENGINE_PYTHON = ENGINE_PYTHON or _find_python()
PREFS_FILE = os.path.join(_config_dir(), "resolve-upload-export.json")

# ------------------------------ choices ------------------------------
COLOR_CHOICES = ["SDR (H.264)", "HDR - HLG + Dolby Vision (HEVC)", "HDR10 (HEVC, no Dolby Vision)"]
ROUTES = ["sdr", "hdr", "hdr10"]

# HDR only: how the SDR timeline is lifted into HDR. J is a linear gain 2.2 with saturation 1.3; it
# clips everything above 1/2.2 of the signal to flat white. J+ keeps J's gain up to 65% of peak and
# then bends into peak instead of clipping, with saturation 1.15: about as bright, cleaner whites.
# Natural doesn't grade: it converts the colors properly and only raises the brightness.
GRADE_CHOICES = ["J+ - bright, soft whites (shoulder 0.65, sat 1.15)",
                 "J - punchy, clips highlights (gain 2.2, sat 1.3)",
                 "Natural, soft - your colors, whites at 325 nits",
                 "Natural, medium - your colors, whites at 550 nits",
                 "Natural, bright - your colors, whites at 1000 nits"]
GRADES = [["--gain", "2.2", "--sat", "1.15", "--shoulder", "0.65"], ["--gain", "2.2", "--sat", "1.3"],
          ["--natural", "25"], ["--natural", "50"], ["--natural", "100"]]

# HDR10 always encodes on the CPU: NVENC can't write HDR10's mastering-display / MaxCLL metadata.
ENCODER_CHOICES = ["GPU - NVENC (fast; NVIDIA only, otherwise uses the CPU)", "CPU - x264 / x265 (slower, same quality)"]

# Resolution = size of the short side (1080 -> 1920x1080 or 1080x1920).
RES_CHOICES = ["Same as timeline", "720p", "1080p", "1440p", "4K (2160p)"]
RES_SHORT_SIDE = [None, 720, 1080, 1440, 2160]

FPS_CHOICES = ["Same as timeline", "60", "30", "24"]
FPS_VALUES = [None, 60, 30, 24]

# Untouched TikTok posts checked with tiktok_check.py served about 22-30 Mbps, one 77.7 Mbps.
BITRATE_CHOICES = ["20 Mbps", "30 Mbps", "50 Mbps (recommended)", "80 Mbps"]
BITRATES = [20, 30, 50, 80]

DEFAULTS = {"color": 1, "grade": 0, "encoder": 0, "res": 0, "fps": 0, "bitrate": 2,
            "folder": EXPORT_DIR}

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


def safe_name(text):
    for ch in '<>:"/\\|?*':
        text = text.replace(ch, "_")
    return text.strip().rstrip(".") or "Export"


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


def engine_args(src, opts, status_file):
    """tiktok_make.py on the rendered master; it writes its status to status_file."""
    route = opts["route"]
    cmd = [ENGINE_PYTHON, "-I", "-X", "utf8", ENGINE_SCRIPT, src, "--route", route,
           "--mbps", str(opts["mbps"]),
           "--out-dir", opts["folder"], "--name", opts["name"], "--status-file", status_file]
    if route != "sdr":
        cmd += opts["grade"]
    if ASSUME_SDR:
        cmd.append("--assume-sdr")
    if opts["short_side"]:
        cmd += ["--res", str(opts["short_side"])]
    if opts["fps"]:
        cmd += ["--fps", str(opts["fps"])]
    if not opts["gpu"]:
        cmd.append("--cpu")
    return cmd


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


# ---------------------------- export job -----------------------------

class Export:
    """Resolve render -> tiktok_make.py, polled by a UI timer."""

    def __init__(self, project, timeline, opts):
        self.project = project
        self.timeline = timeline
        self.opts = opts
        self.work = tempfile.mkdtemp(prefix="resolve_upload_")
        self.status_file = os.path.join(self.work, "status.txt")
        self.job_id = None
        self.proc = None
        self.phase = None
        self.outputs = []
        self.warnings = []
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
        render.update({"TargetDir": self.work, "CustomName": "master", "ExportVideo": True, "ExportAudio": True})
        if not self.project.SetRenderSettings(render):
            raise UserError("Resolve rejected the render settings.")
        has_subs = (self.timeline.GetTrackCount("subtitle") or 0) > 0
        self.project.SetRenderSettings({"ExportSubtitle": has_subs, "SubtitleFormat": "BurnIn"})
        self.job_id = self.project.AddRenderJob()
        if not self.job_id:
            raise UserError("Couldn't add a render job. Is a timeline open on the Deliver page?")
        if not self.project.StartRendering([self.job_id]):
            raise UserError("Resolve couldn't start rendering.")
        self.phase = "render"
        return "Rendering %s (%s)..." % ("In/Out range" if rng else "whole timeline", desc)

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
        master = max(files, key=os.path.getsize)
        self._cleanup_job()

        os.makedirs(self.opts["folder"], exist_ok=True)
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join(EXTRA_DIRS + [env.get("PATH", "")])
        if TOOLS_DIR:
            env["FFMPEG_DIR"] = TOOLS_DIR
        # the engine's own output goes to a log file: an unread pipe fills up and freezes it
        with open(os.path.join(self.work, "engine.log"), "wb") as log:
            self.proc = subprocess.Popen(engine_args(master, self.opts, self.status_file), cwd=self.work, env=env,
                                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                         creationflags=CREATE_NO_WINDOW, start_new_session=not IS_WIN)
        self.phase = "encode"
        return "Encoding..."

    # -- phase 2: tiktok_make.py --
    def _poll_engine(self):
        try:
            with open(self.status_file, encoding="utf-8", errors="replace") as fh:
                text = fh.read().strip()
        except OSError:
            text = ""
        if self.proc.poll() is None:
            return text or None
        if self.proc.returncode != 0 or not text.startswith("Done."):
            if not text:
                try:
                    with open(os.path.join(self.work, "engine.log"), encoding="utf-8", errors="replace") as fh:
                        text = (fh.read().strip().splitlines() or [""])[-1]
                except OSError:
                    pass
            raise UserError(text or "tiktok_make.py failed (exit code %d)." % self.proc.returncode)
        body = text.split("\n\nWARNING: ")
        self.warnings = ["WARNING: " + w.strip() for w in body[1:]]
        names = [l.rsplit("  (", 1)[0] for l in body[0].splitlines()[1:] if l.strip()]
        folder = self.opts["folder"]
        self.outputs = [os.path.join(folder, n) for n in names if os.path.isfile(os.path.join(folder, n))]
        self.phase = "done"
        return None

    def poll(self):
        """Returns (status_text_or_None, finished_bool)."""
        if self.phase == "render":
            status = self._poll_render()
        elif self.phase == "encode":
            status = self._poll_engine()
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
            # the whole process tree: the engine runs its own ffmpeg, which must stop too
            if IS_WIN:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                               capture_output=True, creationflags=CREATE_NO_WINDOW)
            else:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except OSError:
                    self.proc.kill()
            self.proc.wait()
        self._cleanup_job()

    def cleanup(self):
        shutil.rmtree(self.work, ignore_errors=True)


# -------------------------------- UI ---------------------------------

def label(text):
    return ui.Label({"Text": text, "Weight": 0, "MinimumSize": [80, 0]})


def combo_row(text, cid):
    return ui.HGroup({"Weight": 0}, [label(text), ui.ComboBox({"ID": cid})])


win = disp.AddWindow(
    {"ID": "UEWin", "WindowTitle": "Upload Export", "Geometry": [420, 280, 640, 415]},
    ui.VGroup({"Spacing": 8}, [
        ui.Label({"ID": "Timeline", "Text": "", "Weight": 0, "WordWrap": True}),
        ui.HGroup({"Weight": 0}, [label("File name"), ui.LineEdit({"ID": "Name"}),
                                  ui.Label({"Text": ".mp4", "Weight": 0})]),
        ui.HGroup({"Weight": 0}, [label("Save to"), ui.LineEdit({"ID": "Folder"}),
                                  ui.Button({"ID": "Browse", "Text": "Browse...", "Weight": 0})]),
        combo_row("Color", "Color"),
        combo_row("HDR grade", "Grade"),
        combo_row("Encoder", "Encoder"),
        combo_row("Resolution", "Res"),
        combo_row("Frame rate", "Fps"),
        combo_row("Bitrate", "Bitrate"),
        ui.HGroup({"Weight": 0}, [
            ui.Button({"ID": "OpenFolder", "Text": "Open folder", "Weight": 0, "MinimumSize": [110, 28]}),
            ui.Label({"Text": "", "Weight": 1}),
            ui.Button({"ID": "Go", "Text": "Export", "Weight": 0, "MinimumSize": [120, 28]}),
        ]),
        ui.Label({"ID": "Status", "Text": "Ready.", "WordWrap": True, "Weight": 1,
                  "Alignment": {"AlignTop": True, "AlignLeft": True}}),
    ]))
items = win.GetItems()

COMBOS = [("Color", COLOR_CHOICES, "color"), ("Grade", GRADE_CHOICES, "grade"),
          ("Encoder", ENCODER_CHOICES, "encoder"), ("Res", RES_CHOICES, "res"),
          ("Fps", FPS_CHOICES, "fps"), ("Bitrate", BITRATE_CHOICES, "bitrate")]
CONTROLS = [c[0] for c in COMBOS] + ["Name", "Folder", "Browse"]

prefs = load_prefs()
for cid, choices, key in COMBOS:
    for text in choices:
        items[cid].AddItem(text)
    idx = prefs.get(key, DEFAULTS[key])
    items[cid].CurrentIndex = idx if isinstance(idx, int) and 0 <= idx < len(choices) else DEFAULTS[key]
items["Folder"].Text = prefs.get("folder") or EXPORT_DIR

state = {"job": None, "busy": False}


def current_route():
    return ROUTES[int(items["Color"].CurrentIndex)]


def update_rows():
    """Grey out the rows the chosen Color doesn't use."""
    route = current_route()
    items["Grade"].Enabled = route != "sdr"           # SDR has no HDR grade
    items["Encoder"].Enabled = route != "hdr10"       # HDR10 always encodes on the CPU


def current_prefs():
    p = {key: int(items[cid].CurrentIndex) for cid, _, key in COMBOS}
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
    if not running:
        update_rows()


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
            finish("Done.\n" + "\n".join(lines + ["\n" + w for w in job.warnings]))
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
    need = [("ffmpeg", _tool("ffmpeg")), ("ffprobe", _tool("ffprobe")),
            ("Python (ENGINE_PYTHON)", ENGINE_PYTHON), ("tiktok_make.py (ENGINE_SCRIPT)", ENGINE_SCRIPT)]
    missing = [name for name, path in need if not path or not os.path.isfile(path)]
    if missing:
        set_status("Can't find %s. Check the SETTINGS at the top of the script." % ", ".join(missing))
        return
    project, timeline = current_project_timeline()
    if not timeline:
        set_status("Open the timeline you want to export first.")
        return
    describe_timeline()
    p = current_prefs()
    save_prefs(p)
    route = ROUTES[p["color"]]
    opts = {
        "name": safe_name(items["Name"].Text or timeline.GetName()),
        "folder": p["folder"],
        "route": route,
        "grade": GRADES[p["grade"]],
        "gpu": p["encoder"] == 0 and route != "hdr10",
        "short_side": RES_SHORT_SIDE[p["res"]],
        "fps": FPS_VALUES[p["fps"]],
        "mbps": BITRATES[p["bitrate"]],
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


def on_color(ev):
    update_rows()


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
win.On.Color.CurrentIndexChanged = on_color
win.On.Browse.Clicked = on_browse
win.On.OpenFolder.Clicked = on_open_folder
win.On.UEWin.Close = on_close

update_rows()
describe_timeline(set_name=True)
win.Show()
disp.RunLoop()
win.Hide()
