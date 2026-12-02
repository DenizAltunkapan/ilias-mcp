from __future__ import annotations

import json
import mimetypes
import os
import re
import tempfile
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from core.config import Settings
from domain.models import DownloadedVideo, LectureVideo, VideoSeries
from services.auth_service import AuthService
from services.repository_service import RepositoryService

OPENCAST = "opencast"
MEDIACAST = "mediacast"
VIDEO_SOURCES = (OPENCAST, MEDIACAST)

_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mär": 3,
    "mrz": 3,
    "mar": 3,
    "apr": 4,
    "mai": 5,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "okt": 10,
    "oct": 10,
    "nov": 11,
    "dez": 12,
    "dec": 12,
}
_ABSOLUTE_DATE = re.compile(
    r"(\d{1,2})\.?\s*([A-Za-zÄäÖöÜü]{3,})\.?\s*(\d{4})(?:,\s*(\d{1,2}):(\d{2}))?"
)
_RELATIVE_DATE = re.compile(
    r"(heute|today|gestern|yesterday|morgen|tomorrow)(?:,\s*(\d{1,2}):(\d{2}))?",
    re.IGNORECASE,
)
_RELATIVE_OFFSETS = {
    "heute": 0,
    "today": 0,
    "gestern": -1,
    "yesterday": -1,
    "morgen": 1,
    "tomorrow": 1,
}
_CHUNK_SIZE = 1024 * 1024
_MEDIA_EXTENSIONS = frozenset(
    {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".mp3", ".m4a", ".ogg"}
)


class IliasVideoError(RuntimeError):
    pass


class VideoService:
    """Find and download lecture recordings (Opencast series and ILIAS MediaCasts)."""

    def __init__(
        self,
        settings: Settings,
        session: requests.Session,
        auth_service: AuthService,
        repository_service: RepositoryService,
    ) -> None:
        self.settings = settings
        self.session = session
        self.auth_service = auth_service
        self.repository_service = repository_service

    def find_series(self, ref_id: str, max_depth: int = 3) -> list[VideoSeries]:
        """Return the video series at ref_id, or all series below a course/folder."""
        self.auth_service.ensure_logged_in()
        resp = self._get(
            self.repository_service._repository_url(ref_id), f"item page {ref_id}"
        )
        title = self._page_title(resp.text)
        source = self.classify_url(resp.url)
        if source:
            return [
                VideoSeries(
                    ref_id=ref_id,
                    title=title,
                    source=source,
                    url=resp.url,
                    path=self._course_path_from_breadcrumbs(resp.text, ref_id),
                )
            ]

        # A folder's walk() paths start below the folder, so prepend the trail
        # from its course; otherwise the same recording lands in a different
        # directory depending on whether it was requested via course or folder.
        ancestors = self._course_path_from_breadcrumbs(resp.text, ref_id)
        series: list[VideoSeries] = []
        # Courses can hold dozens of sessions; recordings live in the course
        # tree, so descending into each session would only cost requests.
        entries = self.repository_service.walk(
            ref_id=ref_id,
            max_depth=max_depth,
            include_unknown_containers=False,
            skip_types=frozenset({"session"}),
        )
        for entry in entries:
            entry_type = str(entry.get("type", ""))
            if entry_type not in VIDEO_SOURCES:
                continue
            parents = [str(part) for part in entry.get("path", [])][:-1]
            series.append(
                VideoSeries(
                    ref_id=str(entry["ref_id"]),
                    title=str(entry["title"]),
                    source=entry_type,
                    url=str(entry["url"]),
                    path=tuple(part for part in [*ancestors, title, *parents] if part),
                )
            )
        return series

    def list_videos(self, series: VideoSeries) -> list[LectureVideo]:
        self.auth_service.ensure_logged_in()
        if series.source == OPENCAST:
            resp = self._get(self._opencast_series_url(series.ref_id), series.title)
            videos = self._parse_opencast_series(resp.text, series)
        elif series.source == MEDIACAST:
            resp = self._get(self._mediacast_url(series.ref_id), series.title)
            videos = self._parse_mediacast(resp.text, series)
        else:
            raise IliasVideoError(f"Unsupported video source: {series.source}")
        return self._disambiguate_filenames(videos)

    def download_videos(
        self,
        ref_id: str,
        video_ids: Iterable[str] = (),
        output_dir: str | None = None,
        overwrite: bool = False,
        max_videos: int = 5,
        max_depth: int = 3,
    ) -> tuple[list[DownloadedVideo], int]:
        """Download recordings below ref_id.

        Returns the per-video results and how many selected videos were left
        out because max_videos was reached; calling again continues with them,
        since already downloaded files are skipped.
        """
        root = Path(output_dir or self.settings.download_dir).expanduser().resolve()
        wanted = {video_id.strip() for video_id in video_ids if video_id.strip()}
        max_videos = max(1, max_videos)

        results: list[DownloadedVideo] = []
        found: set[str] = set()
        downloads = 0
        remaining = 0
        for series in self.find_series(ref_id, max_depth=max_depth):
            target_dir = root.joinpath(
                *(
                    RepositoryService._safe_path_part(part)
                    for part in (*series.path, series.title)
                )
            )
            for video in self.list_videos(series):
                if wanted and video.video_id not in wanted:
                    continue
                found.add(video.video_id)
                target = target_dir / video.filename

                if target.exists() and not overwrite:
                    results.append(
                        self._result(video, target, "skipped", "already downloaded")
                    )
                    continue
                if not video.download_url:
                    results.append(
                        self._result(
                            video, target, "unavailable", "no download offered"
                        )
                    )
                    continue
                if downloads >= max_videos:
                    remaining += 1
                    continue

                downloads += 1
                try:
                    self._stream_to_file(video.download_url, target)
                except (requests.RequestException, IliasVideoError, OSError) as exc:
                    results.append(self._result(video, target, "failed", str(exc)))
                    continue
                results.append(self._result(video, target, "downloaded"))

        for missing in sorted(wanted - found):
            results.append(
                DownloadedVideo(
                    video_id=missing,
                    title="",
                    series_title="",
                    local_path="",
                    size_bytes=0,
                    status="not_found",
                    message=f"no video with id {missing} below ref_id={ref_id}",
                )
            )
        return results, remaining

    @staticmethod
    def classify_url(url: str) -> str:
        lower = url.lower()
        if "ilobjopencastgui" in lower or "/go/xmh/" in lower or "target=xmh_" in lower:
            return OPENCAST
        if "ilobjplugindispatchgui" in lower and "forwardcmd=showseries" in lower:
            return OPENCAST
        if (
            "ilobjmediacastgui" in lower
            or "ilmediacasthandlergui" in lower
            or "/go/mcst/" in lower
            or "target=mcst_" in lower
        ):
            return MEDIACAST
        return ""

    def _parse_opencast_series(
        self, html: str, series: VideoSeries
    ) -> list[LectureVideo]:
        soup = BeautifulSoup(html, "html.parser")
        scope = soup.select_one("#il_center_col") or soup
        today = date.today()
        videos: list[LectureVideo] = []
        # The plugin renders a series either as a table (one <tr> per episode)
        # or as a tile view (one .il-card per episode); both carry the same data.
        for row in scope.select("tr, .il-card"):
            episode_links = [
                link
                for link in row.find_all("a", href=True)
                if "cmd=showepisode" in str(link["href"]).lower()
            ]
            if not episode_links:
                continue

            title = next(
                (
                    self._clean(link.get_text(" ", strip=True))
                    for link in episode_links
                    if link.get_text(strip=True)
                ),
                "",
            )
            episode_id = parse_qs(urlparse(str(episode_links[0]["href"])).query).get(
                "id", [""]
            )[0]
            video_id = episode_id.rsplit("/", 1)[-1] or title

            raw_date = ""
            for cell in row.find_all(["td", "dd"]):
                # The title cell can contain date-like words ("Tomorrow's ..."),
                # so skip it and accept only cells that are a date as a whole.
                if any(link in episode_links for link in cell.find_all("a")):
                    continue
                text = self._clean(cell.get_text(" ", strip=True))
                if _ABSOLUTE_DATE.fullmatch(text) or _RELATIVE_DATE.fullmatch(text):
                    raw_date = text
                    break

            download = row.find("a", attrs={"download": True}, href=True)
            if download is None:
                download = row.find(
                    "a",
                    href=re.compile(r"\.(?:mp4|m4v|webm|mov)(?:\?|$)", re.IGNORECASE),
                )
            download_url = (
                urljoin(f"{self.settings.ilias_base_url}/", str(download["href"]))
                if download
                else ""
            )

            iso_date = self.parse_ilias_date(raw_date, today) if raw_date else ""
            extension = self._extension_from_url(download_url) or ".mp4"
            base = f"{iso_date[:10]} - {title}" if iso_date else title
            videos.append(
                LectureVideo(
                    video_id=video_id,
                    title=title,
                    date=iso_date or raw_date,
                    description="",
                    duration_seconds=None,
                    source=OPENCAST,
                    series_ref_id=series.ref_id,
                    series_title=series.title,
                    download_url=download_url,
                    filename=RepositoryService._safe_path_part(f"{base}{extension}"),
                )
            )
        return videos

    def _parse_mediacast(self, html: str, series: VideoSeries) -> list[LectureVideo]:
        items = self._mediacast_items(html)
        videos: list[LectureVideo] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            title = self._clean(str(item.get("title") or ""))
            video_id = str(item.get("id") or title)
            description = self._clean(
                BeautifulSoup(
                    str(item.get("description") or ""), "html.parser"
                ).get_text(" ", strip=True)
            )
            raw_url = str(item.get("download_url") or "")
            download_url = (
                urljoin(f"{self.settings.ilias_base_url}/", raw_url) if raw_url else ""
            )
            try:
                duration = int(item.get("duration") or 0) or None
            except (TypeError, ValueError):
                duration = None

            filename = title or f"video-{video_id}"
            # Titles like "Lecture 1.1" have a dot but no real extension.
            if PurePosixPath(filename).suffix.lower() not in _MEDIA_EXTENSIONS:
                mime = str(item.get("mime") or "")
                filename += mimetypes.guess_extension(mime) or ".mp4"
            videos.append(
                LectureVideo(
                    video_id=video_id,
                    title=title,
                    date="",
                    description=description,
                    duration_seconds=duration,
                    source=MEDIACAST,
                    series_ref_id=series.ref_id,
                    series_title=series.title,
                    download_url=download_url,
                    filename=RepositoryService._safe_path_part(filename),
                )
            )
        return videos

    @staticmethod
    def _mediacast_items(html: str) -> list[object]:
        decoder = json.JSONDecoder()
        anchor = html.find("VideoPlaylist.init(")
        starts = []
        if anchor >= 0:
            starts.append(html.find("[", anchor))
        starts.append(html.find('[{"id"'))
        for start in starts:
            if start < 0:
                continue
            try:
                items, _ = decoder.raw_decode(html[start:])
            except json.JSONDecodeError:
                continue
            if isinstance(items, list):
                return items
        return []

    @staticmethod
    def parse_ilias_date(text: str, today: date | None = None) -> str:
        """Turn ILIAS dates like '8. Jan 2021, 12:48' into '2021-01-08 12:48'."""
        today = today or date.today()
        match = _ABSOLUTE_DATE.search(text)
        if match:
            day, month_name, year, hour, minute = match.groups()
            month = _MONTHS.get(month_name[:3].lower())
            if month is None:
                return ""
            try:
                parsed = date(int(year), month, int(day))
            except ValueError:
                return ""
        else:
            match = _RELATIVE_DATE.search(text)
            if not match:
                return ""
            word, hour, minute = match.groups()
            parsed = today + timedelta(days=_RELATIVE_OFFSETS[word.lower()])
        if hour is not None:
            return f"{parsed.isoformat()} {int(hour):02d}:{minute}"
        return parsed.isoformat()

    @staticmethod
    def _disambiguate_filenames(videos: list[LectureVideo]) -> list[LectureVideo]:
        """Give every recording of a series its own filename, deterministically.

        Unique names are kept and reserved first. Duplicates get the video id
        appended (short form, then the full id, then a counter) until the name
        is free, so no recording can be skipped or overwritten as another one.
        """
        counts: dict[str, int] = {}
        for video in videos:
            key = video.filename.lower()
            counts[key] = counts.get(key, 0) + 1
        used = {name for name, count in counts.items() if count == 1}

        result: list[LectureVideo] = []
        for video in videos:
            if counts[video.filename.lower()] == 1:
                result.append(video)
                continue
            path = PurePosixPath(video.filename)
            token = re.sub(r"[^A-Za-z0-9-]", "", video.video_id) or "video"
            candidates = [token[:8], token]
            candidate = ""
            for tag in candidates:
                candidate = f"{path.stem} [{tag}]{path.suffix}"
                if candidate.lower() not in used:
                    break
            counter = 2
            while candidate.lower() in used:
                candidate = f"{path.stem} [{token}-{counter}]{path.suffix}"
                counter += 1
            used.add(candidate.lower())
            result.append(replace(video, filename=candidate))
        return result

    def _stream_to_file(self, url: str, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        # A unique temp file per transfer, so parallel downloads of the same
        # recording cannot truncate or rename each other's partial data.
        fd, partial_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".part", dir=target.parent
        )
        os.close(fd)
        partial = Path(partial_name)
        try:
            with self.auth_service.get(
                url,
                stream=True,
                allow_redirects=True,
                timeout=(self.settings.timeout_seconds, 300),
            ) as resp:
                content_type = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in content_type:
                    raise IliasVideoError(
                        "server returned an HTML page instead of the video"
                    )
                expected = int(resp.headers.get("Content-Length") or 0)
                written = 0
                with partial.open("wb") as handle:
                    for chunk in resp.iter_content(chunk_size=_CHUNK_SIZE):
                        handle.write(chunk)
                        written += len(chunk)
            if expected and written != expected:
                raise IliasVideoError(
                    f"incomplete download: got {written} of {expected} bytes"
                )
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)

    @staticmethod
    def _result(
        video: LectureVideo, target: Path, status: str, message: str = ""
    ) -> DownloadedVideo:
        return DownloadedVideo(
            video_id=video.video_id,
            title=video.title,
            series_title=video.series_title,
            local_path=str(target),
            size_bytes=target.stat().st_size if target.exists() else 0,
            status=status,
            message=message,
        )

    def _get(self, url: str, label: str) -> requests.Response:
        try:
            return self.auth_service.get(url)
        except requests.RequestException as exc:
            raise IliasVideoError(f"Failed to fetch {label}: {exc}") from exc

    def _opencast_series_url(self, ref_id: str) -> str:
        return (
            f"{self.settings.ilias_base_url}/ilias.php?baseClass=ilObjPluginDispatchGUI"
            f"&cmd=forward&ref_id={ref_id}&forwardCmd=showSeries"
        )

    def _mediacast_url(self, ref_id: str) -> str:
        return f"{self.settings.ilias_base_url}/goto.php?target=mcst_{ref_id}"

    @classmethod
    def _course_path_from_breadcrumbs(cls, html: str, ref_id: str) -> tuple[str, ...]:
        """Titles from the enclosing course down to (excluding) the item itself."""
        soup = BeautifulSoup(html, "html.parser")
        crumbs = soup.select_one(".breadcrumb, .il-breadcrumbs")
        if crumbs is None:
            return ()
        entries = [
            (cls._clean(link.get_text(" ", strip=True)), str(link.get("href", "")))
            for link in crumbs.find_all("a", href=True)
        ]

        def is_current(href: str) -> bool:
            return RepositoryService._extract_ref_id(href) == ref_id or bool(
                cls.classify_url(href)
            )

        def is_course(href: str) -> bool:
            lower = href.lower()
            return (
                "/go/crs/" in lower
                or "target=crs_" in lower
                or "ilobjcoursegui" in lower
            )

        current = next((i for i, (_, h) in enumerate(entries) if is_current(h)), None)
        course = next((i for i, (_, h) in enumerate(entries) if is_course(h)), None)
        if current is None or course is None:
            return ()
        # ILIAS may render the trail root-first or current-item-first.
        if course < current:
            chain = entries[course:current]
        else:
            chain = list(reversed(entries[current + 1 : course + 1]))
        return tuple(title for title, _ in chain if title)

    @classmethod
    def _page_title(cls, html: str) -> str:
        soup = BeautifulSoup(html, "html.parser")
        node = soup.select_one("h1") or soup.select_one("title")
        return cls._clean(node.get_text(" ", strip=True)) if node else ""

    @staticmethod
    def _extension_from_url(url: str) -> str:
        if not url:
            return ""
        suffix = PurePosixPath(urlparse(url).path).suffix.lower()
        return suffix if re.fullmatch(r"\.[a-z0-9]{2,5}", suffix) else ""

    @staticmethod
    def _clean(text: str) -> str:
        return " ".join(text.split())
