#!/usr/bin/env python3.11
"""
Generate the Anki sentence SRT (<stem>.anki.srt) from a Korean transcript JSON.

One cue per sentence: split on . ? !, speaker changes, pauses ≥ 0.4s, and
commas in long sentences (see bunsetsu_to_anki_cues in srt_common.py).

Why this exists: mattvsjapan's subs2cia fork builds cards directly from a
transcript JSON only for Japanese (it runs MeCab and rejects other
languages). For Korean, run this script first and pass the resulting SRT to
subs2cia together with the video:

    python3 dojo-prompts/scripts/srt_anki.py -o <video_stem> <video_stem>.json
    subs2cia srs -i <video_stem>.mp4 <video_stem>.anki.srt -p 500 -N -d out_srs --export-header-row

Cue times are the exact speech times (no linger — subs2cia adds its own
padding), and sentence punctuation is kept so the card text reads naturally.
"""

import sys
from pathlib import Path

from srt_common import (
    load_bunsetsu, bunsetsu_to_anki_cues,
    write_srt, write_html, print_cue_summary,
)


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} [--html] [-o output_stem] <transcript.json>", file=sys.stderr)
        sys.exit(1)

    html_mode = "--html" in sys.argv
    args = [a for a in sys.argv[1:] if a != "--html"]

    # Parse -o flag for output stem
    output_stem = None
    remaining = []
    i = 0
    while i < len(args):
        if args[i] == "-o" and i + 1 < len(args):
            output_stem = args[i + 1]
            i += 2
        else:
            remaining.append(args[i])
            i += 1

    if not remaining:
        print(f"Usage: {sys.argv[0]} [--html] [-o output_stem] <transcript.json>", file=sys.stderr)
        sys.exit(1)

    json_path = remaining[0]
    cues = bunsetsu_to_anki_cues(load_bunsetsu(json_path))
    if not cues:
        print(f"ERROR: no sentences found in {json_path}", file=sys.stderr)
        sys.exit(1)

    stem = output_stem or Path(json_path).stem
    parent = Path(json_path).parent

    if html_mode:
        write_html(cues, str(parent / f"{stem}_anki.html"))

    write_srt(cues, str(parent / f"{stem}.anki.srt"), linger=0.0, strip_periods=False)

    print_cue_summary("Anki cues", cues)


if __name__ == "__main__":
    main()
