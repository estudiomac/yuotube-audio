# adl — Audio Downloader & Splitter

CLI utility for downloading audio from YouTube and automatically splitting it into separate tracks based on pauses between them.

## Requirements

- **Python 3.10+**
- **ffmpeg** and **ffprobe** — installed system-wide and available in `PATH`
- **yt-dlp** — installed via `pip`

## Installation

```bash
# Clone the repository
git clone <repo-url> && cd yuotube-audio

# Create a virtual environment and install dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Quick Start

```bash
source .venv/bin/activate

# Download and split audio from YouTube
python adl.py "https://www.youtube.com/watch?v=..."

# Split a local file
python adl.py --no-download mix.m4a
```

Segments are saved as `out/YYYY-MM-DD/segment_001.m4a`, `segment_002.m4a`, and so on.

## Usage

```
python adl.py [URL] [options]
```

### Main Options

| Option | Description | Default |
|---|---|---|
| `URL` | YouTube video URL | — |
| `--no-download FILE` | Skip download and split a local file | — |
| `-o`, `--output-dir DIR` | Base output directory | `out` |
| `--audio-format FORMAT` | Audio format: `m4a`, `mp3`, `opus`, `best` | `m4a` |
| `--preset PRESET` | Splitting preset: `speech`, `music`, or `chapters` | `speech` |
| `--dry-run` | Show segments without writing files | — |

### Silence Detection Tuning

| Option | Description | Default |
|---|---|---|
| `--silence-db DB` | Silence threshold in dB (the closer to 0, the more pauses will be found) | from preset |
| `--min-silence-sec SEC` | Minimum pause duration used for splitting | from preset |
| `--min-segment-sec SEC` | Discard segments shorter than this duration | `0.5` |

### Presets

| Preset | Threshold (dB) | Min. pause (sec) | When to use |
|---|---|---|---|
| `speech` | -40 | 1.0 | Podcasts, lectures, spoken content |
| `music` | -30 | 0.4 | Mixes, albums, DJ sets |
| `chapters` | — | — | YouTube videos with chapter marks in the description |

Explicit `--silence-db` and `--min-silence-sec` values override the preset (not applicable to `chapters`).

The `chapters` preset extracts chapter timestamps from YouTube video metadata and cuts at those points. Segments are named by chapter title (e.g., `01 - My Kind of Wrong.m4a`). If no chapters are found, it falls back to silence detection with `speech` defaults.

### Additional Options

| Option | Description |
|---|---|
| `--reencode` | Re-encode segments (more accurate cuts, but slower) |
| `--reencode-codec CODEC` | Codec used with `--reencode`: `aac`, `mp3`, `opus` (default: `aac`) |
| `--keep-temp` | Keep the full downloaded file as `download_full.<ext>` |

## Examples

### Split a Music Mix from YouTube

```bash
python adl.py "https://www.youtube.com/watch?v=abc123" --preset music
```

### Preview the Split Without Writing Files

```bash
python adl.py --no-download mix.m4a --preset music --dry-run
```

Output:
```
Output directory: out/2026-04-06
Dry run: 29 segment(s) would be created
   #       Start         End    Duration
────  ──────────  ──────────  ──────────
   1        0.00s      370.38s     370.38s
   2      370.38s      547.31s     176.93s
  ...
────  ──────────  ──────────  ──────────
             Total coverage:    5855.68s
```

### Fine-Tune the Threshold

```bash
# More aggressive splitting (finds quiet moments, not just complete silence)
python adl.py --no-download mix.m4a --preset music --silence-db -25 --dry-run

# Less aggressive (only obvious pauses)
python adl.py --no-download mix.m4a --preset music --silence-db -35 --dry-run
```

### Split by YouTube Chapters

```bash
python adl.py "https://www.youtube.com/watch?v=abc123" --preset chapters
```

Output:
```
out/2026-04-25/
└── Video Title/
    ├── 01 - My Kind of Wrong.m4a
    ├── 02 - Chrome and Bone.m4a
    ├── 03 - Same Damn Man.m4a
    └── ...
```

Preview chapters without writing files:
```bash
python adl.py "https://www.youtube.com/watch?v=abc123" --preset chapters --dry-run
```

### Split to MP3 with Re-encoding

```bash
python adl.py "https://www.youtube.com/watch?v=abc123" \
  --preset music \
  --audio-format mp3 \
  --reencode \
  --reencode-codec mp3
```

## Output File Structure

```
out/
└── 2026-04-25/
    ├── Video Title.m4a              # full source file
    └── Video Title/
        ├── track_01.m4a             # silence-based splitting
        ├── track_02.m4a
        └── ...
```

With `--preset chapters`:
```
out/
└── 2026-04-25/
    ├── Video Title.m4a
    └── Video Title/
        ├── 01 - Chapter Name.m4a
        ├── 02 - Another Chapter.m4a
        └── ...
```

- Each run creates a date-based subdirectory (`YYYY-MM-DD`)
- If you run it again on the same day, numbering continues from the first free index, and existing files are not overwritten

## How Splitting Works

**Silence-based** (`speech` / `music` presets):
1. The audio is analyzed with the `ffmpeg silencedetect` filter to find all silent intervals
2. The cut point is placed at the **midpoint** of each silent interval, which preserves track fade-out and fade-in transitions
3. Segments are extracted in parallel (up to 8 workers) using stream copy (fast) or re-encoding (`--reencode`, more accurate)

**Chapter-based** (`chapters` preset):
1. Chapter timestamps are extracted from YouTube video metadata (parsed from the video description by yt-dlp)
2. The audio is cut at exact chapter boundaries
3. Each segment is named after the chapter title
4. If no chapters are found, the tool falls back to silence-based splitting
