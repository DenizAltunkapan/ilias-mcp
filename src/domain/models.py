from dataclasses import dataclass


@dataclass(frozen=True)
class Course:
    title: str
    url: str
    ref_id: str


@dataclass(frozen=True)
class CalendarEvent:
    date_label: str
    time_label: str
    title: str
    action_url: str
    properties: dict[str, str]


@dataclass(frozen=True)
class RepositoryItem:
    title: str
    item_type: str
    url: str
    ref_id: str


@dataclass(frozen=True)
class FileContent:
    ref_id: str
    title: str
    file_url: str
    content_type: str
    text: str
    parsed_with: str


@dataclass(frozen=True)
class DownloadedFile:
    ref_id: str
    title: str
    file_url: str
    local_path: str
    content_type: str
    size_bytes: int
    status: str


@dataclass(frozen=True)
class NewsItem:
    title: str
    content: str
    context_title: str
    context_url: str
    ref_id: str
    author: str
    date_label: str
    url: str


@dataclass(frozen=True)
class ExerciseAssignment:
    ass_id: str
    title: str
    deadline: str
    status: str


@dataclass(frozen=True)
class ExerciseOverview:
    course_title: str
    assignments: list[ExerciseAssignment]


@dataclass(frozen=True)
class IliasTask:
    title: str
    item_type: str
    context: str
    start: str
    end: str
    url: str
    ref_id: str
    ass_id: str = ""
    course: str = ""
    assignment: str = ""
    status: str = ""


@dataclass(frozen=True)
class SubmittedFile:
    filename: str
    size: str
    date: str


@dataclass(frozen=True)
class TeamMember:
    user_id: str
    name: str


@dataclass(frozen=True)
class VideoSeries:
    ref_id: str
    title: str
    source: str
    url: str
    path: tuple[str, ...] = ()


@dataclass(frozen=True)
class LectureVideo:
    video_id: str
    title: str
    date: str
    description: str
    duration_seconds: int | None
    source: str
    series_ref_id: str
    series_title: str
    download_url: str
    filename: str


@dataclass(frozen=True)
class DownloadedVideo:
    video_id: str
    title: str
    series_title: str
    local_path: str
    size_bytes: int
    status: str
    message: str = ""
