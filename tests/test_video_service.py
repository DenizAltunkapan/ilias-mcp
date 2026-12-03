from datetime import date
from pathlib import Path
from typing import Self

import pytest

from core.config import Settings
from core.dates import parse_ilias_date
from domain.models import LectureVideo, VideoSeries
from services.repository_service import RepositoryService
from services.video_service import MEDIACAST, OPENCAST, IliasVideoError, VideoService

BASE = "https://ilias3.uni-stuttgart.de"
EPISODE = (
    "ilias.php?baseClass=ilobjplugindispatchgui&amp;cmdNode=pe:p7"
    "&amp;cmdClass=ilobjopencastgui&amp;cmd=showEpisode&amp;ref_id=500"
)


def _service(tmp_path: Path | None = None) -> VideoService:
    service = VideoService.__new__(VideoService)
    service.settings = Settings(
        ilias_user="user",
        ilias_pass="pass",
        ilias_base_url=BASE,
        ilias_client_id="Uni_Stuttgart",
        download_dir=str(tmp_path or "/tmp"),
    )
    return service


SERIES = VideoSeries(ref_id="500", title="Lecture Recordings", source=OPENCAST, url="")


def test_parse_opencast_table_view() -> None:
    html = f"""
    <div id="il_center_col"><table><tbody>
      <tr>
        <td><a href="{EPISODE}&amp;id=series-1/event-aaa"><img src="x.jpg"/></a></td>
        <td><a href="{EPISODE}&amp;id=series-1/event-aaa">MC 01: Perfect Secrecy</a></td>
        <td>20. Okt 2022, 15:45</td>
        <td><a href="https://cdn.example/api/event-aaa/m/composite.mp4?token=t" download>Download</a></td>
      </tr>
      <tr>
        <td><a href="{EPISODE}&amp;id=series-1/event-bbb">Sitzung 02</a></td>
        <td>1. Jul 2026, 11:24</td>
      </tr>
    </tbody></table></div>
    """

    videos = _service()._parse_opencast_series(html, SERIES)

    assert [(v.video_id, v.title, v.date) for v in videos] == [
        ("event-aaa", "MC 01: Perfect Secrecy", "2022-10-20 15:45"),
        ("event-bbb", "Sitzung 02", "2026-07-01 11:24"),
    ]
    assert videos[0].download_url.startswith("https://cdn.example/api/event-aaa/")
    assert videos[0].filename == "2022-10-20 - MC 01_ Perfect Secrecy.mp4"
    # Lecturers can switch the download off; the episode is still listed.
    assert videos[1].download_url == ""


def test_parse_opencast_tile_view() -> None:
    html = f"""
    <div id="il_center_col"><div class="row">
      <div class="il-card thumbnail">
        <div class="caption card-title">
          <a href="{EPISODE}&amp;id=series-2/event-ccc">SP-12b-MPC-FHE</a>
        </div>
        <div class="caption"><dl><dt>Datum</dt><dd>17. Jul 2023, 16:00</dd></dl></div>
        <div class="caption">
          <a href="https://cdn.example/api/event-ccc/m/video.mp4?token=t">Download</a>
        </div>
      </div>
    </div></div>
    """

    videos = _service()._parse_opencast_series(html, SERIES)

    assert len(videos) == 1
    assert videos[0].video_id == "event-ccc"
    assert videos[0].date == "2023-07-17 16:00"
    assert videos[0].download_url.endswith("video.mp4?token=t")


def test_parse_mediacast_playlist_json() -> None:
    html = """
    <script>
    try { il.VideoPlaylist.init('mcst_playlist', 'mcst_video', [
      {"id":"42","title":"Analysis_2_Video_01.mp4","mime":"video/mp4",
       "description":"Di., 14.07.2026<br />\\nSatz von Taylor","duration":5310,
       "download_url":"ilias.php?cmd=downloadItem&ref_id=600&item_id=1"},
      {"id":"43","title":"Zusammenfassung","mime":"video/webm","duration":"90",
       "download_url":""}
    ], 'x'); } catch (e) {}
    </script>
    """
    series = VideoSeries(ref_id="600", title="Videos", source=MEDIACAST, url="")

    videos = _service()._parse_mediacast(html, series)

    assert [(v.video_id, v.filename, v.duration_seconds) for v in videos] == [
        ("42", "Analysis_2_Video_01.mp4", 5310),
        ("43", "Zusammenfassung.webm", 90),
    ]
    assert videos[0].description == "Di., 14.07.2026 Satz von Taylor"
    assert videos[0].download_url == (
        f"{BASE}/ilias.php?cmd=downloadItem&ref_id=600&item_id=1"
    )
    assert videos[1].download_url == ""


def test_parse_ilias_date_variants() -> None:
    today = date(2026, 12, 2)
    parse = parse_ilias_date
    assert parse("8. Jan 2021, 12:48", today) == "2021-01-08 12:48"
    assert parse("3. Mär 2024", today) == "2024-03-03"
    assert parse("17. Dec 2023, 9:05", today) == "2023-12-17 09:05"
    assert parse("Heute, 10:00", today) == "2026-12-02 10:00"
    assert parse("Gestern, 08:15", today) == "2026-12-01 08:15"
    assert parse("no date here", today) == ""


def test_classify_url_and_repository_types() -> None:
    opencast = (
        "ilias.php?baseClass=ilObjPluginDispatchGUI&cmd=forward&ref_id=1"
        "&forwardCmd=showSeries"
    )
    mediacast = (
        "ilias.php?baseClass=ilmediacasthandlergui&cmdClass=ilObjMediaCastGUI"
        "&cmd=showContent&ref_id=2"
    )
    assert VideoService.classify_url(opencast) == OPENCAST
    assert VideoService.classify_url(mediacast) == MEDIACAST
    assert VideoService.classify_url(f"{BASE}/go/fold/3") == ""

    # Titles like "Kurs-Aufzeichnungen" must not turn a series into a course.
    guess = RepositoryService._guess_item_type
    assert guess(opencast, "", "Kursaufzeichnungen") == "opencast"
    assert guess(mediacast, "", "Videos Ordner") == "mediacast"
    assert RepositoryService._extract_ref_id(f"{BASE}/goto.php?target=xmh_77") == "77"


def test_course_path_from_reversed_breadcrumbs() -> None:
    html = """
    <ol class="breadcrumb">
      <li><a href="ilias.php?baseClass=ilmediacasthandlergui&cmdClass=ilObjMediaCastGUI&cmd=showContent&ref_id=600">Videos</a></li>
      <li><a href="https://ilias3.uni-stuttgart.de/go/fold/550">Vortragsübungen</a></li>
      <li><a href="https://ilias3.uni-stuttgart.de/go/crs/400">Analysis 2</a></li>
      <li><a href="https://ilias3.uni-stuttgart.de/go/cat/300">Sommer 2026</a></li>
    </ol>
    """

    path = VideoService._course_path_from_breadcrumbs(html, "600")

    assert path == ("Analysis 2", "Vortragsübungen")


def test_duplicate_filenames_get_id_suffix() -> None:
    def video(video_id: str) -> LectureVideo:
        return LectureVideo(
            video_id=video_id,
            title="Zusammenfassung",
            date="",
            description="",
            duration_seconds=None,
            source=MEDIACAST,
            series_ref_id="600",
            series_title="Kapitel 3",
            download_url="u",
            filename="Zusammenfassung.mp4",
        )

    videos = VideoService._disambiguate_filenames([video("111"), video("222")])

    assert [v.filename for v in videos] == [
        "Zusammenfassung [111].mp4",
        "Zusammenfassung [222].mp4",
    ]


def test_download_videos_limits_skips_and_reports(tmp_path, monkeypatch) -> None:
    service = _service(tmp_path)
    series = VideoSeries(
        ref_id="500", title="Recordings", source=OPENCAST, url="", path=("Crypto",)
    )

    def video(video_id: str, url: str = "https://cdn/x.mp4") -> LectureVideo:
        return LectureVideo(
            video_id=video_id,
            title=video_id,
            date="",
            description="",
            duration_seconds=None,
            source=OPENCAST,
            series_ref_id="500",
            series_title="Recordings",
            download_url=url,
            filename=f"{video_id}.mp4",
        )

    videos = [video("a"), video("b"), video("c", url=""), video("d"), video("e")]
    existing = tmp_path / "Crypto" / "Recordings" / "b.mp4"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")

    streamed: list[Path] = []

    def fake_stream(url: str, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"video")
        streamed.append(target)

    monkeypatch.setattr(service, "find_series", lambda ref_id, max_depth: [series])
    monkeypatch.setattr(service, "list_videos", lambda s: videos)
    monkeypatch.setattr(service, "_stream_to_file", fake_stream)

    results, remaining = service.download_videos("400", max_videos=2)

    statuses = {r.video_id: r.status for r in results}
    assert statuses == {
        "a": "downloaded",
        "b": "skipped",
        "c": "unavailable",
        "d": "downloaded",
    }
    assert remaining == 1
    assert [p.name for p in streamed] == ["a.mp4", "d.mp4"]

    results, _ = service.download_videos("400", video_ids=["e", "zzz"])
    assert {r.video_id: r.status for r in results} == {
        "e": "downloaded",
        "zzz": "not_found",
    }


def test_title_with_date_words_does_not_override_date_column() -> None:
    html = f"""
    <div id="il_center_col"><table><tbody>
      <tr>
        <td><a href="{EPISODE}&amp;id=s/event-t">Tomorrow's Challenges, 10:00</a></td>
        <td>3. Mai 2024, 09:45</td>
      </tr>
    </tbody></table></div>
    """

    videos = _service()._parse_opencast_series(html, SERIES)

    assert videos[0].date == "2024-05-03 09:45"
    assert videos[0].filename.startswith("2024-05-03 - Tomorrow")


def test_mediacast_dotted_title_still_gets_extension() -> None:
    html = """<script>il.VideoPlaylist.init('p', 'v', [
      {"id":"1","title":"Lecture 1.1","mime":"video/mp4","download_url":"x"},
      {"id":"2","title":"Intro.MP4","mime":"video/mp4","download_url":"y"}
    ]);</script>"""
    series = VideoSeries(ref_id="600", title="Videos", source=MEDIACAST, url="")

    videos = _service()._parse_mediacast(html, series)

    assert [v.filename for v in videos] == ["Lecture 1.1.mp4", "Intro.MP4"]


def test_disambiguation_never_produces_colliding_names() -> None:
    def video(video_id: str, filename: str) -> LectureVideo:
        return LectureVideo(
            video_id=video_id,
            title=filename,
            date="",
            description="",
            duration_seconds=None,
            source=MEDIACAST,
            series_ref_id="600",
            series_title="S",
            download_url="u",
            filename=filename,
        )

    videos = [
        video("abcdefgh-1", "A.mp4"),
        video("abcdefgh-2", "A.mp4"),
        # An original name that equals a generated one must stay untouched.
        video("zzz", "A [abcdefgh].mp4"),
        video("q1", "B.mp4"),
        video("q1", "B.mp4"),
    ]

    names = [v.filename for v in VideoService._disambiguate_filenames(videos)]

    assert len({name.lower() for name in names}) == len(names)
    assert names[2] == "A [abcdefgh].mp4"
    assert names == [
        "A [abcdefgh-1].mp4",
        "A [abcdefgh-2].mp4",
        "A [abcdefgh].mp4",
        "B [q1].mp4",
        "B [q1-2].mp4",
    ]
    # Same input, same names: re-runs keep skipping already downloaded files.
    again = [v.filename for v in VideoService._disambiguate_filenames(videos)]
    assert again == names


def test_folder_series_paths_include_course_ancestors(monkeypatch) -> None:
    service = _service()
    folder_page = """
    <h1>Lernvideos</h1>
    <ol class="breadcrumb">
      <li><a href="https://ilias3.uni-stuttgart.de/go/fold/700">Lernvideos</a></li>
      <li><a href="https://ilias3.uni-stuttgart.de/go/crs/400">ASE</a></li>
      <li><a href="https://ilias3.uni-stuttgart.de/go/cat/300">Winter</a></li>
    </ol>
    """

    class Page:
        text = folder_page
        url = f"{BASE}/ilias.php?baseClass=ilrepositorygui&cmd=view&ref_id=700"

    class Repo:
        @staticmethod
        def _repository_url(ref_id: str) -> str:
            return f"{BASE}/repo/{ref_id}"

        @staticmethod
        def walk(
            ref_id: str,
            max_depth: int,
            include_unknown_containers: bool,
            skip_types: frozenset[str],
        ):
            assert "session" in skip_types
            return [
                {
                    "title": "Kapitel 2",
                    "type": MEDIACAST,
                    "url": "ilias.php?baseClass=ilmediacasthandlergui&ref_id=710",
                    "ref_id": "710",
                    "path": ["Kapitel 2: Planung", "Kapitel 2"],
                }
            ]

    class Auth:
        @staticmethod
        def ensure_logged_in() -> None:
            return None

    service.auth_service = Auth()
    service.repository_service = Repo()
    monkeypatch.setattr(service, "_get", lambda url, label: Page())

    (series,) = service.find_series("700")

    assert series.path == ("ASE", "Lernvideos", "Kapitel 2: Planung")


class _FakeResponse:
    def __init__(self, chunks: list[bytes], length: int, fail: bool = False) -> None:
        self.headers = {"Content-Type": "video/mp4", "Content-Length": str(length)}
        self._chunks = chunks
        self._fail = fail

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def iter_content(self, chunk_size: int):
        yield from self._chunks
        if self._fail:
            raise OSError("connection reset")


def test_stream_to_file_uses_private_temp_and_cleans_up(tmp_path) -> None:
    service = _service(tmp_path)
    target = tmp_path / "Series" / "video.mp4"
    responses = iter(
        [
            _FakeResponse([b"abc"], length=3),
            _FakeResponse([b"ab"], length=3),  # truncated by the server
            _FakeResponse([b"a"], length=3, fail=True),  # connection dropped
        ]
    )

    class Auth:
        @staticmethod
        def get(url: str, **kwargs: object) -> _FakeResponse:
            return next(responses)

    service.auth_service = Auth()

    service._stream_to_file("https://cdn/x.mp4", target)
    assert target.read_bytes() == b"abc"

    other = tmp_path / "Series" / "other.mp4"
    with pytest.raises(IliasVideoError, match="incomplete download"):
        service._stream_to_file("https://cdn/y.mp4", other)
    with pytest.raises(OSError, match="connection reset"):
        service._stream_to_file("https://cdn/z.mp4", other)

    # Only the finished file remains: no shared or leftover .part files.
    assert sorted(p.name for p in target.parent.iterdir()) == ["video.mp4"]
