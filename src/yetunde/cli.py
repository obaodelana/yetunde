import argparse
import asyncio
import inspect
import sys
import threading
from typing import Any, Dict, List, Optional, Sequence

from rich.console import Console, Group
from rich.filesize import decimal
from rich.live import Live
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    ProgressColumn,
    SpinnerColumn,
    Task,
    TaskID,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.text import Text

from .enums import AudioFormat, AudioQuality, VideoFormat, VideoQuality
from .errors import YetundeError
from .interface import audio_download, download, video_download

_TITLE_WIDTH = 32


def _truncate_title(title: str, width: int = _TITLE_WIDTH) -> str:
    clean = " ".join(title.split())
    if len(clean) > width:
        return clean[: width - 1] + "…"
    return clean.ljust(width)


def _format_eta(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    total = int(seconds)
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _format_speed(speed: Optional[float]) -> str:
    if not speed or speed <= 0:
        return ""
    return f"{decimal(int(speed))}/s"


class _TrackStatusColumn(ProgressColumn):
    """Renders either a post-processing status message or download percentage, speed, and ETA."""

    def render(self, task: Task) -> Text:
        status_text = task.fields.get("status_text")
        if status_text:
            return Text(status_text, style="yellow")

        parts: List[str] = []
        if task.total and task.total > 0:
            pct = min(100.0, (task.completed / task.total) * 100.0)
            parts.append(f"{pct:5.1f}%")
        elif task.completed:
            parts.append(decimal(int(task.completed)))

        speed = _format_speed(task.fields.get("dl_speed"))
        if speed:
            parts.append(speed)

        eta = task.fields.get("dl_eta")
        if eta is not None:
            parts.append(f"ETA {_format_eta(eta)}")

        return Text("  ".join(parts), style="cyan")


class _RichProgressManager:
    """Thread-safe Rich progress UI with an overall bar (for playlists/bulk) and per-track bars."""

    def __init__(self, console: Console) -> None:
        self.console = console
        self._lock = threading.Lock()
        self._track_tasks: Dict[str, TaskID] = {}
        self._overall_task: Optional[TaskID] = None
        self._fetching_task: Optional[TaskID] = None

        self._fetching_progress = Progress(
            SpinnerColumn(),
            TextColumn("[cyan]{task.description}"),
            TimeElapsedColumn(),
            console=console,
        )
        self._overall_progress = Progress(
            TextColumn("[bold cyan]{task.description}"),
            BarColumn(bar_width=32),
            MofNCompleteColumn(),
            TaskProgressColumn(),
            TimeElapsedColumn(),
            console=console,
        )
        self._track_progress = Progress(
            TextColumn("  {task.description}"),
            BarColumn(bar_width=28),
            _TrackStatusColumn(),
            console=console,
        )
        self._live = Live(
            Group(
                self._fetching_progress,
                self._overall_progress,
                self._track_progress,
            ),
            console=console,
            refresh_per_second=10,
            transient=True,
        )

    def __enter__(self) -> "_RichProgressManager":
        self._live.__enter__()
        self._fetching_task = self._fetching_progress.add_task(
            "Fetching metadata...", total=None
        )
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self._live.__exit__(exc_type, exc_val, exc_tb)

    def _clear_fetching(self) -> None:
        if self._fetching_task is not None:
            self._fetching_progress.remove_task(self._fetching_task)
            self._fetching_task = None

    def _get_or_create_track(self, url: str, info_dict: Dict[str, Any]) -> TaskID:
        title = info_dict.get("title") or info_dict.get("id") or url
        label = _truncate_title(str(title))
        task_id = self._track_tasks.get(url)
        if task_id is None:
            task_id = self._track_progress.add_task(
                label,
                total=None,
                status_text="Starting...",
                dl_speed=None,
                dl_eta=None,
            )
            self._track_tasks[url] = task_id
        else:
            self._track_progress.update(task_id, description=label)
        return task_id

    def on_total(self, total: int) -> None:
        with self._lock:
            self._clear_fetching()
            if self._overall_task is None:
                self._overall_task = self._overall_progress.add_task(
                    "Overall", total=total
                )
            else:
                self._overall_progress.update(self._overall_task, total=total)

    def on_progress(self, url: str, d: Dict[str, Any]) -> None:
        with self._lock:
            self._clear_fetching()
            info_dict = d.get("info_dict") or {}
            task_id = self._get_or_create_track(url, info_dict)
            status = d.get("status")

            if status == "downloading":
                downloaded = d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                if not total and d.get("fragment_count"):
                    total = d.get("fragment_count")
                    downloaded = d.get("fragment_index") or 0
                self._track_progress.update(
                    task_id,
                    total=total,
                    completed=downloaded,
                    status_text="",
                    dl_speed=d.get("speed"),
                    dl_eta=d.get("eta"),
                )
            elif status == "finished":
                total = d.get("total_bytes") or d.get("downloaded_bytes") or 1
                self._track_progress.update(
                    task_id,
                    total=total,
                    completed=total,
                    status_text="Processing...",
                    dl_speed=None,
                    dl_eta=None,
                )

    def on_postprocessor(self, url: str, d: Dict[str, Any]) -> None:
        with self._lock:
            self._clear_fetching()
            info_dict = d.get("info_dict") or {}
            task_id = self._get_or_create_track(url, info_dict)
            if d.get("status") == "started":
                pp = d.get("postprocessor") or ""
                if "ExtractAudio" in pp:
                    label = "Converting audio..."
                elif "Merger" in pp:
                    label = "Merging streams..."
                elif "VideoConvertor" in pp:
                    label = "Converting video..."
                else:
                    label = "Processing..."
                self._track_progress.update(
                    task_id,
                    status_text=label,
                    dl_speed=None,
                    dl_eta=None,
                )

    def complete_track(self, item: Dict[str, Any]) -> bool:
        with self._lock:
            self._clear_fetching()
            url = item.get("url")
            if url and url in self._track_tasks:
                self._track_progress.remove_task(self._track_tasks.pop(url))
            if self._overall_task is not None:
                self._overall_progress.advance(self._overall_task, 1)

        if item.get("status") == "error":
            self.console.print(
                f"[red]✗[/red] Error downloading {item.get('url')}: {item.get('error')}",
                highlight=False,
            )
            return False

        self.console.print(
            f"[green]✓[/green] Downloaded: {item.get('path')} ({item.get('quality')})",
            highlight=False,
        )
        return True


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yetunde",
        description="Download YouTube audio or video using yt-dlp.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Common options shared by both subcommands
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "-o",
        "--filename",
        default=None,
        help="Output filename template (yt-dlp formatting).",
    )
    common.add_argument(
        "--retries",
        type=int,
        default=3,
        help="Number of download retries (default: 3).",
    )
    common.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show verbose yt-dlp output.",
    )

    # Audio subcommand
    audio_parser = subparsers.add_parser(
        "audio",
        parents=[common],
        help="Download audio from a URL, list of URLs, playlist, or channel.",
    )
    audio_parser.add_argument(
        "-q",
        "--quality",
        choices=[q.value for q in AudioQuality],
        default=AudioQuality.HIGH.value,
        help=f"Audio quality (default: {AudioQuality.HIGH.value}).",
    )
    audio_parser.add_argument(
        "-f",
        "--format",
        choices=[f.value for f in AudioFormat],
        default=AudioFormat.MP3.value,
        help=f"Audio format (default: {AudioFormat.MP3.value}).",
    )
    audio_parser.add_argument(
        "url",
        nargs="+",
        help="One or more video, playlist, or channel URLs.",
    )

    # Video subcommand
    video_parser = subparsers.add_parser(
        "video",
        parents=[common],
        help="Download video from a URL, list of URLs, playlist, or channel.",
    )
    video_parser.add_argument(
        "-q",
        "--quality",
        choices=[q.value for q in VideoQuality],
        default=VideoQuality.RES_1080P.value,
        help=f"Video quality (default: {VideoQuality.RES_1080P.value}).",
    )
    video_parser.add_argument(
        "-f",
        "--format",
        choices=[f.value for f in VideoFormat],
        default=VideoFormat.MP4.value,
        help=f"Video format (default: {VideoFormat.MP4.value}).",
    )
    video_parser.add_argument(
        "--no-audio",
        action="store_true",
        help="Download video stream only (without audio).",
    )
    video_parser.add_argument(
        "url",
        nargs="+",
        help="One or more video, playlist, or channel URLs.",
    )

    return parser


def _print_result(item: dict) -> bool:
    if item.get("status") == "error":
        print(
            f"Error downloading {item.get('url')}: {item.get('error')}",
            file=sys.stderr,
        )
        return False
    print(f"Downloaded: {item.get('path')} ({item.get('quality')})")
    return True


async def _consume_async_gen(gen, on_item) -> bool:
    all_ok = True
    async for item in gen:
        if not on_item(item):
            all_ok = False
    return all_ok


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    urls: List[str] = args.url
    url_input = urls[0] if len(urls) == 1 else urls
    quiet = not args.verbose
    console = Console()
    use_rich = quiet and console.is_terminal

    def _invoke(extra_kwargs: Dict[str, Any]):
        if args.command == "audio":
            return audio_download(
                url_input,
                format=AudioFormat(args.format),
                quality=AudioQuality(args.quality),
                filename=args.filename,
                retries=args.retries,
                quiet=quiet,
                **extra_kwargs,
            )
        dl_func = video_download if args.no_audio else download
        return dl_func(
            url_input,
            format=VideoFormat(args.format),
            quality=VideoQuality(args.quality),
            filename=args.filename,
            retries=args.retries,
            quiet=quiet,
            **extra_kwargs,
        )

    try:
        if use_rich:
            with _RichProgressManager(console) as ui:
                result = _invoke(
                    {
                        "progress_hook": ui.on_progress,
                        "postprocessor_hook": ui.on_postprocessor,
                        "on_total": ui.on_total,
                    }
                )
                if inspect.isasyncgen(result):
                    ok = asyncio.run(_consume_async_gen(result, ui.complete_track))
                    return 0 if ok else 1
                return 0 if ui.complete_track(result) else 1

        result = _invoke({})
        if inspect.isasyncgen(result):
            ok = asyncio.run(_consume_async_gen(result, _print_result))
            return 0 if ok else 1

        return 0 if _print_result(result) else 1
    except (YetundeError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
