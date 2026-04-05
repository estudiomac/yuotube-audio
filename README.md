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
| `--preset PRESET` | Silence detection preset: `speech` or `music` | `speech` |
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

Explicit `--silence-db` and `--min-silence-sec` values override the preset.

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
└── 2026-04-06/
    ├── segment_001.m4a
    ├── segment_002.m4a
    ├── segment_003.m4a
    └── ...
```

- Each run creates a date-based subdirectory (`YYYY-MM-DD`)
- If you run it again on the same day, numbering continues from the first free index, and existing files are not overwritten

## How Splitting Works

1. The audio is analyzed with the `ffmpeg silencedetect` filter to find all silent intervals
2. The cut point is placed at the **midpoint** of each silent interval, which preserves track fade-out and fade-in transitions
3. Segments are extracted in parallel (up to 8 workers) using stream copy (fast) or re-encoding (`--reencode`, more accurate)
