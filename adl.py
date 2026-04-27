#!/usr/bin/env python3
"""
Download YouTube audio and split into segments at silence (ffmpeg silencedetect).
Requires ffmpeg/ffprobe in PATH.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# Default folder for segments (and --keep-temp full file); relative to cwd.
DEFAULT_OUTPUT_DIR = Path("out")
# m4a/AAC: target bitrate when converting or when source is below this (kbps).
M4A_MIN_KBPS = 256

PRESETS: dict[str, dict[str, float]] = {
    "speech": {"silence_db": -40.0, "min_silence_sec": 1.0},
    "music":  {"silence_db": -30.0, "min_silence_sec": 0.4},
}


def _require_tools() -> None:
    for name in ("ffmpeg", "ffprobe"):
        if shutil.which(name) is None:
            sys.stderr.write(f"error: '{name}' not found in PATH; install ffmpeg.\n")
            sys.exit(1)


def ffprobe_duration(path: Path) -> float:
    r = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        sys.stderr.write(r.stderr or r.stdout or "ffprobe failed\n")
        sys.exit(1)
    try:
        return float(r.stdout.strip())
    except ValueError:
        sys.stderr.write("ffprobe: could not parse duration\n")
        sys.exit(1)


def ffprobe_audio_bitrate_bps(path: Path) -> int | None:
    r = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=bit_rate",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        return None
    s = (r.stdout or "").strip()
    if not s or s == "N/A":
        return None
    try:
        return int(s)
    except ValueError:
        return None


def ensure_m4a_min_bitrate(path: Path, min_kbps: int = M4A_MIN_KBPS) -> None:
    """Re-encode to AAC if bitrate is unknown or below min_kbps (yt-dlp often uses stream copy for AAC)."""
    bps = ffprobe_audio_bitrate_bps(path)
    min_bps = min_kbps * 1000
    if bps is not None and bps >= min_bps:
        return
    tmp = path.with_name(path.name + ".tmp.m4a")
    r = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(path),
            "-vn",
            "-c:a",
            "aac",
            "-b:a",
            f"{min_kbps}k",
            str(tmp),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if r.returncode != 0:
        sys.stderr.write(r.stderr or "ffmpeg re-encode for min bitrate failed\n")
        sys.exit(1)
    tmp.replace(path)


_RE_SILENCE_START = re.compile(r"silence_start:\s*([\d.]+)")
_RE_SILENCE_END = re.compile(r"silence_end:\s*([\d.]+)")


def parse_silence_intervals(stderr_text: str) -> list[tuple[float, float]]:
    """Parse ffmpeg silencedetect stderr; return (start, end) silence ranges in order."""
    pending: float | None = None
    intervals: list[tuple[float, float]] = []
    for line in stderr_text.splitlines():
        m_start = _RE_SILENCE_START.search(line)
        if m_start:
            pending = float(m_start.group(1))
            continue
        m_end = _RE_SILENCE_END.search(line)
        if m_end and pending is not None:
            end = float(m_end.group(1))
            intervals.append((pending, end))
            pending = None
    intervals.sort(key=lambda x: x[0])
    return intervals


def run_silencedetect(
    path: Path, noise_db: float, min_silence_sec: float
) -> list[tuple[float, float]]:
    af = f"silencedetect=noise={noise_db}dB:d={min_silence_sec}"
    r = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-af",
            af,
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    combined = (r.stderr or "") + "\n" + (r.stdout or "")
    return parse_silence_intervals(combined)


def align_cut_to_silence(
    cut_point: float,
    silences: list[tuple[float, float]],
    search_window: float,
    tail_pad: float,
) -> float:
    """Снять точку резки на хвост ближайшего интервала тишины.

    Если в окне ±search_window от cut_point есть интервал (ss, se), вернёт
    max(ss, se - tail_pad) — у предыдущего трека сохранится всё затухание,
    а у следующего трека останется маленький tail_pad тишины перед началом.
    Если рядом тишины нет, cut_point возвращается без изменений.
    """
    best: tuple[float, float] | None = None
    best_dist = float("inf")
    for ss, se in silences:
        if ss <= cut_point <= se:
            dist = 0.0
        elif cut_point < ss:
            dist = ss - cut_point
        else:
            dist = cut_point - se
        if dist > search_window:
            continue
        if dist < best_dist:
            best_dist = dist
            best = (ss, se)
    if best is None:
        return cut_point
    ss, se = best
    return max(ss, se - tail_pad)


def chapter_segments(
    chapters: list[dict],
    silences: list[tuple[float, float]],
    search_window: float,
    tail_pad: float,
) -> tuple[list[tuple[float, float]], list[str | None]]:
    """Build segments from YouTube chapter marks, snapping inner boundaries
    to the tail of the nearest silence interval.

    The very first start and the very last end are kept as-is (they're the
    clip edges). Each internal boundary chapters[i].end_time becomes
    align_cut_to_silence(end, silences, ...). If a snap would land at or
    before the previous accepted cut (non-monotonic), we keep the original
    chapter boundary instead.
    """
    titles = [ch.get("title") for ch in chapters]
    raw_starts = [ch["start_time"] for ch in chapters]
    raw_ends = [ch["end_time"] for ch in chapters]

    boundaries = [raw_starts[0]]
    for end in raw_ends[:-1]:
        cut = align_cut_to_silence(end, silences, search_window, tail_pad)
        if cut <= boundaries[-1]:
            cut = end
        boundaries.append(cut)
    boundaries.append(raw_ends[-1])

    segments = list(zip(boundaries[:-1], boundaries[1:]))
    return segments, titles


def nonsilent_segments(
    silence: list[tuple[float, float]],
    total_duration: float,
    tail_pad: float = 0.1,
) -> list[tuple[float, float]]:
    """Split [0, total_duration] at silence intervals, cutting near silence_end.

    Cut sits at max(ss, se - tail_pad) so the previous segment keeps all of
    its fade-out (audio that drops below the silencedetect threshold but is
    still audible), while the next segment opens with tail_pad seconds of
    pre-roll silence.
    """
    if total_duration <= 0:
        return []
    merged: list[tuple[float, float]] = []
    for a, b in silence:
        if b <= a:
            continue
        if not merged or a > merged[-1][1]:
            merged.append((a, b))
        else:
            prev_a, prev_b = merged[-1]
            merged[-1] = (prev_a, max(prev_b, b))

    out: list[tuple[float, float]] = []
    cursor = 0.0
    for ss, se in merged:
        cut = max(ss, se - tail_pad)
        if cursor < cut:
            out.append((cursor, cut))
        cursor = cut
    if cursor < total_duration:
        out.append((cursor, total_duration))
    return out


def cut_segment(
    src: Path,
    start: float,
    end: float,
    out_path: Path,
    reencode: bool,
    audio_codec: str,
) -> None:
    duration = max(0.0, end - start)
    if duration <= 0:
        return

    if reencode:
        if audio_codec == "mp3":
            codec_args = ["-c:a", "libmp3lame", "-q:a", "2"]
        elif audio_codec == "aac":
            codec_args = ["-c:a", "aac", "-b:a", f"{M4A_MIN_KBPS}k"]
        elif audio_codec == "opus":
            codec_args = ["-c:a", "libopus", "-b:a", "128k"]
        else:
            codec_args = ["-c:a", "aac", "-b:a", f"{M4A_MIN_KBPS}k"]

        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{start:.6f}",
            "-i",
            str(src),
            "-t",
            f"{duration:.6f}",
            *codec_args,
            str(out_path),
        ]
    else:
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-ss",
            f"{start:.6f}",
            "-i",
            str(src),
            "-t",
            f"{duration:.6f}",
            "-c",
            "copy",
            str(out_path),
        ]
    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        msg = r.stderr.strip() if r.stderr.strip() else "ffmpeg segment failed"
        raise RuntimeError(f"segment {out_path.name}: {msg}")


def sanitize_filename(name: str) -> str:
    """Remove or replace characters unsafe for filenames."""
    name = re.sub(r'[<>:"/\\|?*]', "", name)
    name = name.strip(". ")
    return name or "download"


def download_youtube_audio(url: str, work_dir: Path, audio_format: str) -> tuple[Path, str, list[dict] | None]:
    """Download audio and return (file_path, video_title, chapters)."""
    try:
        import yt_dlp
    except ImportError:
        sys.stderr.write("error: install yt-dlp: pip install -r requirements.txt\n")
        sys.exit(1)

    preferred = "m4a" if audio_format == "best" else audio_format
    pp: dict = {
        "key": "FFmpegExtractAudio",
        "preferredcodec": preferred,
    }
    if preferred == "m4a":
        pp["preferredquality"] = str(M4A_MIN_KBPS)

    ydl_opts: dict = {
        "format": "bestaudio/best",
        "outtmpl": str(work_dir / "download.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "postprocessors": [pp],
        "remote_components": {"ejs:github"},
    }

    title = "download"
    chapters = None
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if info and info.get("title"):
            title = sanitize_filename(info["title"])
        if info and info.get("chapters"):
            chapters = info["chapters"]

    matches = sorted(work_dir.glob("download.*"))
    if not matches:
        sys.stderr.write("error: downloaded file not found after yt-dlp\n")
        sys.exit(1)
    out = matches[-1]
    if preferred == "m4a" and out.suffix.lower() in (".m4a", ".aac", ".mp4", ".m4v"):
        ensure_m4a_min_bitrate(out)
    return out, title, chapters


def next_track_number(directory: Path, ext: str) -> int:
    """Return the first track number not yet taken in *directory*."""
    existing = set()
    for p in directory.glob(f"track_*.{ext}"):
        m = re.search(r"track_(\d+)", p.stem)
        if m:
            existing.add(int(m.group(1)))
    n = 1
    while n in existing:
        n += 1
    return n


def existing_tracks_duration(directory: Path, ext: str) -> float | None:
    """Sum durations of existing track_*.ext files. Return None if no tracks found."""
    tracks = sorted(directory.glob(f"track_*.{ext}"))
    if not tracks:
        return None
    total = 0.0
    for t in tracks:
        r = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(t),
            ],
            capture_output=True, text=True, check=False,
        )
        try:
            total += float(r.stdout.strip())
        except (ValueError, AttributeError):
            continue
    return total


def pick_extension(src: Path, reencode: bool, audio_codec: str) -> str:
    if reencode:
        return {"mp3": "mp3", "aac": "m4a", "opus": "opus"}.get(audio_codec, "m4a")
    return src.suffix.lstrip(".") or "m4a"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download YouTube audio and split at silence (ffmpeg silencedetect)."
    )
    parser.add_argument("url", nargs="?", help="YouTube URL (omit with --no-download)")
    parser.add_argument(
        "--output-dir",
        "-o",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Directory for downloaded processing output (segments, --keep-temp); default: {DEFAULT_OUTPUT_DIR!s}",
    )
    parser.add_argument(
        "--no-download",
        type=Path,
        metavar="FILE",
        default=None,
        help="Skip download; split this local audio/video file",
    )
    parser.add_argument(
        "--audio-format",
        choices=("m4a", "mp3", "opus", "best"),
        default="m4a",
        help=(
            "Target format for yt-dlp FFmpegExtractAudio (default: m4a; best=m4a). "
            f"m4a is encoded at ≥{M4A_MIN_KBPS} kbps after download."
        ),
    )
    parser.add_argument(
        "--silence-db",
        type=float,
        default=None,
        help="silencedetect noise threshold in dB (default: from preset)",
    )
    parser.add_argument(
        "--min-silence-sec",
        type=float,
        default=None,
        help="Minimum silence duration to detect (default: from preset)",
    )
    parser.add_argument(
        "--preset",
        choices=(*PRESETS, "chapters"),
        default=None,
        help="Splitting preset: 'speech' (-40 dB, 1.0 s), 'music' (-30 dB, 0.4 s), or 'chapters' (cut at YouTube chapter marks). Overridden by explicit --silence-db / --min-silence-sec.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print segments that would be created without writing any files.",
    )
    parser.add_argument(
        "--min-segment-sec",
        type=float,
        default=0.5,
        help="Drop segments shorter than this (default: 0.5)",
    )
    parser.add_argument(
        "--cut-tail-pad",
        type=float,
        default=0.1,
        help=(
            "Seconds of pre-roll silence to leave at the start of each new "
            "segment. Cut sits at silence_end - tail_pad so the previous "
            "segment keeps its full fade-out (default: 0.1)."
        ),
    )
    parser.add_argument(
        "--cut-search-window",
        type=float,
        default=3.0,
        help=(
            "Window (in seconds) around each chapter boundary or candidate "
            "cut to search for a real silence interval to snap to "
            "(default: 3.0)."
        ),
    )
    parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="Keep full source file in output dir as download_full<ext>",
    )
    parser.add_argument(
        "--reencode",
        action="store_true",
        help="Re-encode segments (more accurate cuts; slower). Default is stream copy.",
    )
    parser.add_argument(
        "--reencode-codec",
        choices=("aac", "mp3", "opus"),
        default="aac",
        help="Audio codec when --reencode (default: aac)",
    )
    args = parser.parse_args()

    silence_preset = PRESETS["speech" if args.preset in (None, "chapters") else args.preset]
    if args.silence_db is None:
        args.silence_db = silence_preset["silence_db"]
    if args.min_silence_sec is None:
        args.min_silence_sec = silence_preset["min_silence_sec"]

    _require_tools()

    work_dir: Path | None = None
    chapters: list[dict] | None = None
    if args.no_download is not None:
        if not args.no_download.is_file():
            sys.stderr.write(f"error: file not found: {args.no_download}\n")
            sys.exit(1)
        audio_path = args.no_download.resolve()
        base_name = args.no_download.stem
    else:
        if not args.url:
            parser.error("URL is required unless --no-download is set")
        work_dir = Path(tempfile.mkdtemp(prefix="yt_audio_"))
        audio_path, base_name, chapters = download_youtube_audio(args.url, work_dir, args.audio_format)

    try:
        now = datetime.now()
        args.output_dir = args.output_dir / now.strftime("%Y-%m-%d")
        if not args.dry_run:
            args.output_dir.mkdir(parents=True, exist_ok=True)

        duration = ffprobe_duration(audio_path)
        ext = pick_extension(audio_path, args.reencode, args.reencode_codec)
        tracks_dir = args.output_dir / base_name

        # Save main file as {Title}.ext
        if not args.dry_run:
            main_dest = args.output_dir / f"{base_name}.{ext}"
            if not main_dest.exists():
                shutil.copy2(audio_path, main_dest)
                sys.stdout.write(f"Saved: {main_dest}\n")

        # Check for duplicates: compare source duration with existing tracks
        if tracks_dir.is_dir():
            existing_dur = existing_tracks_duration(tracks_dir, ext)
            if existing_dur is not None and abs(existing_dur - duration) < 5.0:
                sys.stdout.write(
                    f"Skipped: '{base_name}' already split "
                    f"({existing_dur:.0f}s ≈ {duration:.0f}s source)\n"
                )
                sys.exit(0)

        # --- Determine segments: chapters or silence detection ---
        chapter_titles: list[str | None] | None = None
        use_chapters = args.preset == "chapters" and chapters
        if use_chapters:
            silences = run_silencedetect(
                audio_path, args.silence_db, args.min_silence_sec
            )
            segments, chapter_titles = chapter_segments(
                chapters,
                silences,
                args.cut_search_window,
                args.cut_tail_pad,
            )
        else:
            if args.preset == "chapters":
                sys.stderr.write("note: no chapters found; falling back to silence detection.\n")
            silences = run_silencedetect(audio_path, args.silence_db, args.min_silence_sec)
            segments = nonsilent_segments(silences, duration, tail_pad=args.cut_tail_pad)
            segments = [(a, b) for a, b in segments if (b - a) >= args.min_segment_sec]

        if args.dry_run:
            total_audio = sum(b - a for a, b in segments)
            print(f"Output directory: {tracks_dir}")
            mode = "chapters" if use_chapters else "silence detection"
            print(f"Dry run ({mode}): {len(segments)} segment(s) would be created")
            if chapter_titles:
                print(f"{'#':>4}  {'Start':>10}  {'End':>10}  {'Duration':>10}  Title")
                print(f"{'─'*4}  {'─'*10}  {'─'*10}  {'─'*10}  {'─'*30}")
                for i, ((a, b), title) in enumerate(zip(segments, chapter_titles), start=1):
                    name = title or f"track_{i:02d}"
                    print(f"{i:>4}  {a:>10.2f}s  {b:>10.2f}s  {b-a:>9.2f}s  {name}")
                print(f"{'─'*4}  {'─'*10}  {'─'*10}  {'─'*10}  {'─'*30}")
            else:
                print(f"{'#':>4}  {'Start':>10}  {'End':>10}  {'Duration':>10}")
                print(f"{'─'*4}  {'─'*10}  {'─'*10}  {'─'*10}")
                for i, (a, b) in enumerate(segments, start=1):
                    print(f"{i:>4}  {a:>10.2f}s  {b:>10.2f}s  {b-a:>9.2f}s")
                print(f"{'─'*4}  {'─'*10}  {'─'*10}  {'─'*10}")
            print(f"{'':>4}  {'Total coverage:':>22}  {total_audio:>9.2f}s")
            sys.exit(0)

        tracks_dir.mkdir(parents=True, exist_ok=True)
        start_num = next_track_number(tracks_dir, ext)

        if not segments:
            sys.stderr.write(
                "warning: no nonsilent segments after filtering; "
                "writing full file as single track.\n"
            )
            dest = tracks_dir / f"track_{start_num:02d}.{ext}"
            shutil.copy2(audio_path, dest)
            sys.stdout.write(f"Wrote {dest}\n")
            sys.exit(0)

        if chapter_titles:
            jobs = []
            for i, ((start, end), title) in enumerate(
                zip(segments, chapter_titles), start=start_num
            ):
                name = sanitize_filename(title) if title else f"track_{i:02d}"
                jobs.append((i, start, end, tracks_dir / f"{i:02d} - {name}.{ext}"))
        else:
            jobs = [
                (i, start, end, tracks_dir / f"track_{i:02d}.{ext}")
                for i, (start, end) in enumerate(segments, start=start_num)
            ]
        errors: list[str] = []

        def _cut(job: tuple) -> tuple:
            _, start, end, out_path = job
            cut_segment(audio_path, start, end, out_path, args.reencode, args.reencode_codec)
            return job

        max_workers = min(8, len(jobs))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_job = {executor.submit(_cut, job): job for job in jobs}
            for future in concurrent.futures.as_completed(future_to_job):
                i, start, end, out_path = future_to_job[future]
                try:
                    future.result()
                    sys.stdout.write(f"Wrote {out_path}  ({start:.2f}s – {end:.2f}s)\n")
                except Exception as exc:
                    errors.append(str(exc))
                    sys.stderr.write(f"error: {exc}\n")

        if errors:
            sys.stderr.write(f"{len(errors)} segment(s) failed.\n")
            sys.exit(1)

        if not use_chapters and not silences and len(segments) == 1:
            sys.stderr.write(
                "note: no silence intervals detected; single segment (full length).\n"
            )

    finally:
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
