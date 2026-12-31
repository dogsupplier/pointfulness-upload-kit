# pointfulness-upload-kit

By [@pointfulness](https://www.tiktok.com/@pointfulness). The tools I use to post my edits: they make the best possible TikTok upload from a finished edit, then check what TikTok actually serves. Works on Windows and macOS.

- **`tiktok_make.py`** (the maker): turns your exported edit into an upload file. SDR, HDR (HLG + Dolby Vision) or HDR10, a high-bitrate encode with 2 s keyframes, and a check of the result.
- **`make_upload.bat` / `make_upload.command`**: double-click launchers for the maker, for any editor (After Effects, Premiere Pro, Final Cut, CapCut…).
- **`resolve/Upload Export.py`**: a DaVinci Resolve window that renders your timeline and runs the maker in one click.
- **`tiktok_check.py`** (the checker): paste a post link and see whether TikTok served your upload untouched or re-encoded it, and what it serves.

What it doesn't do: this kit has no tricks that make TikTok skip its re-encode (malformed audio, spoofed TikTok metadata and the like). It makes a clean, high-quality, standards-compliant file. Whether TikTok re-encodes it is up to TikTok. The checker tells you which happened.

## Setup

Download the latest release (Code > Download ZIP, or the **Releases** page) and unzip it somewhere permanent, then install the tools below.

### Windows

```
winget install Python.Python.3.13 Gyan.FFmpeg GPAC.GPAC yt-dlp.yt-dlp
```

For HDR (Dolby Vision): download `dovi_tool` for Windows from its [releases page](https://github.com/quietvoid/dovi_tool/releases) and put `dovi_tool.exe` in `%LOCALAPPDATA%\Programs\dovi_tool` (or any folder on PATH).

### macOS

> macOS support is new and hasn't been tested on a real Mac yet. If something doesn't work, please [open an issue](https://github.com/dogsupplier/pointfulness-upload-kit/issues).

With [Homebrew](https://brew.sh):

```
brew install python ffmpeg gpac dovi_tool yt-dlp
```

The first time you open `make_upload.command`, macOS may say it's from an unidentified developer: right-click it, choose **Open**, then **Open** again. If it says you don't have permission, run `chmod +x make_upload.command` in Terminal from the kit's folder.

### GPU or CPU

With an NVIDIA graphics card, the maker encodes on the GPU (NVENC), which is fast. On a Mac, or a PC without an NVIDIA card, it switches to the CPU on its own (x264 / x265): slower, same quality. HDR10 always uses the CPU.

## Make an upload

### From any editor (After Effects, Premiere Pro, Final Cut, CapCut…)

1. Export your edit at full quality, framed the way you post it (for TikTok, 1080x1920 or 2160x3840 vertical), at 60 fps or below:
   - **After Effects**: Composition > Add to Render Queue. Output Module: QuickTime, **Apple ProRes 422 HQ**. Render.
   - **Premiere Pro / Media Encoder**: Format QuickTime, preset **Apple ProRes 422 HQ**.
   - **Final Cut Pro**: File > Share > Master File, **Apple ProRes 422 HQ**.
   - Other editors: ProRes 422 HQ, DNxHR HQ, or the highest-bitrate H.264 / H.265 they offer.
2. **Windows**: drag the exported file onto `make_upload.bat`. **macOS**: double-click `make_upload.command`, then drag the file into the Terminal window and press Return.
3. Pick 1 (SDR), 2 (HDR with Dolby Vision, recommended) or 3 (HDR10). 4 and 5 are HDR and HDR10 with the **natural** look, which keeps your edit's own colors, and ask how bright to go.

Export in SDR (Rec.709): the kit does the HDR part, and stops if your video is already HDR.

The upload file is saved next to your export, as `<name> [SDR].mp4`, `<name> [HDR].mp4` or `<name> [HDR10].mp4`.

### From DaVinci Resolve

See [Resolve: Upload Export](#resolve-upload-export) below.

### From the command line

```
python tiktok_make.py master.mov                                  # SDR: H.264 High, Rec.709
python tiktok_make.py master.mov --route hdr --shoulder 0.65 --sat 1.15   # HLG + Dolby Vision 8.4, grade J+
python tiktok_make.py master.mov --route hdr10                    # PQ + HDR10 metadata, no Dolby Vision (x265)
python tiktok_make.py master.mov --route hdr --natural 50         # HDR with your edit's own colors, brighter
#   --res 720|1080|1440|2160 (short side)  --fps 60  --mbps 50  --cpu
#   --gain 2.2  --sat 1.3  --shoulder 0.65  --rolloff 1.5          # HDR grade
#   --audio-kbps 320  --no-audio  --out-dir DIR  --name NAME
```

(On macOS, `python3`.) The default output folder is `Videos\TikTok` (Windows) or `~/Movies/TikTok` (macOS).

## What the maker does

The maker keeps your export's framing and aspect ratio, so frame your edit in your editor first.

- **SDR**: H.264 High, Rec.709, 2 s keyframe interval.
- **HDR**: lifts an SDR master into 10-bit BT.2020 HLG, with per-shot Dolby Vision profile 8.4 L1 metadata measured from the graded frames. Two grades:
  - **J+** (`--shoulder 0.65 --sat 1.15`, used by the launchers and Upload Export): gain 2.2 up to 65% of peak, then a smooth roll into peak. Bright, with clean whites.
  - **J** (the flag defaults: gain 2.2, saturation 1.3): punchier, but clips highlights to flat white on bright edits.
  - `--rolloff k` is a softer curve with no clipping at all, for experimenting.
  - The grades were tuned on a fairly dark edit. If your edit is very bright or very dark on average, the result could look washed out or too dark. The maker checks for this and adds a warning to its "Done" message, so check it on your phone before posting.
- **Natural** (`--natural 0-100`, HDR and HDR10): no grade at all. It converts the colors from Rec.709 to BT.2020 properly and raises everything by the same amount, so contrast and hues stay as you made them. The number sets how bright white gets: 0 = 100 nits (as SDR), 50 = 550, 100 = 1000. J and J+ are looks: they lift the midtones much more and make colors more vivid. With HLG, very saturated blues clip a little near 100.
- **Already-HDR masters** (PQ, HLG or Dolby Vision) are refused, because lifting them again ruins the picture. If yours is really SDR with the wrong tag, answer y when asked, or use `--assume-sdr` (`ASSUME_SDR` at the top of Upload Export).
- **HDR10**: the same graded picture converted from HLG to PQ (for a 1000-nit display), with mastering-display metadata and MaxCLL / MaxFALL measured from the frames.

Sound is AAC at 320 kbps. TikTok's upload API accepts 23 to 60 fps, so export at 60 even from 120 fps footage.

## Resolve: Upload Export

1. Copy `resolve/Upload Export.py` into Resolve's `Fusion/Scripts/Utility` folder:
   - Windows: `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility`
   - macOS: `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility`
   - Linux: `~/.local/share/DaVinciResolve/Fusion/Scripts/Utility`
2. Open the copied file in a text editor and set `ENGINE_SCRIPT` to the full path of `tiktok_make.py` in the kit's folder (or set a `TIKTOK_UPLOAD_KIT` environment variable to the kit's folder). Leave `TOOLS_DIR` blank if you installed ffmpeg as above.
3. Restart Resolve, then Workspace > Scripts > Upload Export.

It renders the timeline (or its In/Out range, with subtitle tracks burned in) to ProRes 422 HQ, or DNxHR if ProRes isn't offered, and hands that to the maker. The window:

| Setting | Choices |
|---|---|
| Color | SDR (H.264) · **HDR - HLG + Dolby Vision** · HDR10 |
| HDR grade | **J+** · J · Natural soft / medium / bright (greyed out for SDR) |
| Encoder | **GPU (NVENC)** · CPU (greyed out for HDR10, which always uses the CPU) |
| Resolution | **same as timeline** · 720p · 1080p · 1440p · 4K |
| Frame rate | **same as timeline** · 60 · 30 · 24 |
| Bitrate | 20 · 30 · **50** · 80 Mbps |

Defaults are in bold. Your last settings are remembered in `resolve-upload-export.json` in your user config folder. On macOS, if Upload Export doesn't appear in the Scripts menu, install Python 3 from [python.org](https://www.python.org/downloads/macos/) and restart Resolve.

### Free Resolve or Studio?

| Resolve version | Upload Export |
|---|---|
| Free, up to 21.0.x | Works from Workspace > Scripts. |
| Studio, any version | Works. |
| Free 21.1 and later | Doesn't show up. Blackmagic moved Python scripting to Studio in 21.1, and the free version no longer lists `.py` scripts. Export a ProRes master from the Deliver page and use the drop launcher instead. |

The free version also renders at most UHD (3840x2160) and 60 fps, which is more than TikTok takes anyway.

## Checker

```
python tiktok_check.py <link> [<link> ...]    # check and log
python tiktok_check.py recheck                # re-check every logged link
#   --fast  skip the unique-frame fps pass   --no-log   --json
```

It reports what TikTok serves (resolution, codec, HDR / HLG / Dolby Vision, bitrate, unique-frame fps), fingerprints of known upload tools, and the post's traction. Every check appends to `checks.jsonl` (full data) and `check-log.md` (one table row per check) in `$TIKTOK_LOG_DIR`, or the current folder. Downloads are cached in `%LOCALAPPDATA%\tiktok-check` (Windows), `~/Library/Caches/tiktok-check` (macOS) or `~/.cache/tiktok-check`.

Verdict rules:

- **Re-encoded**: 2+ served renditions, or TikTok's own encode tags (`vid_md5`, `comment=vid:`, `aigc_info`, `Lavf58.76.100`).
- **Pass-through**: a single served stream at 8 Mbps or more, with no TikTok tags.
- **Downgraded?**: a single stream below 8 Mbps.

"Unique-frame fps" is the number of frames left after ffmpeg's `mpdecimate`, divided by the duration. Held frames in an edit pull it down, so read it as a frame-doubling detector, not an exact rate. For You / shadowban status can't be seen from outside, and the tool doesn't guess it.

## Website version

`docs/` is the maker as a web page, for phones and for anyone who doesn't want to install anything. The video is converted inside the browser and never uploaded. It has the SDR, Dolby Vision and HDR10 routes with the J+ and natural looks, up to 1080p and 60 fps, and stops at the file: there is no link checker, because browsers can't read TikTok's pages.

- It needs a current Safari, Chrome, Edge or Firefox, opened directly (not inside another app), and about 1 GB of free memory. The first use downloads the encoder, about 10 MB.
- It is plain HTML and JavaScript with no build step. `color.js` is a port of the color math in `tiktok_make.py`, so change both together. To run it: `python3 -m http.server -d docs`, then open http://localhost:8000.
- FFmpeg comes from [ffmpeg.wasm](https://github.com/ffmpegwasm/ffmpeg.wasm) (GPL-2.0-or-later), loaded from jsDelivr and pinned by hash.
- `docs/vendor/dolby-vision.wasm` is built from `web/dolby-vision-wasm`, a small wrapper around the [dolby_vision](https://github.com/quietvoid/dovi_tool) library (MIT). To rebuild it: `cargo build --release --target wasm32-unknown-unknown` in that folder, then copy `dvwasm.wasm` over it.

## Licence

Copyright (C) 2026 pointfulness. GPL-3.0, see [LICENSE](LICENSE). Not affiliated with TikTok, ByteDance, Dolby, Adobe, Apple or Blackmagic Design. Follow TikTok's terms when you upload.
