# SRT Algorithm Design (Korean)

This document explains the subtitle generation pipeline in `scripts/srt_common.py`, `scripts/srt_watch.py`, `scripts/srt_translate.py`, and `scripts/srt_anki.py`. It converts a Korean transcript JSON (word-level timestamps) into SRT subtitles with natural line breaks.

This is the Korean adaptation of the original Japanese pipeline. The Japanese version groups characters into bunsetsu (文節) with MeCab; Korean already marks its equivalent unit — the **eojeol (어절)**, a content word plus its attached particles/endings (`친구랑`, `봤어요`) — with spaces, so no morphological analyzer is needed.

The scripts produce **three SRT variants** from the same eojeol data:
- **Watch** — optimized for reading subtitles while watching video (short lines, timing-aware pairing)
- **Anki** — one sentence per cue, used as the card source for subs2cia (`<stem>.anki.srt`)
- **Translate** — merged sentence blocks optimized for translation by LLMs

## Input

The transcript JSON comes from one of two speech-to-text providers — **ElevenLabs Scribe v2** or **Soniox** — normalized to a single canonical shape by `scripts/transcribe.py`. Each entry has `start`/`end` times, a `speaker_id`, and a `type` (word, spacing, audio_event).

- **ElevenLabs** returns roughly one `word` per eojeol, with `spacing` entries between them.
- **Soniox** returns sub-word pieces (`안녕` + `하세요` + `,`); a leading space marks a new word and is split into a `spacing` entry by `transcribe.py`.

`transcribe.py` also clamps punctuation-only tokens (`.` `?` `!` `,`) that last longer than 0.2s to 0.1s, because providers sometimes assign the silence after a sentence to the punctuation mark.

## Pipeline Overview

The pipeline follows a "split maximally, then merge" philosophy. Stage 1 is shared; the variants diverge after that.

```
                     ┌→ Segments → Lines → Cues → Watch SRT
Tokens → Eojeol ─────┤
                     └→ Anki Cues ──┬→ Anki SRT
                                    └→ Translate Cues → Translate SRT
```

Each stage is described below.

## Stage 1: Tokens → Eojeol

**Goal:** Group word tokens into eojeol — the smallest unit a line may be broken at.

1. Word tokens are glued together until a word boundary: a `spacing` entry, whitespace inside a token, an `audio_event` (skipped), or a speaker change. Numbers such as `3.5퍼센트` or `1,000원` stay one eojeol even when the provider splits them into pieces, so their inner `.` / `,` never count as punctuation.

2. Each eojeol is tagged with `ends_clause=True` if its text (minus trailing punctuation) ends in a clause-closing ending. This is a lightweight heuristic list in `CLAUSE_END_SUFFIXES`:
   - Connective endings: `-는데/-은데/-인데`, `-니까`, `-지만`, `-면서`, `-거나`, `-든지`, `-다가`, `-려고`, `-도록`, `-자마자`, `-고` (incl. quotative `-다고/-라고`), `-며`, `-면`, `-서` (`-아서/-어서`)
   - Sentence-final endings without punctuation: `-요`, `-다`, `-죠`, `-까`
   - Excluded because they are usually particles: `에서`, `께서`, `보다`

   A false positive only adds one more candidate break point, which the merge passes below usually absorb.

3. Each eojeol counts as **one token** (`morph_count = 1`) for the Anki and translate thresholds.

This tagging is used later for segment splitting (watch).

## Watch Variant

Stages 2–5 below apply only to the **watch** variant. All character counts include the spaces between eojeol.

## Stage 2: Eojeol → Segments

**Goal:** Split eojeol into maximally-small segments at every possible boundary, so that later stages can selectively merge them back.

Splits happen at (in order):
1. **Speaker changes** — always split
2. **Time gaps ≥ 0.1s** — even tiny pauses become segment boundaries
3. **Punctuation** (`.` `?` `!` `,`) — split after any punctuation
4. **Clause ends** — split after eojeol tagged `ends_clause`

**Merge-back pass:** After splitting, any segment under 8 characters is merged back into the previous segment (same speaker only). This prevents orphaned fragments like `있어요.` from becoming their own cue. Rules:
- If combined ≤ 20ch (LINE_CHAR_LIMIT): merge unconditionally
- If combined > 20ch: re-split at the nearest full-stop boundary, or if none exists, at the most balanced eojeol boundary
- Never merge into a segment that already contains a full stop (periods must stay at line ends)

## Stage 3: Segments → Lines

**Goal:** Merge adjacent segments into lines that fit within **20 characters** (LINE_CHAR_LIMIT, spaces included).

A segment merges into the current line if ALL conditions are met:
- Same speaker
- Combined character count (with the joining space) ≤ 20
- Previous segment doesn't end with `.` `?` `!`
- Current line doesn't already contain a full stop
- Time gap between segments < 0.4s (MERGE_GAP_LIMIT)

The 0.4s gap limit prevents merging across noticeable pauses, which would keep a subtitle on screen during silence.

Each line is always a single speaker.

## Stage 4: Lines → Cues

**Goal:** Pair lines into subtitle cues of 1–2 lines each.

**Oversized lines** (>20ch) become their own cue, split into two balanced lines at the best eojeol boundary (preferring full-stop boundaries).

**Default is single-line cues.** Two lines only get paired if at least one line **needs** merging:
- Duration < 0.6s (too brief — would flash on screen), OR
- Character density > 10 ch/s (too dense to read comfortably; MAX_CHARS_PER_SECOND)

When pairing, these guards must also pass:
- Second line ≤ 20ch
- Time gap < 0.4s

**Rebalancing:** Same-speaker pairs get flattened and re-split at the most balanced eojeol boundary (preferring full-stop boundaries). Cross-speaker pairs keep their lines as-is.

**Post-pass:** Any single-line cue with a mid-text full stop is split into two lines at that eojeol boundary.

## Stage 5: Cues → SRT

- Sentence-final full stops are stripped from line ends (Korean subtitles usually omit them); `?`, `!`, commas and ellipses are kept
- Cue end times are extended by 0.5s (CUE_LINGER), capped at the next cue's start time, so subtitles don't disappear the instant speech ends

## Anki Sentence Segmentation

`bunsetsu_to_anki_cues()` in `srt_common.py` builds one cue per sentence. It is used in two places:
- `srt_anki.py` writes it as `<stem>.anki.srt`, which is passed to [mattvsjapan's fork of subs2cia](https://github.com/mattvsjapan/subs2cia) together with the video (`subs2cia srs -i video.mp4 video.anki.srt ...`). The fork's own JSON card mode is Japanese-only (MeCab), so Korean goes through this SRT instead.
- `srt_translate.py` uses it as the basis for the translate variant.

The algorithm takes a completely different path from the watch variant. Instead of the segment → line → cue pipeline, it builds cues directly from eojeol with sentence-level grouping.

### Sentence Splitting

Eojeol are accumulated into a cue until a split point is reached:
- **Sentence-ending punctuation** (`.` `?` `!`) — always starts a new cue
- **Speaker changes** — always starts a new cue
- **Time gaps ≥ 0.4s** (MERGE_GAP_LIMIT) — always starts a new cue
- **Commas** — conditionally starts a new cue (see below)

### Comma Splitting

Long sentences without periods would produce unwieldy cards. Commas are used as secondary split points, but only when the cue is long enough:

- At a comma, if the current cue has **≥ 3 eojeol**, split into a new cue
- **Orphan protection:** Do NOT split if BOTH conditions are true:
  - The next section (up to the next comma/period/end) is **≤ 1 eojeol**
  - The current cue is **≤ 3 eojeol**

This prevents short trailing fragments like `진짜.` from being stranded as their own cue, while still splitting at commas in genuinely long sentences.

### No Line Limits

Unlike the watch variant, Anki cues are always single-line with no character limit. The goal is one complete thought per card, regardless of length. The Anki SRT keeps sentence punctuation and uses the exact speech times (no linger — subs2cia adds its own padding).

## Translate Variant

The translate variant builds on the Anki cues by merging adjacent small cues into larger translation-friendly blocks.

### Merge Pass

Starting from the Anki cues, adjacent cues are merged if:
- Time gap between them is **< 0.4s** (MERGE_GAP_LIMIT)
- Combined eojeol count is **≤ 10** (TRANSLATE_MAX_TOKENS)

Merging is allowed across speakers — cross-speaker cues get separate lines within the same block, with each speaker's content on its own line.

### Speaker Dashes

When a cue contains multiple speakers, each speaker's line is prefixed with `- ` (Netflix-style) in the SRT output. This makes speaker changes visually clear both for human readers and for the translation LLM. The HTML visualization also shows these dashes.

### Translation Pipeline Integration

The translate SRT is the input for the parallel translation pipeline (`translate-srt.md`), which translates into German by default. The reassembly script (`srt_reassemble.py`) handles formatting programmatically:
- **Merged dash fix:** If the LLM collapses `- foo\n- bar` into `- foo - bar`, the script splits them back apart by detecting ` - ` within lines starting with `- `
- **Long line balancing:** Any line over 50 characters is split into two balanced lines at the nearest word boundary
- These fixes mean the translation prompt can stay simple — no need for verbose formatting instructions

## Key Constants

| Constant | Value | Purpose |
|---|---|---|
| `GAP_THRESHOLD` | 0.1s | Minimum gap to force a segment split |
| `MERGE_GAP_LIMIT` | 0.4s | Segments/lines this far apart can never merge |
| `LINE_CHAR_LIMIT` | 20 | Max characters per line during merging (spaces count) |
| `MIN_SEGMENT_CHARS` | 8 | Segments smaller than this merge back into previous |
| `CUE_LINGER` | 0.5s | How long a cue stays on screen after speech ends |
| `MIN_LINE_DURATION` | < 0.6s | Line needs to pair with neighbor |
| `MAX_CHARS_PER_SECOND` | > 10 ch/s | Line needs to pair with neighbor |
| `ANKI_COMMA_TOKEN_LIMIT` | 3 | Split at commas when cue has this many eojeol |
| `ANKI_ORPHAN_NEXT_MAX` | 1 | Don't split if next section is this small... |
| `ANKI_ORPHAN_CUR_MAX` | 3 | ...and current cue is this small |
| `TRANSLATE_MAX_TOKENS` | 10 | Max eojeol per translate cue after merging |

## Design Philosophy

1. **Split first, merge later.** It's easier to combine things that are too small than to break apart things that are too large. Every possible boundary is created first, then selectively removed.

2. **Periods end lines.** A full stop should never appear mid-line. This is enforced at every stage: segment merge-back, line merging, cue rebalancing, and a final post-pass.

3. **Timing-based cue pairing.** Rather than always creating two-line cues, we default to single-line and only pair when a line would be too brief or too dense to read on its own.

4. **Eojeol boundaries for all splits.** Every line break falls between two eojeol, never mid-word.

## Dependencies

None beyond the Python standard library (`requests` is only needed by `transcribe.py`).

## Usage

```bash
python3.11 scripts/srt_watch.py <transcript.json>
python3.11 scripts/srt_anki.py <transcript.json>
python3.11 scripts/srt_translate.py <transcript.json>
```

Pass `--html` to any of these scripts to also generate an HTML debug visualization.

Outputs:
- `<name>.srt` — watch subtitle file
- `<name>.anki.srt` — one sentence per cue, card source for subs2cia
- `<name>.translate.srt` — translate subtitle file (merged cues for translation pipeline)

Anki card generation then runs through subs2cia with the sentence SRT:
```bash
subs2cia srs -i video.mp4 video.anki.srt -p 500 -N -d out_srs --export-header-row
```
