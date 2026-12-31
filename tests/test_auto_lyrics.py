from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ktv_lab import library_portability
from ktv_lab.catalog import LibraryStore
from ktv_lab.lyrics import LyricCandidate, LyricSearchResult, automatic_match

LINE = "[00:01.00]第一句\n[00:05.00]第二句"
WORD = "[00:01.00]<00:01.00>第<00:01.50>一<00:02.00>"


def candidate(name: str, *, score: float = 0.95, duration: float = 240, lyric: str = LINE):
    return LyricCandidate(
        id=name, provider="LRCLIB", title="歌", artist="人", album="",
        duration=duration, lyric=lyric, translated_lyric="", match_score=score,
    )


def result(*items: LyricCandidate) -> LyricSearchResult:
    return LyricSearchResult("歌 人", tuple(items), ("LRCLIB",), {})


class AutomaticLyricsTests(unittest.TestCase):
    def test_rejects_weak_or_different_recordings(self) -> None:
        self.assertIsNone(automatic_match(result(candidate("weak", score=0.8)), duration=240))
        self.assertIsNone(automatic_match(result(candidate("live", duration=300)), duration=240))
        self.assertIsNone(automatic_match(result(), duration=240))

    def test_prefers_word_timing_among_confident_matches(self) -> None:
        picked = automatic_match(
            result(candidate("line", score=0.99), candidate("word", score=0.9, lyric=WORD)),
            duration=240,
        )
        self.assertEqual(picked.id, "word")

    def test_attach_saves_once_and_never_replaces_a_choice(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "s1").mkdir()
            (root / "s1" / "manifest.json").write_text(json.dumps({}), encoding="utf-8")
            store = LibraryStore(root / "ktv.sqlite3")
            store.upsert_song({
                "id": "s1", "bvid": "LOCAL1", "title": "歌", "artist": "人",
                "durationSeconds": 240, "status": "ready", "media": {}, "metadata": {},
            })
            with mock.patch.object(
                library_portability, "search_lyrics", return_value=result(candidate("a")),
            ) as search:
                saved = library_portability.attach_automatic_lyrics(store, root, "s1")
                again = library_portability.attach_automatic_lyrics(store, root, "s1")
            self.assertEqual(len(saved["lines"]), 2)
            self.assertEqual(again["lyric"], saved["lyric"])
            search.assert_called_once()
            self.assertTrue((root / "s1" / "lyrics.json").is_file())


if __name__ == "__main__":
    unittest.main()
