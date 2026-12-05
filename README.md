# pointfulness-upload-kit

By [@pointfulness](https://www.tiktok.com/@pointfulness). The tools I use to post my edits: they make the best possible TikTok upload from a finished edit, then check what TikTok actually serves.

- **`tiktok_check.py`**: paste a post link and get a verdict. Either TikTok passed the upload through untouched (one served stream), or it re-encoded it into its usual ladder of renditions. It also reports what is served (resolution, codec, HDR / HLG / Dolby Vision, bitrate, unique-frame fps), fingerprints of known upload tools, and the post's traction. `recheck` checks every logged link again and flags verdicts that changed.
- **`tiktok_make.py`**: turns a master file into upload files: framing for vertical, resolution, frame rate, an SDR or HDR grade, a high-bitrate encode with 2 s keyframes, optional per-shot Dolby Vision metadata, and a check of every output.
- **`resolve/Upload Export.py`**: a DaVinci Resolve script. It renders the timeline to ProRes, then encodes it with ffmpeg, or hands it to `tiktok_make.py`.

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
python tiktok_make.py master.mov --route hdr                      # HLG + Dolby Vision 8.4 (HEVC Main10)
python tiktok_make.py master.mov --route hdr10                    # PQ + HDR10 metadata, no Dolby Vision (x265)
#   --res 720|1080|1440|2160  --fps 60  --mbps 28  --frame keep|blur|stretch2x|fill  --cpu
#   --gain 2.2  --sat 1.3  --shoulder 0.65  --rolloff 1.5          # HDR grade
#   --variants A,B  --audio-kbps 256  --no-audio  --out-dir DIR  --name NAME
```

- **SDR**: H.264 High, Rec.709, 2 s keyframe interval.
- **HDR**: "grade J" lifts an SDR master into HLG: gain 2.2, saturation 1.3, bottom 1% crushed, 10-bit BT.2020 HLG. Per-shot Dolby Vision profile 8.4 L1 metadata is measured from the graded frames. `--shoulder 0.65 --sat 1.15` ("J+") keeps J's brightness but rolls the top 35% into peak instead of clipping, which helps bright edits. `--rolloff k` is a softer curve with no clipping at all.
- **HDR10**: the same graded picture converted from HLG to PQ (for a 1000-nit display), with mastering-display metadata and MaxCLL / MaxFALL measured from the frames. Always x265, because NVENC can't write the HDR10 SEI.
- **Copies**: `A` is the plain file. `B` is A plus a duplicate audio track, for A/B upload tests.
- The maker warns when an HDR gain is likely to blow out or darken the master.

TikTok's upload API accepts 23 to 60 fps, so export at 60 even from 120 fps footage.

## Resolve: Upload Export

1. Copy `resolve/Upload Export.py` into Resolve's `Fusion/Scripts/Utility` folder:
   - Windows: `%APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility`
   - macOS: `~/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility`
   - Linux: `~/.local/share/DaVinciResolve/Fusion/Scripts/Utility`
2. Edit its SETTINGS block, or set the `TIKTOK_UPLOAD_KIT` environment variable to this repo's folder so it finds `tiktok_make.py`. Leave `TOOLS_DIR` blank if ffmpeg is on PATH.
3. In Resolve: Workspace > Scripts > Upload Export.

It renders the timeline (or its In/Out range) and then either encodes it directly (HDR10 looks converted from Rec.709, or standard SDR) or passes it to the maker (the three "TikTok" colour choices). Settings are remembered in `resolve-upload-export.json` in your user config folder.

From Resolve 21.1 on, Python scripts only appear in the Scripts menu in Resolve Studio.

## Licence

Copyright (C) 2026 pointfulness. GPL-3.0, see [LICENSE](LICENSE). Not affiliated with TikTok, ByteDance, Dolby or Blackmagic Design. Follow TikTok's terms when you upload.
