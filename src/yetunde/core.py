import yt_dlp
from yt_dlp.utils import DownloadError
import asyncio
import time
from typing import Optional, Dict, Any, List, Tuple, Callable

from .enums import AudioQuality, VideoQuality, AudioFormat, VideoFormat
from .errors import YetundeError


class _SilentLogger:
    def debug(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        pass


def get_audio_quality_format(quality: AudioQuality) -> str:
    if quality == AudioQuality.LOW:
        return "worstaudio"
    elif quality == AudioQuality.MEDIUM:
        return "bestaudio[abr<=128]"
    else:  # HIGH
        return "bestaudio"


def get_video_quality_format(quality: VideoQuality) -> str:
    height = quality.value.replace("p", "")
    return f"bestvideo[height<={height}]"


def _extract_playlist_entries(entries: Any, quiet: bool = True) -> List[str]:
    urls: List[str] = []
    for entry in entries or []:
        if not entry:
            continue
        if entry.get('_type') == 'playlist':
            nested_entries = entry.get('entries')
            if nested_entries:
                urls.extend(_extract_playlist_entries(nested_entries, quiet=quiet))
            else:
                nested_url = entry.get('webpage_url') or entry.get('url')
                if nested_url:
                    sub_urls, _ = _expand_playlist(nested_url, quiet=quiet)
                    urls.extend(sub_urls)
        else:
            video_url = entry.get('webpage_url') or entry.get('url')
            if video_url:
                urls.append(video_url)
    return urls


def _expand_playlist(url: str, quiet: bool = True) -> Tuple[List[str], bool]:
    ydl_opts: Dict[str, Any] = {
        'extract_flat': True,
        'quiet': quiet,
        'no_warnings': quiet,
        'noprogress': quiet
    }
    if quiet:
        ydl_opts['logger'] = _SilentLogger()
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:  # type: ignore
        try:
            info = ydl.extract_info(url, download=False)
            if info and info.get('_type') == 'playlist':
                urls = _extract_playlist_entries(info.get('entries', []), quiet=quiet)
                return urls, True
        except Exception:
            pass
    return [url], False


async def _run_bulk_gen(
    func,
    urls: List[str],
    quiet: bool = True,
    already_expanded: bool = False,
    on_total: Optional[Callable[[int], None]] = None,
    **kwargs
):
    if already_expanded:
        expanded_urls = list(urls)
    else:
        expanded_urls = []

        async def _expand_task(url: str):
            res_urls, _ = await asyncio.to_thread(_expand_playlist, url, quiet)
            return res_urls

        expansion_tasks = [_expand_task(url) for url in urls]
        for res_urls in await asyncio.gather(*expansion_tasks):
            expanded_urls.extend(res_urls)

    if on_total is not None:
        on_total(len(expanded_urls))

    async def _wrapped_download(url: str):
        try:
            res = await asyncio.to_thread(func, url, quiet=quiet, **kwargs)
            return {"status": "success", "data": res}
        except Exception as e:
            return {"status": "error", "url": url, "error": str(e)}

    tasks = [_wrapped_download(url) for url in expanded_urls]
    for future in asyncio.as_completed(tasks):
        result = await future
        if result["status"] == "success":
            yield result["data"]
        else:
            yield {
                "url": result["url"],
                "error": result["error"],
                "status": "error"
            }


def _extract_path(info_dict: Dict[str, Any]) -> Optional[str]:
    # 1. Try requested_downloads first as it contains the final post-processed file path(s)
    req_dl = info_dict.get('requested_downloads', [])
    if req_dl and isinstance(req_dl, list):
        for dl in req_dl:
            if dl:
                path = dl.get('filepath') or dl.get('_filename')
                if path:
                    return path

    # 2. Try direct keys
    path = info_dict.get('_filename') or info_dict.get(
        'filepath') or info_dict.get('filename')
    if path:
        return path

    return None


def _simplify_info(info_dict: Dict[str, Any], original_url: str, default_quality: Any) -> Dict[str, Any]:
    if info_dict.get('_type') == 'playlist':
        entries = info_dict.get('entries', []) or []
        paths = []
        for entry in entries:
            if entry:
                path = _extract_path(entry)
                if path:
                    paths.append(path)

        res = None
        for entry in entries:
            if entry and (entry.get('height') or entry.get('resolution')):
                res = f"{entry.get('height')}p" if entry.get(
                    'height') else entry.get('resolution')
                break
        if not res:
            res = info_dict.get('resolution')
        if not res:
            res = default_quality.value if hasattr(
                default_quality, 'value') else str(default_quality)

        return {
            "quality": res,
            "path": paths,
            "url": original_url
        }
    else:
        res = None
        if info_dict.get('height'):
            res = f"{info_dict.get('height')}p"
        elif info_dict.get('resolution') and info_dict.get('resolution') != 'audio only':
            res = info_dict.get('resolution')
        elif info_dict.get('abr'):
            res = f"{int(info_dict.get('abr', 0))}kbps"
        elif info_dict.get('resolution'):
            res = info_dict.get('resolution')
        elif info_dict.get('format_note'):
            res = info_dict.get('format_note')

        if not res:
            res = default_quality.value if hasattr(
                default_quality, 'value') else str(default_quality)

        path = _extract_path(info_dict)
        return {
            "quality": res,
            "path": path,
            "url": original_url
        }


def _run_ydl(ydl_opts: Dict[str, Any], url: str) -> Dict[str, Any]:
    ydl_opts["noplaylist"] = True
    if ydl_opts.get("quiet"):
        ydl_opts.setdefault("logger", _SilentLogger())
    retries = ydl_opts.get("retries")
    if retries is None:
        retries = 3
    last_exception = None

    for attempt in range(retries + 1):
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:  # type: ignore
                try:
                    info_dict = ydl.extract_info(url, download=True)
                    if not info_dict:
                        raise YetundeError(
                            message=f"Could not extract info for URL: {url}",
                            url=url,
                            error_type="extraction"
                        )
                    return dict(info_dict)
                except DownloadError as e:
                    raise YetundeError(
                        message=f"Failed to download {url}: {str(e)}",
                        url=url,
                        error_type="download",
                        original_error=e
                    ) from e
                except Exception as e:
                    raise YetundeError(
                        message=f"Extraction failed for {url}: {str(e)}",
                        url=url,
                        error_type="extraction",
                        original_error=e
                    ) from e
        except YetundeError as e:
            last_exception = e
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            raise
        except Exception as e:
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            raise YetundeError(
                message=f"An unexpected error occurred: {str(e)}",
                url=url,
                error_type="unknown",
                original_error=e
            ) from e

    if last_exception:
        raise last_exception
    raise YetundeError(
        message=f"Failed to download {url} after {retries} retries",
        url=url,
        error_type="unknown"
    )


def _attach_hooks(
    ydl_opts: Dict[str, Any],
    url: str,
    progress_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    postprocessor_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> None:
    if progress_hook is not None:
        ydl_opts['progress_hooks'] = [lambda d: progress_hook(url, d)]
    if postprocessor_hook is not None:
        ydl_opts['postprocessor_hooks'] = [lambda d: postprocessor_hook(url, d)]


def _audio_download_single(
    url: str,
    format: AudioFormat = AudioFormat.MP3,
    quality: AudioQuality = AudioQuality.HIGH,
    *,
    filename: Optional[str] = None,
    retries: int = 3,
    quiet: bool = True,
    progress_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    postprocessor_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    audio_format_str = get_audio_quality_format(quality)

    ydl_opts: Dict[str, Any] = {
        'format': audio_format_str,
        'retries': retries,
        'quiet': quiet,
        'no_warnings': quiet,
        'noprogress': quiet,
        'postprocessors': [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': format.value,
        }],
    }

    if filename:
        ydl_opts['outtmpl'] = filename

    _attach_hooks(ydl_opts, url, progress_hook, postprocessor_hook)
    info_dict = _run_ydl(ydl_opts, url)
    return _simplify_info(info_dict, url, quality)


def _video_download_single(
    url: str,
    format: VideoFormat = VideoFormat.MP4,
    quality: VideoQuality = VideoQuality.RES_1080P,
    *,
    filename: Optional[str] = None,
    retries: int = 3,
    quiet: bool = True,
    progress_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    postprocessor_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    video_format_str = get_video_quality_format(quality)

    ydl_opts: Dict[str, Any] = {
        'format': video_format_str,
        'retries': retries,
        'quiet': quiet,
        'no_warnings': quiet,
        'noprogress': quiet,
        'merge_output_format': format.value,
        'postprocessors': [{
            'key': 'FFmpegVideoConvertor',
            'preferedformat': format.value,
        }]
    }

    if filename:
        ydl_opts['outtmpl'] = filename

    _attach_hooks(ydl_opts, url, progress_hook, postprocessor_hook)
    info_dict = _run_ydl(ydl_opts, url)
    return _simplify_info(info_dict, url, quality)


def _download_single(
    url: str,
    format: VideoFormat = VideoFormat.MP4,
    quality: VideoQuality = VideoQuality.RES_1080P,
    *,
    filename: Optional[str] = None,
    retries: int = 3,
    quiet: bool = True,
    progress_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    postprocessor_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    # Download merged video + audio
    video_format_str = get_video_quality_format(quality)
    combined_format = f"{video_format_str}+bestaudio/best"

    ydl_opts: Dict[str, Any] = {
        'format': combined_format,
        'retries': retries,
        'quiet': quiet,
        'no_warnings': quiet,
        'noprogress': quiet,
        'merge_output_format': format.value,
        'postprocessors': [{
            'key': 'FFmpegVideoConvertor',
            'preferedformat': format.value,
        }]
    }

    if filename:
        ydl_opts['outtmpl'] = filename

    _attach_hooks(ydl_opts, url, progress_hook, postprocessor_hook)
    info_dict = _run_ydl(ydl_opts, url)
    return _simplify_info(info_dict, url, quality)
