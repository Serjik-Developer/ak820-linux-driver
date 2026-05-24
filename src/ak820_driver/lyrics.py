from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from difflib import SequenceMatcher

from .audio import _demote_if_sudo, _user_env


class LyricsError(RuntimeError):
    pass


@dataclass(frozen=True)
class TrackInfo:
    title: str
    artist: str
    album: str
    duration: int
    position: float
    playing: bool

    @property
    def signature(self) -> tuple[str, str, str, int]:
        return (self.title, self.artist, self.album, self.duration)


@dataclass(frozen=True)
class LyricLine:
    time: float
    text: str


USER_AGENT = "ak820-linux-driver/0.1 (https://github.com/local/ak820-linux-driver)"


def _run_playerctl(args: list[str]) -> str:
    player = _spotify_player() or "spotify"
    command = ["playerctl", "-p", player, *args]
    try:
        completed = subprocess.run(
            command,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_user_env(),
            preexec_fn=_demote_if_sudo,
            timeout=1.0,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise LyricsError("playerctl не смог получить данные Spotify") from exc
    return completed.stdout.strip()


def _spotify_player() -> str | None:
    try:
        completed = subprocess.run(
            ["playerctl", "-l"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=_user_env(),
            preexec_fn=_demote_if_sudo,
            timeout=1.0,
        )
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    players = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    for player in players:
        if "spotify" in player.lower():
            return player
    return players[0] if players else None


def spotify_track() -> TrackInfo:
    payload = _run_playerctl(
        [
            "metadata",
            "--format",
            "{{xesam:title}}\n{{xesam:artist}}\n{{xesam:album}}\n{{mpris:length}}\n{{status}}",
        ]
    ).splitlines()
    if len(payload) < 5:
        raise LyricsError("Spotify не вернул полные metadata")

    title = payload[0].strip()
    artist = payload[1].strip()
    album = payload[2].strip()
    try:
        duration = round(int(payload[3].strip() or "0") / 1_000_000)
    except ValueError:
        duration = 0
    status = payload[4].strip().lower()

    try:
        position = float(_run_playerctl(["position"]))
    except (LyricsError, ValueError):
        position = 0.0

    if not title or not artist:
        raise LyricsError("Spotify не вернул title/artist")
    return TrackInfo(title=title, artist=artist, album=album, duration=duration, position=position, playing=status == "playing")


def fetch_synced_lyrics(track: TrackInfo) -> list[LyricLine]:
    plain_fallbacks: list[tuple[dict[str, object], float]] = []

    for params in _exact_lyric_queries(track):
        try:
            data = _lrclib_json("get", params)
        except LyricsError:
            continue
        if not isinstance(data, dict):
            continue
        lines = _synced_lines_from_payload(data)
        if lines:
            return lines
        score = _payload_score(track, data)
        if data.get("plainLyrics") and score >= 0.55:
            plain_fallbacks.append((data, score))

    search_results: list[dict[str, object]] = []
    for params in _search_lyric_queries(track):
        try:
            data = _lrclib_json("search", params)
        except LyricsError:
            continue
        if isinstance(data, list):
            search_results.extend(item for item in data if isinstance(item, dict))

    best_synced = _best_payload(track, search_results, require_synced=True)
    if best_synced is not None:
        lines = _synced_lines_from_payload(best_synced)
        if lines:
            return lines

    for item in search_results:
        score = _payload_score(track, item)
        if item.get("plainLyrics") and score >= 0.55:
            plain_fallbacks.append((item, score))

    if plain_fallbacks:
        payload, _score = max(plain_fallbacks, key=lambda item: item[1])
        lines = _plain_lines_from_payload(payload, track.duration)
        if lines:
            return lines

    raise LyricsError("LRCLIB не нашел synced/plain lyrics для трека")


def _lrclib_json(endpoint: str, params: dict[str, str]) -> object:
    url = "https://lrclib.net/api/" + endpoint + "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=4.0) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        raise LyricsError("не удалось получить lyrics из LRCLIB") from exc


def _exact_lyric_queries(track: TrackInfo) -> list[dict[str, str]]:
    queries: list[dict[str, str]] = []
    for title in _query_variants(track.title):
        for artist in _query_variants(_primary_artist(track.artist)):
            params = {"track_name": title, "artist_name": artist}
            if track.album:
                params_with_album = dict(params)
                params_with_album["album_name"] = track.album
                if track.duration:
                    params_with_album["duration"] = str(track.duration)
                queries.append(params_with_album)
            if track.duration:
                params_with_duration = dict(params)
                params_with_duration["duration"] = str(track.duration)
                queries.append(params_with_duration)
            queries.append(params)
    return _dedupe_queries(queries)[:6]


def _search_lyric_queries(track: TrackInfo) -> list[dict[str, str]]:
    title_variants = _query_variants(track.title)
    artist_variants = _query_variants(_primary_artist(track.artist))
    queries = [{"track_name": title, "artist_name": artist} for title in title_variants for artist in artist_variants]
    queries.append({"q": f"{_strip_version(track.title)} {_primary_artist(track.artist)}"})
    return _dedupe_queries(queries)[:6]


def _dedupe_queries(queries: list[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[tuple[str, str], ...]] = set()
    unique: list[dict[str, str]] = []
    for query in queries:
        key = tuple(sorted((name, value) for name, value in query.items() if value))
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append({name: value for name, value in query.items() if value})
    return unique


def _query_variants(value: str) -> list[str]:
    variants = [value.strip(), _strip_version(value), _normalize_query(value)]
    return [variant for index, variant in enumerate(variants) if variant and variant not in variants[:index]]


def _primary_artist(artist: str) -> str:
    return re.split(r"\s+(?:feat\.?|ft\.?|with)\s+|\s+&\s+|[,;]", artist, maxsplit=1, flags=re.IGNORECASE)[0].strip() or artist


def _strip_version(value: str) -> str:
    text = re.sub(r"\s*[\[(].*?(?:remaster(?:ed)?|bonus|deluxe|explicit|clean|radio|edit|live|mono|stereo|version).*?[\])]", " ", value, flags=re.IGNORECASE)
    text = re.sub(r"\s+-\s+(?:\d{4}\s+)?(?:remaster(?:ed)?|radio edit|live|mono|stereo|explicit|clean).*$", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def _normalize_query(value: str) -> str:
    text = _strip_version(value).replace("’", "'").replace("`", "'")
    text = re.sub(r"['\u2018\u2019]", "", text)
    text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def _compare_text(value: str) -> str:
    return _normalize_query(value).casefold()


def _payload_score(track: TrackInfo, payload: dict[str, object]) -> float:
    title_score = _similarity(_compare_text(track.title), _compare_text(str(payload.get("trackName") or "")))
    artist_score = _similarity(_compare_text(_primary_artist(track.artist)), _compare_text(str(payload.get("artistName") or "")))
    duration_score = _duration_score(track.duration, payload.get("duration"))
    return title_score * 0.58 + artist_score * 0.30 + duration_score * 0.12


def _similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    if left in right or right in left:
        return 0.88
    return SequenceMatcher(a=left, b=right).ratio()


def _duration_score(expected: int, actual: object) -> float:
    if not expected or actual in (None, ""):
        return 0.5
    try:
        delta = abs(float(actual) - expected)
    except (TypeError, ValueError):
        return 0.5
    if delta <= 2.5:
        return 1.0
    if delta <= 8.0:
        return 0.82
    return max(0.0, 1.0 - delta / 40.0)


def _best_payload(track: TrackInfo, payloads: list[dict[str, object]], require_synced: bool) -> dict[str, object] | None:
    best: tuple[float, dict[str, object]] | None = None
    for payload in payloads:
        if require_synced and not payload.get("syncedLyrics"):
            continue
        score = _payload_score(track, payload)
        if score < 0.58:
            continue
        if best is None or score > best[0]:
            best = (score, payload)
    return best[1] if best else None


def _synced_lines_from_payload(payload: dict[str, object]) -> list[LyricLine]:
    synced = payload.get("syncedLyrics")
    if not isinstance(synced, str) or not synced.strip():
        return []
    return parse_lrc(synced)


def _plain_lines_from_payload(payload: dict[str, object], fallback_duration: int) -> list[LyricLine]:
    plain = payload.get("plainLyrics")
    if not isinstance(plain, str) or not plain.strip():
        return []
    raw_lines = [line.strip() for line in plain.splitlines() if line.strip()]
    if not raw_lines:
        return []
    duration = fallback_duration
    try:
        duration = round(float(payload.get("duration") or duration))
    except (TypeError, ValueError):
        pass
    if duration <= 0:
        duration = max(45, len(raw_lines) * 4)
    step = max(1.2, duration / (len(raw_lines) + 1))
    return [LyricLine((index + 1) * step, text) for index, text in enumerate(raw_lines)]


_LRC_RE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)")


def parse_lrc(text: str) -> list[LyricLine]:
    lines: list[LyricLine] = []
    for raw_line in text.splitlines():
        match = _LRC_RE.match(raw_line.strip())
        if not match:
            continue
        minutes = int(match.group(1))
        seconds = float(match.group(2))
        lyric_text = match.group(3).strip()
        lines.append(LyricLine(minutes * 60 + seconds, lyric_text))
    return sorted(lines, key=lambda line: line.time)


def active_word(lines: list[LyricLine], position: float) -> str | None:
    if not lines:
        return None

    active_index = -1
    for index, line in enumerate(lines):
        if line.time <= position:
            active_index = index
        else:
            break
    if active_index < 0:
        return None

    line = lines[active_index]
    words = re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", line.text.lower())
    if not words:
        return None

    next_time = lines[active_index + 1].time if active_index + 1 < len(lines) else line.time + max(1.0, len(words) * 0.45)
    duration = max(0.35, next_time - line.time)
    progress = max(0.0, min(0.999, (position - line.time) / duration))
    return words[min(len(words) - 1, int(progress * len(words)))]


class SpotifyLyricsTracker:
    def __init__(self, metadata_interval: float = 1.0, position_interval: float = 0.20) -> None:
        self.metadata_interval = metadata_interval
        self.position_interval = position_interval
        self.track: TrackInfo | None = None
        self.lines: list[LyricLine] = []
        self.error: str | None = None
        self._last_metadata_check = 0.0
        self._last_position_check = 0.0
        self._base_position = 0.0
        self._base_monotonic = time.monotonic()

    def update(self) -> tuple[str | None, str | None]:
        now = time.monotonic()
        if self.track is None or now - self._last_metadata_check >= self.metadata_interval:
            self._last_metadata_check = now
            try:
                track = spotify_track()
            except LyricsError as exc:
                self.error = str(exc)
                return None, self.error
            if self.track is None or track.signature != self.track.signature:
                self.track = track
                self._set_position(track.position)
                try:
                    self.lines = fetch_synced_lyrics(track)
                    self.error = None
                except LyricsError as exc:
                    self.lines = []
                    self.error = str(exc)
            elif now - self._last_position_check >= self.position_interval:
                self._last_position_check = now
                self.track = track
                self._set_position(track.position)

        if self.track is None or not self.track.playing:
            return None, self.error
        return active_word(self.lines, self.position()), self.error

    def position(self) -> float:
        return self._base_position + (time.monotonic() - self._base_monotonic)

    def _set_position(self, position: float) -> None:
        self._base_position = position
        self._base_monotonic = time.monotonic()
