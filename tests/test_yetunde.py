import unittest
from unittest.mock import patch, MagicMock

from yetunde import (
    AudioQuality,
    VideoQuality,
    AudioFormat,
    VideoFormat,
    audio_download,
    video_download,
    download
)

class TestYetunde(unittest.IsolatedAsyncioTestCase):

    @patch('time.sleep')
    @patch('yt_dlp.YoutubeDL')
    async def test_audio_download(self, mock_ydl, mock_sleep):
        mock_instance = MagicMock()
        mock_instance.extract_info.return_value = {
            "title": "Test Audio",
            "_filename": "test.mp3",
            "abr": 128
        }
        mock_ydl.return_value.__enter__.return_value = mock_instance

        result = audio_download("http://example.com/audio", format=AudioFormat.MP3, quality=AudioQuality.MEDIUM, filename="test.mp3", retries=5)

        self.assertEqual(result, {
            "quality": "128kbps",
            "path": "test.mp3",
            "url": "http://example.com/audio"
        })
        self.assertEqual(mock_ydl.call_count, 2)
        
        # Check first call (flat extraction to check for playlist)
        first_call_args = mock_ydl.call_args_list[0][0][0]
        self.assertTrue(first_call_args['extract_flat'])
        self.assertTrue(first_call_args['quiet'])

        # Check second call (actual download)
        second_call_args = mock_ydl.call_args_list[1][0][0]
        self.assertEqual(second_call_args['format'], 'bestaudio[abr<=128]')
        self.assertEqual(second_call_args['retries'], 5)
        self.assertEqual(second_call_args['outtmpl'], 'test.mp3')
        self.assertEqual(second_call_args['postprocessors'][0]['key'], 'FFmpegExtractAudio')
        self.assertEqual(second_call_args['postprocessors'][0]['preferredcodec'], 'mp3')

    @patch('time.sleep')
    @patch('yt_dlp.YoutubeDL')
    async def test_video_download(self, mock_ydl, mock_sleep):
        mock_instance = MagicMock()
        mock_instance.extract_info.return_value = {
            "title": "Test Video",
            "_filename": "test.mp4",
            "height": 720
        }
        mock_ydl.return_value.__enter__.return_value = mock_instance

        result = video_download("http://example.com/video", format=VideoFormat.MKV, quality=VideoQuality.RES_720P)

        self.assertEqual(result, {
            "quality": "720p",
            "path": "test.mp4",
            "url": "http://example.com/video"
        })
        self.assertEqual(mock_ydl.call_count, 2)
        
        # Check first call
        first_call_args = mock_ydl.call_args_list[0][0][0]
        self.assertTrue(first_call_args['extract_flat'])

        # Check second call
        second_call_args = mock_ydl.call_args_list[1][0][0]
        self.assertEqual(second_call_args['format'], 'bestvideo[height<=720]')
        self.assertEqual(second_call_args['retries'], 3) # default
        self.assertEqual(second_call_args['merge_output_format'], 'mkv')
        self.assertEqual(second_call_args['postprocessors'][0]['key'], 'FFmpegVideoConvertor')
        self.assertEqual(second_call_args['postprocessors'][0]['preferedformat'], 'mkv')

    @patch('time.sleep')
    @patch('yt_dlp.YoutubeDL')
    async def test_download(self, mock_ydl, mock_sleep):
        mock_instance = MagicMock()
        mock_instance.extract_info.return_value = {
            "title": "Test Combined",
            "_filename": "test_combined.mp4",
            "height": 1080
        }
        mock_ydl.return_value.__enter__.return_value = mock_instance

        result = download("http://example.com/combined", format=VideoFormat.MP4, quality=VideoQuality.RES_1080P)

        self.assertEqual(result, {
            "quality": "1080p",
            "path": "test_combined.mp4",
            "url": "http://example.com/combined"
        })
        self.assertEqual(mock_ydl.call_count, 2)
        
        # Check first call
        first_call_args = mock_ydl.call_args_list[0][0][0]
        self.assertTrue(first_call_args['extract_flat'])

        # Check second call
        second_call_args = mock_ydl.call_args_list[1][0][0]
        self.assertEqual(second_call_args['format'], 'bestvideo[height<=1080]+bestaudio/best')
        self.assertEqual(second_call_args['retries'], 3)
        self.assertEqual(second_call_args['merge_output_format'], 'mp4')
        self.assertEqual(second_call_args['postprocessors'][0]['key'], 'FFmpegVideoConvertor')
        self.assertEqual(second_call_args['postprocessors'][0]['preferedformat'], 'mp4')

    @patch('time.sleep')
    @patch('yt_dlp.YoutubeDL')
    async def test_audio_download_bulk(self, mock_ydl, mock_sleep):
        mock_instance = MagicMock()
        def side_effect(url, download=True):
            if "fail" in url:
                raise ValueError("Simulated failure")
            return {
                "title": f"Test {url}",
                "_filename": f"test_{url.split('/')[-1]}.mp3",
                "abr": 128
            }
        mock_instance.extract_info.side_effect = side_effect
        mock_ydl.return_value.__enter__.return_value = mock_instance

        urls = ["http://example.com/1", "http://example.com/fail", "http://example.com/2"]
        
        results = []
        async for res in audio_download(urls):
            results.append(res)

        self.assertEqual(len(results), 3)
        
        success1 = next(r for r in results if r.get("url") == "http://example.com/1")
        self.assertEqual(success1, {
            "quality": "128kbps",
            "path": "test_1.mp3",
            "url": "http://example.com/1"
        })
        
        success2 = next(r for r in results if r.get("url") == "http://example.com/2")
        self.assertEqual(success2, {
            "quality": "128kbps",
            "path": "test_2.mp3",
            "url": "http://example.com/2"
        })
        
        fail = next(r for r in results if r.get("url") == "http://example.com/fail")
        self.assertEqual(fail["status"], "error")
        self.assertIn("Simulated failure", fail["error"])

    async def test_invalid_input(self):
        with self.assertRaises(ValueError):
            audio_download(123)
        with self.assertRaises(ValueError):
            audio_download(["url1", 123])

    @patch('yt_dlp.YoutubeDL')
    async def test_playlist_support(self, mock_ydl):
        mock_instance = MagicMock()
        
        def extract_info_side_effect(url, download=True):
            if not download:
                if "playlist" in url:
                    return {
                        "title": "Playlist",
                        "_type": "playlist",
                        "entries": [
                            {"webpage_url": "http://example.com/v1"},
                            {"webpage_url": "http://example.com/v2"}
                        ]
                    }
                else:
                    return {"title": "Video", "_type": "video"}
            else:
                return {
                    "title": f"Video {url}",
                    "_filename": f"{url.split('/')[-1]}.mp4",
                    "height": 1080
                }
                
        mock_instance.extract_info.side_effect = extract_info_side_effect
        mock_ydl.return_value.__enter__.return_value = mock_instance

        # download("playlist_url") automatically detects it's a playlist
        # and returns an async generator
        results = []
        async for res in download("http://example.com/playlist"):
            results.append(res)
            
        self.assertEqual(len(results), 2)
        
        v1 = next(r for r in results if r.get("url") == "http://example.com/v1")
        self.assertEqual(v1, {
            "quality": "1080p",
            "path": "v1.mp4",
            "url": "http://example.com/v1"
        })
        
        v2 = next(r for r in results if r.get("url") == "http://example.com/v2")
        self.assertEqual(v2, {
            "quality": "1080p",
            "path": "v2.mp4",
            "url": "http://example.com/v2"
        })

    async def test_strict_kwargs(self):
        # Passing positional arguments after url should raise TypeError
        with self.assertRaises(TypeError):
            download("http://example.com", VideoFormat.MP4)
            
        with self.assertRaises(TypeError):
            audio_download("http://example.com", AudioFormat.MP3)
            
        with self.assertRaises(TypeError):
            video_download("http://example.com", VideoFormat.MP4)

    @patch('time.sleep')
    @patch('yt_dlp.YoutubeDL')
    async def test_audio_quality_prefers_bitrate_over_audio_only_resolution(self, mock_ydl, mock_sleep):
        mock_instance = MagicMock()
        mock_instance.extract_info.return_value = {
            "title": "Test Audio",
            "_filename": "test.mp3",
            "resolution": "audio only",
            "abr": 128.4
        }
        mock_ydl.return_value.__enter__.return_value = mock_instance

        result = audio_download("http://example.com/audio", format=AudioFormat.MP3, quality=AudioQuality.HIGH)

        self.assertEqual(result["quality"], "128kbps")

    @patch('time.sleep')
    @patch('yt_dlp.YoutubeDL')
    async def test_retries_zero_does_not_retry(self, mock_ydl, mock_sleep):
        from yetunde import YetundeError
        mock_instance = MagicMock()

        def extract_side_effect(url, download=True):
            if not download:
                return {"_type": "video"}
            raise RuntimeError("boom")

        mock_instance.extract_info.side_effect = extract_side_effect
        mock_ydl.return_value.__enter__.return_value = mock_instance

        with self.assertRaises(YetundeError):
            download("http://example.com/fail", retries=0)

        # 1 call for _expand_playlist + 1 call for single download attempt (no retries)
        self.assertEqual(mock_ydl.call_count, 2)
        mock_sleep.assert_not_called()

    @patch('yt_dlp.YoutubeDL')
    async def test_nested_channel_playlist_expansion(self, mock_ydl):
        mock_instance = MagicMock()
        flat_extract_calls = []

        def extract_info_side_effect(url, download=True):
            if not download:
                flat_extract_calls.append(url)
                if url == "http://example.com/@channel":
                    return {
                        "_type": "playlist",
                        "entries": [
                            {"_type": "playlist", "webpage_url": "http://example.com/@channel/videos"},
                            {"_type": "playlist", "webpage_url": "http://example.com/@channel/shorts"},
                        ]
                    }
                if url == "http://example.com/@channel/videos":
                    return {
                        "_type": "playlist",
                        "entries": [{"webpage_url": "http://example.com/v1"}]
                    }
                if url == "http://example.com/@channel/shorts":
                    return {
                        "_type": "playlist",
                        "entries": [{"webpage_url": "http://example.com/s1"}]
                    }
                return {"_type": "video"}
            return {
                "_filename": f"{url.split('/')[-1]}.mp4",
                "height": 720
            }

        mock_instance.extract_info.side_effect = extract_info_side_effect
        mock_ydl.return_value.__enter__.return_value = mock_instance

        # Single channel URL should flatten nested tabs and not re-expand individual videos
        results = []
        async for res in download("http://example.com/@channel"):
            results.append(res)

        self.assertEqual({r["url"] for r in results}, {"http://example.com/v1", "http://example.com/s1"})
        self.assertEqual(flat_extract_calls, [
            "http://example.com/@channel",
            "http://example.com/@channel/videos",
            "http://example.com/@channel/shorts",
        ])

        # Passing the channel inside a list should also flatten nested tabs
        flat_extract_calls.clear()
        list_results = []
        async for res in download(["http://example.com/@channel"]):
            list_results.append(res)
        self.assertEqual({r["url"] for r in list_results}, {"http://example.com/v1", "http://example.com/s1"})

    @patch('yt_dlp.YoutubeDL')
    async def test_quiet_sets_silent_logger(self, mock_ydl):
        mock_instance = MagicMock()
        mock_instance.extract_info.return_value = {
            "_filename": "test.mp4",
            "height": 720
        }
        mock_ydl.return_value.__enter__.return_value = mock_instance

        download("http://example.com/video", quiet=True)
        for call in mock_ydl.call_args_list:
            opts = call[0][0]
            self.assertIn("logger", opts)
            self.assertTrue(hasattr(opts["logger"], "error"))

    @patch('yt_dlp.YoutubeDL')
    async def test_progress_and_postprocessor_hooks_forwarded(self, mock_ydl):
        mock_instance = MagicMock()
        mock_instance.extract_info.return_value = {
            "_filename": "test.mp3",
            "abr": 128,
        }
        mock_ydl.return_value.__enter__.return_value = mock_instance

        progress_events = []
        pp_events = []

        audio_download(
            "http://example.com/song",
            progress_hook=lambda url, d: progress_events.append((url, d)),
            postprocessor_hook=lambda url, d: pp_events.append((url, d)),
        )

        dl_opts = mock_ydl.call_args_list[1][0][0]
        self.assertIn("progress_hooks", dl_opts)
        self.assertIn("postprocessor_hooks", dl_opts)

        dl_opts["progress_hooks"][0]({"status": "downloading"})
        dl_opts["postprocessor_hooks"][0]({"status": "started"})
        self.assertEqual(progress_events, [("http://example.com/song", {"status": "downloading"})])
        self.assertEqual(pp_events, [("http://example.com/song", {"status": "started"})])

    @patch('yt_dlp.YoutubeDL')
    async def test_on_total_called_for_bulk_downloads(self, mock_ydl):
        mock_instance = MagicMock()
        mock_instance.extract_info.return_value = {
            "_filename": "v.mp4",
            "height": 720,
        }
        mock_ydl.return_value.__enter__.return_value = mock_instance

        totals = []
        async for _ in download(
            ["http://example.com/1", "http://example.com/2"],
            on_total=totals.append,
        ):
            pass

        self.assertEqual(totals, [2])

if __name__ == '__main__':
    unittest.main()
