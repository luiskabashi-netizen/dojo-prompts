#!/usr/bin/env python3.11
"""
Shared code for transcript JSON → SRT conversion (Korean).
Handles JSON loading, eojeol (어절) segmentation, and output writing.

Korean is written with spaces between eojeol — a content word plus its
attached particles/endings (e.g. 친구랑, 봤어요). An eojeol plays the same
role here that a bunsetsu (文節) plays in the original Japanese pipeline: it is
the smallest unit a subtitle line may be broken at, so a line break never
falls in the middle of a word. The speech-to-text providers already mark the
spaces, so no morphological analyser (MeCab) is needed.

The unit class is still called `Bunsetsu` so srt_watch.py, srt_translate.py
and srt_anki.py stay structurally identical to the original pipeline; for
Korean, every `Bunsetsu` is exactly one eojeol.
"""

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

# Sentence-ending punctuation. Korean transcripts use ASCII punctuation
# (. ? !); the full-width forms are kept for mixed-script text.
SENTENCE_ENDERS = frozenset(".?!。！？")
# Full stops only (not ? or !) — "periods stay at line ends".
PERIODS = frozenset(".。")
# Mid-sentence pause punctuation (secondary split points).
COMMAS = frozenset(",、，")

# Characters stripped from the end of an eojeol before checking its ending.
_TRAILING_MARKS = "".join(SENTENCE_ENDERS | COMMAS) + "\"'”’)」』~…"

# Connective endings (연결어미) and sentence-final endings that close a clause.
# An eojeol whose text (minus trailing punctuation) ends in one of these is
# tagged ends_clause. This is a lightweight heuristic, not a full
# morphological analysis: a false positive only adds one more candidate
# line-break point, which the merge passes in srt_watch.py usually absorb.
CLAUSE_END_SUFFIXES = (
    "는데", "은데", "인데", "한데", "던데", "건데",  # background / contrast
    "니까", "니깐",                                  # reason
    "지만",                                          # concessive
    "면서",                                          # while
    "거나", "든지",                                  # alternatives
    "다가", "려고", "도록", "자마자",
    "고",       # -고, and quotative -다고 / -라고 / -냐고
    "며",       # -(으)며
    "면",       # conditional -(으)면
    "서",       # -아서 / -어서 (particles excluded below)
    "요", "다", "죠", "까",  # sentence-final endings without punctuation
)
# Endings that match the list above but are usually a particle.
CLAUSE_END_EXCLUDE = (
    "에서", "께서",  # location / honorific-subject particles
    "보다",          # comparison particle "than"
)

MERGE_GAP_LIMIT = 0.4  # seconds — segments this far apart can never be merged into one line
LINE_CHAR_LIMIT = 20   # max characters per subtitle line (spaces count)
CUE_LINGER = 0.5  # seconds to extend cue end, if room before next cue


@dataclass
class Bunsetsu:
    """One eojeol (어절): a space-delimited Korean word unit."""
    text: str
    start: float
    end: float
    speaker: str
    ends_clause: bool = False  # True if the eojeol ends in a clause-closing ending
    morph_count: int = 1  # token count used by the Anki/translate thresholds (1 per eojeol)

    def __repr__(self):
        return f"Bunsetsu({self.text!r}, {self.start:.2f}-{self.end:.2f}, {self.speaker}, clause={self.ends_clause})"


@dataclass
class Segment:
    """A maximally-split unit: one or more eojeol between hard boundaries."""
    bunsetsu: list[Bunsetsu]

    @property
    def text(self) -> str:
        return " ".join(b.text for b in self.bunsetsu)

    @property
    def start(self) -> float:
        return self.bunsetsu[0].start

    @property
    def end(self) -> float:
        return self.bunsetsu[-1].end

    @property
    def speaker(self) -> str:
        return self.bunsetsu[0].speaker

    @property
    def char_count(self) -> int:
        return len(self.text)


@dataclass
class Line:
    """A single subtitle line: one or more segments merged to fit a char limit."""
    segments: list[Segment]

    @property
    def text(self) -> str:
        return " ".join(s.text for s in self.segments)

    @property
    def start(self) -> float:
        return self.segments[0].start

    @property
    def end(self) -> float:
        return self.segments[-1].end

    @property
    def speaker(self) -> str:
        return self.segments[0].speaker

    @property
    def char_count(self) -> int:
        return len(self.text)


@dataclass
class Cue:
    """A subtitle cue: one or two lines displayed together."""
    lines: list[Line]

    @property
    def text(self) -> str:
        return "\n".join(ln.text for ln in self.lines)

    @property
    def start(self) -> float:
        return self.lines[0].start

    @property
    def end(self) -> float:
        return self.lines[-1].end

    @property
    def speaker(self) -> str:
        return self.lines[0].speaker

    @property
    def char_count(self) -> int:
        return sum(ln.char_count for ln in self.lines)

    @property
    def duration(self) -> float:
        return self.end - self.start


# ── Small text helpers ────────────────────────────────────────────────────────

def ends_sentence(text: str) -> bool:
    """True if text ends with sentence-ending punctuation (. ? ! …)."""
    return bool(text) and text[-1] in SENTENCE_ENDERS


def ends_with_period(text: str) -> bool:
    """True if text ends with a full stop (not ? or !)."""
    return bool(text) and text[-1] in PERIODS


def ends_with_comma(text: str) -> bool:
    return bool(text) and text[-1] in COMMAS


def contains_period(bunsetsu_list: list[Bunsetsu]) -> bool:
    """True if any eojeol in the list ends with a full stop."""
    return any(ends_with_period(b.text) for b in bunsetsu_list)


def joined_len(bunsetsu_list: list[Bunsetsu]) -> int:
    """Length of the eojeol joined with single spaces."""
    if not bunsetsu_list:
        return 0
    return sum(len(b.text) for b in bunsetsu_list) + len(bunsetsu_list) - 1


def _ends_clause(text: str) -> bool:
    core = text.rstrip(_TRAILING_MARKS)
    if not core or core.endswith(CLAUSE_END_EXCLUDE):
        return False
    return core.endswith(CLAUSE_END_SUFFIXES)


def _is_punct_only(text: str) -> bool:
    return bool(text) and all(ch in SENTENCE_ENDERS or ch in COMMAS for ch in text)


# ── JSON loading → eojeol ─────────────────────────────────────────────────────

_WHITESPACE = re.compile(r"(\s+)")


def load_bunsetsu(json_path: str) -> list[Bunsetsu]:
    """Load a transcript JSON file and return its eojeol in order.

    Word tokens are glued together until a word boundary: a "spacing" token,
    whitespace inside a token, an audio event, or a speaker change.
    ElevenLabs already returns roughly one token per eojeol; Soniox returns
    sub-word pieces (e.g. "안녕", "하세요", ".") that are joined back here.
    """
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)

    units: list[Bunsetsu] = []
    cur_text: list[str] = []
    cur = {"start": 0.0, "end": 0.0, "speaker": None}

    def flush():
        if cur_text:
            text = "".join(cur_text)
            units.append(Bunsetsu(
                text=text,
                start=cur["start"],
                end=cur["end"],
                speaker=cur["speaker"],
                ends_clause=_ends_clause(text),
            ))
            cur_text.clear()

    def add_piece(piece: str, start: float, end: float, speaker: str):
        if cur_text and speaker != cur["speaker"]:
            flush()
        if not cur_text:
            cur["start"] = start
            cur["speaker"] = speaker
        cur_text.append(piece)
        cur["end"] = max(end, cur["start"])

    for w in data.get("words", []):
        if w.get("type") != "word":
            flush()  # spacing and audio events are word boundaries
            continue

        text = w.get("text", "")
        start = float(w["start"])
        end = float(w["end"])
        speaker = w.get("speaker_id") or "speaker_0"

        # Clamp punctuation-only tokens — providers often assign the silence
        # after a sentence to the punctuation's end time.
        if _is_punct_only(text.strip()) and end - start > 0.2:
            end = start + 0.1

        if not _WHITESPACE.search(text):
            add_piece(text, start, end, speaker)
            continue

        # Token contains whitespace: split it, interpolating timing by position.
        n = len(text)
        pos = 0
        for part in _WHITESPACE.split(text):
            if not part:
                continue
            p_start = start + (end - start) * pos / n
            p_end = start + (end - start) * (pos + len(part)) / n
            pos += len(part)
            if part.isspace():
                flush()
            else:
                add_piece(part, p_start, p_end, speaker)

    flush()
    return units


# ── Anki cue builder (shared by anki and translate scripts) ───────────────────

ANKI_COMMA_TOKEN_LIMIT = 3  # split at commas when the cue has this many eojeol or more
ANKI_ORPHAN_NEXT_MAX = 1    # don't split if the next section is this small...
ANKI_ORPHAN_CUR_MAX = 3     # ...and the current cue is this small


def bunsetsu_to_anki_cues(bunsetsu_list: list[Bunsetsu]) -> list[Cue]:
    """Build cues for Anki: one sentence per cue, split on . ? ! and speaker changes.

    Long sentences are additionally split at commas (see ANKI_* constants).
    """
    if not bunsetsu_list:
        return []

    cues: list[Cue] = []
    current: list[Bunsetsu] = []

    def flush():
        if not current:
            return
        line = Line(segments=[Segment(bunsetsu=list(current))])
        cues.append(Cue(lines=[line]))
        current.clear()

    def next_section_token_count(idx: int) -> int:
        """Count eojeol in the section following bunsetsu_list[idx],
        up to the next comma, sentence end, or speaker change."""
        count = 0
        for b2 in bunsetsu_list[idx + 1:]:
            if b2.speaker != bunsetsu_list[idx].speaker:
                break
            count += b2.morph_count
            if ends_sentence(b2.text) or ends_with_comma(b2.text):
                break
        return count

    for i, b in enumerate(bunsetsu_list):
        # Speaker change → flush previous, start new
        if current and b.speaker != current[-1].speaker:
            flush()

        # Time gap ≥ MERGE_GAP_LIMIT → flush previous
        if current and b.start - current[-1].end >= MERGE_GAP_LIMIT:
            flush()

        current.append(b)

        # Sentence-ending punctuation → flush
        if ends_sentence(b.text):
            flush()
        # Comma → flush if current cue is long enough and next section isn't tiny
        elif ends_with_comma(b.text):
            token_count = sum(bu.morph_count for bu in current)
            if token_count >= ANKI_COMMA_TOKEN_LIMIT:
                next_tokens = next_section_token_count(i)
                # Only skip split if BOTH: next section is tiny AND current is small
                if not (next_tokens <= ANKI_ORPHAN_NEXT_MAX and token_count <= ANKI_ORPHAN_CUR_MAX):
                    flush()

    flush()  # remaining eojeol without trailing punctuation
    return cues


# ── Output writers ────────────────────────────────────────────────────────────

def fmt_time(seconds: float) -> str:
    m, s = divmod(seconds, 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:06.3f}"


def fmt_srt_time(seconds: float) -> str:
    m, s = divmod(seconds, 60)
    h, m = divmod(int(m), 60)
    ms = int((s % 1) * 1000)
    return f"{h:02d}:{m:02d}:{int(s):02d},{ms:03d}"


SPEAKER_COLORS = [
    "#4a9eff", "#ff6b6b", "#51cf66", "#ffd43b", "#cc5de8",
    "#ff922b", "#20c997", "#f06595",
]


def _strip_final_period(text: str) -> str:
    """Drop a sentence-final full stop (Korean subtitles omit it).
    Ellipses and ? / ! are kept."""
    if text.endswith(("...", "…")):
        return text
    return text.rstrip("".join(PERIODS))


def write_srt(cues: list[Cue], out_path: str, linger: float = CUE_LINGER,
              strip_periods: bool = True):
    """Write an SRT subtitle file.

    linger        — seconds to extend each cue's end (capped at the next cue).
    strip_periods — drop the full stop at the end of each line.
    """
    lines = []
    for i, cue in enumerate(cues, 1):
        # Extend end time by `linger`, but don't overlap next cue
        end = cue.end + linger
        if i < len(cues):
            next_start = cues[i].start  # cues[i] is next since enumerate starts at 1
            end = min(end, next_start)

        lines.append(str(i))
        lines.append(f"{fmt_srt_time(cue.start)} --> {fmt_srt_time(end)}")
        cue_lines = [ln.text for ln in cue.lines]
        if strip_periods:
            cue_lines = [_strip_final_period(cl) for cl in cue_lines]
        # Add dash prefix when multiple speakers share a cue
        if len(cue_lines) > 1:
            speakers = [ln.speaker for ln in cue.lines]
            if len(set(speakers)) > 1:
                cue_lines = [f"- {cl}" for cl in cue_lines]
        lines.append("\n".join(cue_lines))
        lines.append("")

    Path(out_path).write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {out_path}", file=sys.stderr)


def write_html(cues: list[Cue], out_path: str):
    """Write an HTML file that visualizes cues with line breaks shown."""
    speakers_seen: dict[str, int] = {}
    for c in cues:
        if c.speaker not in speakers_seen:
            speakers_seen[c.speaker] = len(speakers_seen)

    html = []
    html.append("""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<title>Cue Visualization</title>
<style>
  body { font-family: "Apple SD Gothic Neo", "Malgun Gothic", "Noto Sans KR", sans-serif; font-size: 18px;
         background: #1a1a2e; color: #eee; padding: 2em; line-height: 1.6; }
  .cue { background: #16213e; border-radius: 6px; padding: 8px 12px; margin: 6px 0;
         display: flex; align-items: baseline; gap: 12px; }
  .cue-meta { font-size: 12px; font-family: monospace; opacity: 0.5; white-space: nowrap;
              min-width: 200px; }
  .cue-text { font-size: 20px; }
  .cue-line { display: block; }
  .bunsetsu { border-bottom: 2px solid; padding-bottom: 1px; margin-right: 1px;
              cursor: default; }
  .separator { color: #555; margin: 0 3px; font-size: 14px; }
  .speaker-group { margin: 1.2em 0 0.3em 0; }
  .speaker-label { font-size: 13px; font-weight: bold; opacity: 0.7; }
  .gap-break { display: block; margin: 4px 0; border-top: 2px dashed #e74c3c55;
               padding-top: 4px; }
</style>
</head>
<body>
<h2>Cue Visualization <span style="font-size:14px; opacity:0.4;">(line limit: """ + f"{LINE_CHAR_LIMIT}ch" + """)</span></h2>
<p style="font-size:13px; opacity:0.5;">Each row = one cue (1-2 lines). Eojeol underlined. Hover for timing.</p>
<div>""")

    prev_speaker = None
    prev_cue = None
    for cue in cues:
        color = SPEAKER_COLORS[speakers_seen[cue.speaker] % len(SPEAKER_COLORS)]

        if cue.speaker != prev_speaker:
            html.append(f'<div class="speaker-group"><span class="speaker-label" style="color:{color}">{cue.speaker}</span></div>')
            prev_speaker = cue.speaker
        elif prev_cue is not None:
            gap = cue.start - prev_cue.end
            if gap >= MERGE_GAP_LIMIT:
                html.append(f'<div class="gap-break" title="gap: {gap:.2f}s"></div>')

        time_str = f"{fmt_time(cue.start)} → {fmt_time(cue.end)}"
        meta = f"{time_str}  {cue.duration:.1f}s  {cue.char_count}ch  {len(cue.lines)}L"

        lines_html = []
        # Check if this cue has multiple speakers
        cue_speakers = set(ln.speaker for ln in cue.lines)
        multi_speaker = len(cue_speakers) > 1 and len(cue.lines) > 1
        for ln in cue.lines:
            ln_color = SPEAKER_COLORS[speakers_seen[ln.speaker] % len(SPEAKER_COLORS)]
            bunsetsu_spans = []
            for seg in ln.segments:
                for b in seg.bunsetsu:
                    b_time = f"{fmt_time(b.start)} → {fmt_time(b.end)}"
                    escaped = b.text.replace("&", "&amp;").replace("<", "&lt;")
                    bunsetsu_spans.append(
                        f'<span class="bunsetsu" style="border-color:{ln_color}" '
                        f'title="{b_time}">{escaped}</span>'
                    )
            line_text = '<span class="separator">|</span>'.join(bunsetsu_spans)
            dash = '<span style="opacity:0.5">- </span>' if multi_speaker else ''
            lines_html.append(f'<span class="cue-line">{dash}{line_text}</span>')

        text_html = "".join(lines_html)

        html.append(
            f'<div class="cue">'
            f'<span class="cue-meta">{meta}</span>'
            f'<span class="cue-text">{text_html}</span>'
            f'</div>'
        )
        prev_cue = cue

    html.append("</div></body></html>")
    Path(out_path).write_text("\n".join(html), encoding="utf-8")
    print(f"Wrote {out_path}", file=sys.stderr)


def print_cue_summary(label: str, cues: list[Cue]):
    """Print a summary of cues to stdout."""
    print(f"=== {label} ===")
    for i, c in enumerate(cues, 1):
        line_texts = " / ".join(ln.text for ln in c.lines)
        print(f"Cue {i:4d}  {c.start:8.2f}-{c.end:8.2f}  {c.duration:5.1f}s  {c.char_count:3d}ch  {len(c.lines)}L  [{c.speaker}]  {line_texts}")
