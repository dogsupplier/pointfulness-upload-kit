#!/bin/bash
# pointfulness-upload-kit, by @pointfulness (https://www.tiktok.com/@pointfulness)
# Copyright (C) 2026 pointfulness. GPL-3.0 or later, see LICENSE.
#
# macOS: double-click this file, then drag your exported video (ProRes or another
# high-quality master) into the Terminal window and press Return.
# The upload file is saved next to the video. Also works as: ./make_upload.command video.mov
cd "$(dirname "$0")" || exit 1
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

SRC="$1"
if [ -z "$SRC" ]; then
    read -r -p "Drag your exported video into this window and press Return: " SRC
    SRC="${SRC%"${SRC##*[![:space:]]}"}"                      # trailing spaces
    SRC="${SRC#\'}"; SRC="${SRC%\'}"; SRC="${SRC#\"}"; SRC="${SRC%\"}"   # quotes
    SRC="$(printf '%s' "$SRC" | sed -E 's/\\(.)/\1/g')"        # Terminal's \ escapes
fi
if [ ! -f "$SRC" ]; then
    echo "Can't find that file: $SRC"
    read -r -p "Press Return to close."
    exit 1
fi

echo
echo "  $(basename "$SRC")"
echo
echo "  1 = SDR (H.264)"
echo "  2 = HDR - HLG + Dolby Vision, grade J+  (recommended)"
echo "  3 = HDR10, grade J+"
echo "  4 = HDR - HLG + Dolby Vision, natural (your edit's own colors, brighter)"
echo "  5 = HDR10, natural"
echo
read -r -p "Pick 1 to 5 and press Return [2]: " N
case "${N:-2}" in
    1) ARGS=(--route sdr) ;;
    2) ARGS=(--route hdr --shoulder 0.65 --sat 1.15) ;;
    3) ARGS=(--route hdr10 --shoulder 0.65 --sat 1.15) ;;
    4) ARGS=(--route hdr) ;;
    5) ARGS=(--route hdr10) ;;
    *) echo "Not 1 to 5."; read -r -p "Press Return to close."; exit 1 ;;
esac
if [ "$N" = 4 ] || [ "$N" = 5 ]; then
    read -r -p "Intensity 0-100 (0 = as bright as SDR) [50]: " I
    ARGS+=(--natural "${I:-50}")
fi

python3 tiktok_make.py "$SRC" "${ARGS[@]}" --out-dir "$(dirname "$SRC")"
echo
read -r -p "Press Return to close."
