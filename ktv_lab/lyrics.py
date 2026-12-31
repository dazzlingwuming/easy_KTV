from __future__ import annotations

import html
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .bilibili import clean_music_title


QQ_SEARCH_API = "https://c.y.qq.com/soso/fcgi-bin/client_search_cp"
QQ_LYRIC_API = "https://i.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg"
NETEASE_SEARCH_API = "https://music.163.com/api/search/get/web"
NETEASE_LYRIC_API = "https://music.163.com/api/song/lyric"
LRCLIB_SEARCH_API = "https://lrclib.net/api/search"
LYRIC_TIMEOUT_SECONDS = 12.0
SEARCH_CACHE_SECONDS = 10 * 60
AUTO_MATCH_THRESHOLD = 0.88
AUTO_MATCH_DURATION_SECONDS = 8.0
VERSION_MARKER = re.compile(
    r"(?:\blive\b|\bdj\b|\bremix\b|\bcover\b|现场|演唱会|翻唱|"
    r"伴奏|纯音乐|加速|慢速|倍速|片段|串烧)",
    re.IGNORECASE,
)
TIME_TAG = re.compile(
    r"\[(?P<minutes>\d{1,3}):(?P<seconds>\d{1,2})"
    r"(?:[.:](?P<fraction>\d{1,3}))?\]"
)
WORD_TIME_TAG = re.compile(
    r"<(?P<minutes>\d{1,3}):(?P<seconds>\d{1,2})"
    r"(?:[.:](?P<fraction>\d{1,3}))?>"
)
MILLISECOND_LINE_TAG = re.compile(
    r"^\[(?P<start>\d{1,9}),(?P<duration>\d{1,9})\]"
    r"(?P<content>.*)$"
)
YRC_WORD_MARKER = re.compile(
    r"\((?P<start>-?\d+),(?P<duration>\d+),(?P<flag>-?\d+)\)"
)
KRC_WORD_MARKER = re.compile(
    r"<(?P<start>-?\d+),(?P<duration>\d+),(?P<flag>-?\d+)>"
)
QRC_WORD_MARKER = re.compile(
    r"(?P<text>[^()\[\]<>]+?)\((?P<start>\d+),(?P<duration>\d+)\)"
)
METADATA_TAG = re.compile(
    r"^\[(?:ar|al|ti|by|re|ve|length|offset):",
    re.IGNORECASE,
)
REQUEST_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
}


class LyricError(RuntimeError):
    """Raised when all lyric providers fail or return invalid data."""


@dataclass(frozen=True)
class LyricLine:
    time: float
    text: str

    def public_dict(self) -> dict[str, Any]:
        return {
            "time": round(self.time, 3),
            "text": self.text,
        }


@dataclass(frozen=True)
class LyricWord:
    time: float
    end: float
    text: str

    def public_dict(self) -> dict[str, Any]:
        return {
            "time": round(self.time, 3),
            "end": round(self.end, 3),
            "text": self.text,
        }


@dataclass(frozen=True)
class LyricWordLine:
    time: float
    text: str
    words: tuple[LyricWord, ...]

    def public_dict(self) -> dict[str, Any]:
        return {
            "time": round(self.time, 3),
            "text": self.text,
            "words": [word.public_dict() for word in self.words],
        }


@dataclass(frozen=True)
class LyricCandidate:
    id: str
    provider: str
    title: str
    artist: str
    album: str
    duration: float
    lyric: str
    translated_lyric: str
    match_score: float

    @property
    def sync_type(self) -> str:
        if parse_word_lrc(self.lyric):
            return "word"
        if TIME_TAG.search(self.lyric):
            return "line"
        return "plain"

    @property
    def lines(self) -> tuple[LyricLine, ...]:
        return parse_lrc(self.lyric)

    @property
    def translated_lines(self) -> tuple[LyricLine, ...]:
        return parse_lrc(self.translated_lyric)

    def public_dict(self, *, include_lyric: bool = True) -> dict[str, Any]:
        source_word_lines = parse_word_lrc(self.lyric)
        payload: dict[str, Any] = {
            "id": self.id,
            "provider": self.provider,
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "duration": round(self.duration, 3),
            "matchScore": round(self.match_score, 4),
            "recommended": self.match_score >= AUTO_MATCH_THRESHOLD,
            "syncType": self.sync_type,
            "wordTiming": (
                "source"
                if source_word_lines
                else "none"
            ),
            "preferredForKaraoke": bool(
                source_word_lines
                and self.match_score >= AUTO_MATCH_THRESHOLD
            ),
            "hasTranslation": bool(self.translated_lines),
        }
        if include_lyric:
            payload.update(
                {
                    "lyric": self.lyric,
                    "translatedLyric": self.translated_lyric,
                    "lines": [line.public_dict() for line in self.lines],
                    "translatedLines": [
                        line.public_dict()
                        for line in self.translated_lines
                    ],
                    "wordLines": [
                        line.public_dict()
                        for line in source_word_lines
                    ],
                }
            )
        return payload


@dataclass(frozen=True)
class LyricSearchResult:
    query: str
    candidates: tuple[LyricCandidate, ...]
    providers: tuple[str, ...]
    provider_errors: dict[str, str]

    def public_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "autoMatchThreshold": AUTO_MATCH_THRESHOLD,
            "providers": list(self.providers),
            "providerErrors": dict(self.provider_errors),
            "candidates": [
                candidate.public_dict()
                for candidate in self.candidates
            ],
        }


_CACHE: dict[tuple[str, str, str, int], tuple[float, LyricSearchResult]] = {}
_CACHE_LOCK = threading.RLock()


def _request_json(
    url: str,
    *,
    referer: str,
    headers: dict[str, str] | None = None,
    timeout: float = LYRIC_TIMEOUT_SECONDS,
) -> Any:
    request = urllib.request.Request(
        url,
        headers={
            **REQUEST_HEADERS,
            "Referer": referer,
            **(headers or {}),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return json.loads(response.read().decode(charset))
    except (
        OSError,
        urllib.error.URLError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ) as exc:
        raise LyricError(str(exc)) from exc


def normalize_match_text(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return re.sub(
        r"[\s·•,，。.!！?？:：;；'\"“”‘’()（）\[\]【】《》"
        r"<>_\-/\\|｜]+",
        "",
        text,
    )


def dice_similarity(left_value: object, right_value: object) -> float:
    left = normalize_match_text(left_value)
    right = normalize_match_text(right_value)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if left in right or right in left:
        shorter = min(len(left), len(right))
        longer = max(len(left), len(right))
        return max(0.9, shorter / longer)
    if len(left) < 2 or len(right) < 2:
        return 0.0
    pairs: dict[str, int] = {}
    for index in range(len(left) - 1):
        pair = left[index:index + 2]
        pairs[pair] = pairs.get(pair, 0) + 1
    overlap = 0
    for index in range(len(right) - 1):
        pair = right[index:index + 2]
        count = pairs.get(pair, 0)
        if count > 0:
            overlap += 1
            pairs[pair] = count - 1
    return (2 * overlap) / (len(left) + len(right) - 2)


def _parse_duration(value: object) -> float:
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    text = str(value or "").strip()
    if not text:
        return 0.0
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return max(0.0, float(text))
    try:
        parts = [float(part) for part in text.split(":")]
    except ValueError:
        return 0.0
    if len(parts) == 2:
        return max(0.0, parts[0] * 60 + parts[1])
    if len(parts) == 3:
        return max(0.0, parts[0] * 3600 + parts[1] * 60 + parts[2])
    return 0.0


def _build_title_variants(values: Iterable[object]) -> tuple[str, ...]:
    variants: list[str] = []

    def add(value: object) -> None:
        cleaned = clean_music_title(value)
        normalized = normalize_match_text(cleaned)
        if (
            cleaned
            and len(normalized) >= 2
            and all(
                normalize_match_text(item) != normalized
                for item in variants
            )
        ):
            variants.append(cleaned)

    for value in values:
        if not value:
            continue
        decoded = html.unescape(str(value))
        add(decoded)
        for match in re.finditer(
            r"[《「『“\"]([^》」』”\"]{1,80})[》」』”\"]",
            decoded,
        ):
            add(match.group(1))
        for part in re.split(r"\s*(?:--+|[-—–|｜])\s*", decoded):
            if 2 <= len(part) <= 80:
                add(part)
    return tuple(variants[:8])


@dataclass(frozen=True)
class _ScoringHints:
    variants: tuple[str, ...]
    artist: str
    duration: float
    raw_title: str


def _build_scoring_hints(
    *,
    query: str,
    title: str,
    artist: str,
    duration: float,
) -> _ScoringHints:
    variants = _build_title_variants((title, query))
    return _ScoringHints(
        variants=variants,
        artist=clean_music_title(artist),
        duration=max(0.0, duration),
        raw_title=f"{title} {query}".strip(),
    )


def _score_candidate(
    *,
    title: str,
    artist: str,
    duration: float,
    hints: _ScoringHints,
    index: int,
) -> float:
    title_score = max(
        (dice_similarity(variant, title) for variant in hints.variants),
        default=0.0,
    )
    artist_score = dice_similarity(hints.artist, artist)
    if not hints.artist:
        artist_score = max(
            (
                dice_similarity(variant, artist)
                for variant in hints.variants
            ),
            default=0.0,
        )
    duration_score = 0.5
    if hints.duration > 0 and duration > 0:
        difference = abs(hints.duration - duration)
        if difference <= 6:
            duration_score = 1.0
        elif difference <= 15:
            duration_score = 0.82
        elif difference <= 35:
            duration_score = 0.5
        elif difference <= 75:
            duration_score = 0.2
        else:
            duration_score = 0.0
    version_penalty = (
        0.2
        if VERSION_MARKER.search(title)
        and not VERSION_MARKER.search(hints.raw_title)
        else 0.0
    )
    rank_bonus = max(0.0, 0.04 - index * 0.003)
    return (
        title_score * 0.7
        + artist_score * 0.18
        + duration_score * 0.08
        + rank_bonus
        - version_penalty
    )


def _normalize_lyric(value: object) -> str:
    return "\n".join(
        line.rstrip()
        for line in str(value or "").replace("\r\n", "\n").split("\n")
    ).strip()


def _lyric_offset_seconds(text: str) -> float:
    offset_match = re.search(r"\[offset:(-?\d+)\]", text, re.IGNORECASE)
    return int(offset_match.group(1)) / 1000.0 if offset_match else 0.0


def parse_lrc(value: object) -> tuple[LyricLine, ...]:
    text = _normalize_lyric(value)
    if not text:
        return ()
    precise_word_lines = parse_word_lrc(text)
    offset_seconds = _lyric_offset_seconds(text)
    found: list[LyricLine] = []
    for raw_line in text.splitlines():
        if METADATA_TAG.match(raw_line):
            continue
        matches = list(TIME_TAG.finditer(raw_line))
        if not matches:
            continue
        lyric_text = TIME_TAG.sub("", raw_line)
        lyric_text = WORD_TIME_TAG.sub("", lyric_text)
        lyric_text = re.sub(r"\s+", " ", lyric_text).strip()
        if not lyric_text:
            continue
        for match in matches:
            fraction = match.group("fraction") or "0"
            fraction_seconds = int(fraction) / (10 ** len(fraction))
            seconds = (
                int(match.group("minutes")) * 60
                + int(match.group("seconds"))
                + fraction_seconds
                + offset_seconds
            )
            found.append(
                LyricLine(
                    time=max(0.0, seconds),
                    text=lyric_text,
                )
            )
    found.extend(
        LyricLine(time=line.time, text=line.text)
        for line in precise_word_lines
    )
    found.sort(key=lambda line: line.time)
    deduped: list[LyricLine] = []
    for line in found:
        if (
            deduped
            and abs(deduped[-1].time - line.time) < 0.001
            and deduped[-1].text == line.text
        ):
            continue
        deduped.append(line)
    return tuple(deduped)


def _time_from_match(match: re.Match[str]) -> float:
    fraction = match.group("fraction") or "0"
    return (
        int(match.group("minutes")) * 60
        + int(match.group("seconds"))
        + int(fraction) / (10 ** len(fraction))
    )


def _finalize_word_lines(
    lines: Iterable[LyricWordLine],
) -> tuple[LyricWordLine, ...]:
    output = sorted(lines, key=lambda line: (line.time, line.text))
    deduped: list[LyricWordLine] = []
    for line in output:
        if (
            deduped
            and abs(deduped[-1].time - line.time) < 0.001
            and deduped[-1].text == line.text
        ):
            continue
        deduped.append(line)
    return tuple(deduped)


def _offset_word_lines(
    lines: tuple[LyricWordLine, ...],
    offset_seconds: float,
) -> tuple[LyricWordLine, ...]:
    if not lines or abs(offset_seconds) < 0.0001:
        return lines
    shifted: list[LyricWordLine] = []
    for line in lines:
        words: list[LyricWord] = []
        for word in line.words:
            start = max(0.0, word.time + offset_seconds)
            words.append(
                LyricWord(
                    time=start,
                    end=max(start, word.end + offset_seconds),
                    text=word.text,
                )
            )
        shifted.append(
            LyricWordLine(
                time=max(0.0, line.time + offset_seconds),
                text=line.text,
                words=tuple(words),
            )
        )
    return tuple(shifted)


def _parse_enhanced_lrc_words(text: str) -> tuple[LyricWordLine, ...]:
    output: list[LyricWordLine] = []
    for raw_line in text.splitlines():
        line_times = list(TIME_TAG.finditer(raw_line))
        markers = list(WORD_TIME_TAG.finditer(raw_line))
        if not line_times or len(markers) < 2:
            continue
        content_start = line_times[-1].end()
        content = raw_line[content_start:]
        markers = list(WORD_TIME_TAG.finditer(content))
        if len(markers) < 2:
            continue
        words: list[LyricWord] = []
        for index, marker in enumerate(markers[:-1]):
            next_marker = markers[index + 1]
            token = content[marker.end():next_marker.start()]
            token = re.sub(r"\s+", " ", token)
            if not token.strip():
                continue
            words.append(
                LyricWord(
                    time=_time_from_match(marker),
                    end=max(
                        _time_from_match(marker),
                        _time_from_match(next_marker),
                    ),
                    text=token,
                )
            )
        if not words:
            continue
        line_text = "".join(word.text for word in words)
        output.append(
            LyricWordLine(
                time=_time_from_match(line_times[0]),
                text=line_text,
                words=tuple(words),
            )
        )
    return _finalize_word_lines(output)


def _parse_marker_prefixed_words(
    text: str,
    marker_pattern: re.Pattern[str],
    *,
    timestamps_are_relative: bool,
) -> tuple[LyricWordLine, ...]:
    """Parse plaintext YRC/KRC-style markers without any decryption step."""
    output: list[LyricWordLine] = []
    for source_line in text.splitlines():
        line_match = MILLISECOND_LINE_TAG.match(source_line.strip())
        if not line_match:
            continue
        line_start = int(line_match.group("start"))
        content = line_match.group("content")
        markers = list(marker_pattern.finditer(content))
        if not markers:
            continue
        words: list[LyricWord] = []
        for index, marker in enumerate(markers):
            token_end = (
                markers[index + 1].start()
                if index + 1 < len(markers)
                else len(content)
            )
            token = content[marker.end():token_end].replace("\r", "")
            if not token.strip():
                continue
            start = int(marker.group("start"))
            duration = max(0, int(marker.group("duration")))
            if timestamps_are_relative:
                start += line_start
            words.append(
                LyricWord(
                    time=max(0, start) / 1000.0,
                    end=max(0, start + duration) / 1000.0,
                    text=token,
                )
            )
        if not words:
            continue
        output.append(
            LyricWordLine(
                time=max(0, line_start) / 1000.0,
                text="".join(word.text for word in words),
                words=tuple(words),
            )
        )
    return _finalize_word_lines(output)


def _parse_qrc_words(text: str) -> tuple[LyricWordLine, ...]:
    """Parse already-decrypted plaintext QRC timing records."""
    output: list[LyricWordLine] = []
    for source_line in text.splitlines():
        line_match = MILLISECOND_LINE_TAG.match(source_line.strip())
        if not line_match:
            continue
        line_start = int(line_match.group("start"))
        content = line_match.group("content")
        words: list[LyricWord] = []
        for marker in QRC_WORD_MARKER.finditer(content):
            token = marker.group("text").replace("\r", "")
            if not token.strip():
                continue
            start = int(marker.group("start"))
            duration = max(0, int(marker.group("duration")))
            words.append(
                LyricWord(
                    time=max(0, start) / 1000.0,
                    end=max(0, start + duration) / 1000.0,
                    text=token,
                )
            )
        if not words:
            continue
        output.append(
            LyricWordLine(
                time=max(0, line_start) / 1000.0,
                text="".join(word.text for word in words),
                words=tuple(words),
            )
        )
    return _finalize_word_lines(output)


def parse_word_lrc(value: object) -> tuple[LyricWordLine, ...]:
    """Return real word timing from enhanced LRC or plaintext YRC/QRC/KRC."""
    text = _normalize_lyric(value)
    if not text:
        return ()
    for parser in (
        _parse_enhanced_lrc_words,
        lambda source: _parse_marker_prefixed_words(
            source,
            YRC_WORD_MARKER,
            timestamps_are_relative=False,
        ),
        lambda source: _parse_marker_prefixed_words(
            source,
            KRC_WORD_MARKER,
            timestamps_are_relative=True,
        ),
        _parse_qrc_words,
    ):
        parsed = parser(text)
        if parsed:
            return _offset_word_lines(parsed, _lyric_offset_seconds(text))
    return ()


def zego_word_payload_to_krc(value: object) -> str:
    """Normalize ZEGO's documented word-lyric response to plaintext KRC.

    The Web SDK returns a ``lyrics`` JSON object whose ``lines`` contain a
    millisecond line start/duration and ``words`` contain relative offsets and
    durations.  Plaintext KRC carries exactly the same timing model, so it is
    a lossless bridge into the application's existing parser and storage
    format.  This function deliberately only transforms a response that the
    caller has already obtained from the provider; it does not perform any
    provider authentication or network request itself.
    """

    payload: object = value
    for _ in range(4):
        if isinstance(payload, str):
            text = payload.strip()
            if not text:
                raise ValueError("word lyric payload is empty")
            # Accept an already-decoded KRC/YRC/enhanced-LRC response too.
            if parse_word_lrc(text):
                return text
            try:
                payload = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError("word lyric payload is not valid JSON") from exc
            continue
        if not isinstance(payload, dict):
            raise ValueError("word lyric payload must be a JSON object")
        if isinstance(payload.get("lines"), list):
            break
        nested = (
            payload.get("lyrics")
            if payload.get("lyrics") is not None
            else payload.get("data")
            if payload.get("data") is not None
            else payload.get("Data")
        )
        if nested is None:
            break
        payload = nested
    if not isinstance(payload, dict) or not isinstance(payload.get("lines"), list):
        raise ValueError("word lyric payload is missing lines")

    def as_milliseconds(raw: object, field: str) -> int:
        try:
            number = float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"word lyric {field} must be a number") from exc
        if number < 0:
            raise ValueError(f"word lyric {field} must not be negative")
        return int(round(number))

    output: list[str] = []
    for raw_line in payload["lines"]:
        if not isinstance(raw_line, dict):
            continue
        start = as_milliseconds(raw_line.get("begin_time"), "line begin_time")
        raw_words = raw_line.get("words")
        if not isinstance(raw_words, list) or not raw_words:
            continue
        words: list[tuple[int, int, str]] = []
        for raw_word in raw_words:
            if not isinstance(raw_word, dict):
                continue
            word = str(raw_word.get("word") or "").replace("\r", "").replace("\n", "")
            if not word:
                continue
            offset = as_milliseconds(raw_word.get("offset"), "word offset")
            duration = as_milliseconds(raw_word.get("duration"), "word duration")
            words.append((offset, duration, word))
        if not words:
            continue
        supplied_duration = raw_line.get("duration")
        duration = (
            as_milliseconds(supplied_duration, "line duration")
            if supplied_duration is not None
            else max(offset + word_duration for offset, word_duration, _ in words)
        )
        duration = max(duration, max(offset + word_duration for offset, word_duration, _ in words))
        markers = "".join(
            f"<{offset},{word_duration},0>{word}"
            for offset, word_duration, word in words
        )
        output.append(f"[{start},{duration}]{markers}")
    lyric = "\n".join(output)
    if not parse_word_lrc(lyric):
        raise ValueError("word lyric payload does not contain usable word timing")
    return lyric


def _prefer_word_timed_lyric(*values: object) -> str:
    """Choose the first provider payload that contains usable word timing."""
    for value in values:
        lyric = _normalize_lyric(value)
        if parse_word_lrc(lyric):
            return lyric
    return ""


def _qq_candidates(
    query: str,
    hints: _ScoringHints,
) -> list[LyricCandidate]:
    search_params = {
        'p': 1,
        'n': 20,
        'format': 'json',
        'w': query,
    }
    search_url = f"{QQ_SEARCH_API}?{urllib.parse.urlencode(search_params)}"
    payload = _request_json(search_url, referer="https://y.qq.com/")
    items = (
        (payload.get("data") or {}).get("song") or {}
    ).get("list") or []
    scored: list[tuple[float, int, dict[str, Any], float]] = []
    for index, item in enumerate(items):
        song_mid = item.get("mid") or item.get("songmid")
        if not song_mid:
            continue
        title = str(item.get("name") or item.get("songname") or "")
        singers = item.get("singer") or []
        artist = "/".join(
            str(singer.get("name") or "")
            for singer in singers
            if singer.get("name")
        )
        duration = _parse_duration(item.get("interval"))
        score = _score_candidate(
            title=title,
            artist=artist,
            duration=duration,
            hints=hints,
            index=index,
        )
        if score >= 0.3:
            scored.append((score, index, item, duration))
    scored.sort(key=lambda entry: entry[0], reverse=True)
    candidates: list[LyricCandidate] = []
    for score, _, item, duration in scored[:4]:
        song_mid = item.get("mid") or item.get("songmid")
        lyric_params = {
            'songmid': song_mid,
            'g_tk': 5381,
            'format': 'json',
            'inCharset': 'utf8',
            'outCharset': 'utf-8',
            'nobase64': 1,
        }
        lyric_url = f"{QQ_LYRIC_API}?{urllib.parse.urlencode(lyric_params)}"
        try:
            lyric_payload = _request_json(
                lyric_url,
                referer="https://y.qq.com/",
            )
        except LyricError:
            continue
        if int(lyric_payload.get("retcode") or 0) != 0:
            continue
        plain_lyric = _normalize_lyric(lyric_payload.get("lyric"))
        lyric = _prefer_word_timed_lyric(
            lyric_payload.get("qrc"),
            lyric_payload.get("wordLyric"),
        ) or plain_lyric
        if not parse_lrc(lyric):
            continue
        singers = item.get("singer") or []
        artist = "/".join(
            str(singer.get("name") or "")
            for singer in singers
            if singer.get("name")
        )
        candidates.append(
            LyricCandidate(
                id=f"qq:{song_mid}",
                provider="QQ音乐",
                title=str(
                    item.get("name") or item.get("songname") or ""
                ),
                artist=artist,
                album=str(
                    (item.get("album") or {}).get("name")
                    if isinstance(item.get("album"), dict)
                    else item.get("albumname") or ""
                ),
                duration=duration,
                lyric=lyric,
                translated_lyric=_normalize_lyric(
                    str(lyric_payload.get("trans") or "").replace("//", "")
                ),
                match_score=score,
            )
        )
    return candidates


def _netease_artist(item: dict[str, Any]) -> str:
    artists = item.get("artists") or item.get("ar") or []
    return "/".join(
        str(artist.get("name") or "")
        for artist in artists
        if artist.get("name")
    )


def _netease_album(item: dict[str, Any]) -> str:
    album = item.get("album") or item.get("al") or {}
    return str(album.get("name") or "") if isinstance(album, dict) else ""


def _netease_candidates(
    query: str,
    hints: _ScoringHints,
) -> list[LyricCandidate]:
    search_params = {
        's': query,
        'type': 1,
        'offset': 0,
        'limit': 20,
    }
    search_url = f"{NETEASE_SEARCH_API}?{urllib.parse.urlencode(search_params)}"
    payload = _request_json(
        search_url,
        referer="https://music.163.com/",
    )
    items = (payload.get("result") or {}).get("songs") or []
    scored: list[tuple[float, dict[str, Any], float]] = []
    for index, item in enumerate(items):
        if not item.get("id"):
            continue
        duration = (
            float(item.get("duration") or item.get("dt") or 0) / 1000.0
        )
        score = _score_candidate(
            title=str(item.get("name") or ""),
            artist=_netease_artist(item),
            duration=duration,
            hints=hints,
            index=index,
        )
        if score >= 0.3:
            scored.append((score, item, duration))
    scored.sort(key=lambda entry: entry[0], reverse=True)
    candidates: list[LyricCandidate] = []
    for score, item, duration in scored[:4]:
        lyric_params = {
            'id': item['id'],
            'lv': -1,
            'kv': -1,
            'tv': -1,
        }
        lyric_url = f"{NETEASE_LYRIC_API}?{urllib.parse.urlencode(lyric_params)}"
        try:
            lyric_payload = _request_json(
                lyric_url,
                referer="https://music.163.com/",
            )
        except LyricError:
            continue
        plain_lyric = _normalize_lyric(
            (lyric_payload.get("lrc") or {}).get("lyric")
        )
        lyric = _prefer_word_timed_lyric(
            (lyric_payload.get("yrc") or {}).get("lyric"),
            lyric_payload.get("yrc"),
        ) or plain_lyric
        if not parse_lrc(lyric):
            continue
        candidates.append(
            LyricCandidate(
                id=f"netease:{item['id']}",
                provider="网易云音乐",
                title=str(item.get("name") or ""),
                artist=_netease_artist(item),
                album=_netease_album(item),
                duration=duration,
                lyric=lyric,
                translated_lyric=_normalize_lyric(
                    (lyric_payload.get("tlyric") or {}).get("lyric")
                ),
                match_score=score,
            )
        )
    return candidates


def _lrclib_candidates(
    query: str,
    hints: _ScoringHints,
) -> list[LyricCandidate]:
    target_url = f"{LRCLIB_SEARCH_API}?{urllib.parse.urlencode({'q': query})}"
    payload = _request_json(
        target_url,
        referer="https://lrclib.net/",
        headers={"Lrclib-Client": "SoundIslandKTV v0.4"},
        timeout=15.0,
    )
    items = payload if isinstance(payload, list) else []
    candidates: list[LyricCandidate] = []
    for index, item in enumerate(items):
        lyric = _normalize_lyric(item.get("syncedLyrics"))
        if item.get("instrumental") or not parse_lrc(lyric):
            continue
        duration = _parse_duration(item.get("duration"))
        score = _score_candidate(
            title=str(item.get("trackName") or ""),
            artist=str(item.get("artistName") or ""),
            duration=duration,
            hints=hints,
            index=index,
        )
        candidates.append(
            LyricCandidate(
                id=f"lrclib:{item.get('id')}",
                provider="LRCLIB",
                title=str(item.get("trackName") or ""),
                artist=str(item.get("artistName") or ""),
                album=str(item.get("albumName") or ""),
                duration=duration,
                lyric=lyric,
                translated_lyric="",
                match_score=score,
            )
        )
    candidates.sort(key=lambda candidate: candidate.match_score, reverse=True)
    return candidates[:8]


def _dedupe_candidates(
    candidates: Iterable[LyricCandidate],
) -> tuple[LyricCandidate, ...]:
    seen: set[tuple[str, str, int, str]] = set()
    output: list[LyricCandidate] = []
    def candidate_sort_key(item: LyricCandidate) -> tuple[bool, float, bool, int, bool]:
        # A high-confidence source-timed candidate is more useful to a KTV
        # player than a marginally better line-only match.  Do not promote a
        # weak match merely because it has word markers.
        source_word_timing = item.sync_type == "word"
        preferred_word_timing = (
            source_word_timing
            and item.match_score >= AUTO_MATCH_THRESHOLD
        )
        return (
            preferred_word_timing,
            item.match_score,
            source_word_timing,
            len(item.lines),
            bool(item.translated_lines),
        )

    for candidate in sorted(candidates, key=candidate_sort_key, reverse=True):
        key = (
            normalize_match_text(candidate.title),
            normalize_match_text(candidate.artist),
            round(candidate.duration),
            candidate.provider,
        )
        if key in seen:
            continue
        seen.add(key)
        output.append(candidate)
    return tuple(output[:12])


def search_lyrics(
    query: str,
    *,
    title: str = "",
    artist: str = "",
    duration: float = 0.0,
) -> LyricSearchResult:
    normalized_query = re.sub(r"\s+", " ", query).strip()
    if not normalized_query:
        normalized_query = re.sub(
            r"\s+",
            " ",
            f"{title} {artist}",
        ).strip()
    if not normalized_query:
        raise ValueError("歌词搜索关键词不能为空")
    if len(normalized_query) > 120:
        raise ValueError("歌词搜索关键词不能超过 120 个字符")
    duration = max(0.0, float(duration or 0.0))
    cache_key = (
        normalize_match_text(normalized_query),
        normalize_match_text(title),
        normalize_match_text(artist),
        round(duration),
    )
    with _CACHE_LOCK:
        cached = _CACHE.get(cache_key)
        if cached and cached[0] > time.time():
            return cached[1]

    hints = _build_scoring_hints(
        query=normalized_query,
        title=title,
        artist=artist,
        duration=duration,
    )
    providers: dict[
        str,
        Callable[[str, _ScoringHints], list[LyricCandidate]],
    ] = {
        "QQ音乐": _qq_candidates,
        "网易云音乐": _netease_candidates,
        "LRCLIB": _lrclib_candidates,
    }
    candidates: list[LyricCandidate] = []
    errors: dict[str, str] = {}
    with ThreadPoolExecutor(
        max_workers=len(providers),
        thread_name_prefix="lyrics",
    ) as executor:
        pending = {
            executor.submit(provider, normalized_query, hints): name
            for name, provider in providers.items()
        }
        for future in as_completed(pending):
            provider_name = pending[future]
            try:
                candidates.extend(future.result())
            except (LyricError, OSError, RuntimeError, ValueError) as exc:
                errors[provider_name] = str(exc)
    result = LyricSearchResult(
        query=normalized_query,
        candidates=_dedupe_candidates(candidates),
        providers=tuple(providers),
        provider_errors=errors,
    )
    with _CACHE_LOCK:
        _CACHE[cache_key] = (
            time.time() + SEARCH_CACHE_SECONDS,
            result,
        )
        while len(_CACHE) > 40:
            _CACHE.pop(next(iter(_CACHE)))
    return result


def automatic_match(
    result: LyricSearchResult,
    *,
    duration: float = 0.0,
) -> LyricCandidate | None:
    """Pick lyrics that are safe to apply without asking.

    A wrong lyric is worse than none, so a candidate must pass the normal match
    threshold and, when both lengths are known, belong to the same recording.
    """
    matches = [
        item
        for item in result.candidates
        if item.match_score >= AUTO_MATCH_THRESHOLD
        and parse_lrc(item.lyric)
        and (
            duration <= 0
            or item.duration <= 0
            or abs(item.duration - duration) <= AUTO_MATCH_DURATION_SECONDS
        )
    ]
    return max(
        matches,
        key=lambda item: (bool(parse_word_lrc(item.lyric)), item.match_score),
        default=None,
    )
