# pointfulness-upload-kit

By [@pointfulness](https://www.tiktok.com/@pointfulness). The tools I use to post my edits: they make the best possible TikTok upload from a finished edit, then check what TikTok actually serves.

- **`tiktok_check.py`**: paste a post link and get a verdict. Either TikTok passed the upload through untouched (one served stream), or it re-encoded it into its usual ladder of renditions. It also reports what is served (resolution, codec, HDR / HLG / Dolby Vision, bitrate, unique-frame fps), fingerprints of known upload tools, and the post's traction. `recheck` checks every logged link again and flags verdicts that changed.
- **`tiktok_make.py`**: turns a master file into upload files: resolution, frame rate, an SDR or HDR grade, a high-bitrate encode with 2 s keyframes, optional per-shot Dolby Vision metadata, and a check of every output.
- **`resolve/Upload Export.py`**: a DaVinci Resolve script that puts the maker in a window. It renders the timeline to ProRes and hands it to `tiktok_make.py`.

What it doesn't do: this kit has no tricks that make TikTok skip its re-encode (malformed audio, spoofed TikTok metadata and the like). It makes a clean, high-quality, standards-compliant file. Whether TikTok re-encodes it is up to TikTok. The checker tells you which happened.

## Requirements

- Python 3.9+ (standard library only)
- [ffmpeg and ffprobe](https://ffmpeg.org/), on PATH or in `$FFMPEG_DIR`
- [MP4Box](https://gpac.io/) (GPAC), for the maker
- [dovi_tool](https://github.com/quietvoid/dovi_tool), for the HDR (Dolby Vision) route only
- [yt-dlp](https://github.com/yt-dlp/yt-dlp) with `curl-cffi`, for the checker (`pip install "yt-dlp[curl-cffi]"`)
- An NVIDIA GPU for the default NVENC encode; `--cpu` uses x264 / x265 instead.

## Checker

```
python tiktok_check.py <link> [<link> ...]    # check and log
python tiktok_check.py recheck                # re-check every logged link
#   --fast  skip the unique-frame fps pass   --no-log   --json
```

Every check appends to `checks.jsonl` (full data) and `check-log.md` (one table row per check) in `$TIKTOK_LOG_DIR`, or the current folder. Downloads are cached in `%LOCALAPPDATA%\tiktok-check` (Windows), `~/Library/Caches/tiktok-check` (macOS) or `~/.cache/tiktok-check`.

Verdict rules:

- **Re-encoded**: 2+ served renditions, or TikTok's own encode tags (`vid_md5`, `comment=vid:`, `aigc_info`, `Lavf58.76.100`).
- **Pass-through**: a single served stream at 8 Mbps or more, with no TikTok tags.
- **Downgraded?**: a single stream below 8 Mbps.

"Unique-frame fps" is the number of frames left after ffmpeg's `mpdecimate`, divided by the duration. Held frames in an edit pull it down, so read it as a frame-doubling detector, not an exact rate. For You / shadowban status can't be seen from outside, and the tool doesn't guess it.

## Maker

```
python tiktok_make.py master.mov                                  # SDR: H.264 High, Rec.709
python tiktok_make.py master.mov --route hdr --shoulder 0.65 --sat 1.15   # HLG + Dolby Vision 8.4, grade J+
python tiktok_make.py master.mov --route hdr10                    # PQ + HDR10 metadata, no Dolby Vision (x265)
#   --res 720|1080|1440|2160 (short side)  --fps 60  --mbps 50  --cpu
#   --gain 2.2  --sat 1.3  --shoulder 0.65  --rolloff 1.5          # HDR grade
#   --audio-kbps 320  --no-audio  --out-dir DIR  --name NAME
```

Frame your edit (vertical 1080x1920, or whatever you post) in your editor. The maker keeps the master's framing and aspect ratio.

- **SDR**: H.264 High, Rec.709, 2 s keyframe interval.
- **HDR**: lifts an SDR master into 10-bit BT.2020 HLG, with per-shot Dolby Vision profile 8.4 L1 metadata measured from the graded frames. Two grades:
  - **J+** (`--shoulder 0.65 --sat 1.15`, Upload Export's default): gain 2.2 up to 65% of peak, then a smooth roll into peak. Bright, with clean whites.
  - **J** (the flag defaults: gain 2.2, saturation 1.3): punchier, but clips highlights to flat white on bright edits.
  - `--rolloff k` is a softer curve with no clipping at all, for experimenting.
  - The grades were tuned on a fairly dark edit. If your edit is very bright or very dark on average, the result could look washed out or too dark. The maker checks for this and adds a warning to its "Done" message, so check it on your phone before posting.
- **HDR10**: the same graded picture converted from HLG to PQ (for a 1000-nit display), with mastering-display metadata and MaxCLL / MaxFALL measured from the frames. Always x265, because NVENC can't write the HDR10 SEI.

You get one file: `<name> [SDR].mp4`, `<name> [HDR].mp4` or `<name> [HDR10].mp4`. Sound is AAC at 320 kbps.

TikTok's upload API accepts 23 to 60 fps, so export at 60 even from 120 fps footage.

## Resolve: Upload Export

1. Copy `resolve/Upload Export.py` into Resolve's `Fusion/Scripts/Utility` folder:
   - Windows: `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility`
   - macOS: `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility`
   - Linux: `~/.local/share/DaVinciResolve/Fusion/Scripts/Utility`
2. Edit its SETTINGS block, or set the `TIKTOK_UPLOAD_KIT` environment variable to this repo's folder so it finds `tiktok_make.py`. Leave `TOOLS_DIR` blank if ffmpeg is on PATH.
3. In Resolve: Workspace > Scripts > Upload Export.

It renders the timeline (or its In/Out range, with subtitle tracks burned in) to ProRes 422 HQ, or DNxHR if ProRes isn't offered, and hands that to the maker. The window:

| Setting | Choices |
|---|---|
| Color | SDR (H.264) · **HDR - HLG + Dolby Vision** · HDR10 |
| HDR grade | **J+** · J (greyed out for SDR) |
| Encoder | **GPU (NVENC)** · CPU (greyed out for HDR10, which always uses the CPU) |
| Resolution | **same as timeline** · 720p · 1080p · 1440p · 4K |
| Frame rate | **same as timeline** · 60 · 30 · 24 |
| Bitrate | 20 · 30 · **50** · 80 Mbps |

Defaults are in bold. Your last settings are remembered in `resolve-upload-export.json` in your user config folder.

### Free Resolve or Studio?

| Resolve version | Upload Export |
|---|---|
| Free, up to 21.0.x | Works from Workspace > Scripts. |
| Studio, any version | Works. |
| Free 21.1 and later | Doesn't show up. Blackmagic moved Python scripting to Studio in 21.1, and the free version no longer lists `.py` scripts. Export a master from the Deliver page and run the maker from the command line instead. |

The free version also renders at most UHD (3840x2160) and 60 fps, which is more than TikTok takes anyway.

## Licence

Copyright (C) 2026 pointfulness. GPL-3.0, see [LICENSE](LICENSE). Not affiliated with TikTok, ByteDance, Dolby or Blackmagic Design. Follow TikTok's terms when you upload.
