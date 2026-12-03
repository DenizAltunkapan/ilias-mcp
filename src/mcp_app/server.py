from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime

import anyio
import requests
from mcp.server.mcpserver import Context, MCPServer

from core.config import Settings, load_settings
from services.auth_service import AuthService, IliasAuthError
from services.calendar_service import CalendarService, IliasCalendarError
from services.course_service import CourseService, IliasCourseError
from services.exercise_service import ExerciseService, IliasExerciseError
from services.news_service import IliasNewsError, NewsService
from services.repository_service import IliasRepositoryError, RepositoryService
from services.task_service import IliasTaskError, TaskService
from services.video_service import IliasVideoError, VideoService

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


_APP_STATE: AppContext | None = None


class AppContext:
    def __init__(
        self,
        settings: Settings,
        auth_service: AuthService,
        course_service: CourseService,
        calendar_service: CalendarService,
        news_service: NewsService,
        repository_service: RepositoryService,
        exercise_service: ExerciseService,
        video_service: VideoService,
        task_service: TaskService,
    ) -> None:
        self.settings = settings
        self.auth_service = auth_service
        self.course_service = course_service
        self.calendar_service = calendar_service
        self.news_service = news_service
        self.repository_service = repository_service
        self.exercise_service = exercise_service
        self.video_service = video_service
        self.task_service = task_service


@asynccontextmanager
async def lifespan(_: MCPServer) -> AsyncIterator[AppContext]:
    settings = load_settings()
    logger.info(
        "Initializing ILIAS MCP server (base_url=%s, client_id=%s, lang=%s, timeout=%ss)",
        settings.ilias_base_url,
        settings.ilias_client_id,
        settings.lang,
        settings.timeout_seconds,
    )
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "ilias-mcp/0.1 (+python-requests)",
            "Referer": settings.login_page,
        }
    )

    auth_service = AuthService(settings=settings, session=session)
    course_service = CourseService(
        settings=settings, session=session, auth_service=auth_service
    )
    calendar_service = CalendarService(
        settings=settings, session=session, auth_service=auth_service
    )
    news_service = NewsService(
        settings=settings, session=session, auth_service=auth_service
    )
    repository_service = RepositoryService(
        settings=settings, session=session, auth_service=auth_service
    )
    exercise_service = ExerciseService(
        settings=settings, session=session, auth_service=auth_service
    )
    video_service = VideoService(
        settings=settings,
        session=session,
        auth_service=auth_service,
        repository_service=repository_service,
    )
    task_service = TaskService(
        settings=settings,
        session=session,
        auth_service=auth_service,
        exercise_service=exercise_service,
    )
    logger.info("ILIAS MCP server initialized and ready.")
    global _APP_STATE
    _APP_STATE = AppContext(
        settings=settings,
        auth_service=auth_service,
        course_service=course_service,
        calendar_service=calendar_service,
        news_service=news_service,
        repository_service=repository_service,
        exercise_service=exercise_service,
        video_service=video_service,
        task_service=task_service,
    )
    try:
        yield _APP_STATE
    finally:
        _APP_STATE = None
        logger.info("Shutting down ILIAS MCP server.")


mcp = MCPServer(
    "ilias-mcp",
    lifespan=lifespan,
    instructions=(
        "Use this server for ILIAS operations. "
        "Call login first, then list_courses to retrieve enrolled courses."
    ),
)


def _app(ctx: Context[AppContext]) -> AppContext:
    app = ctx.request_context.lifespan_context
    if not app:
        raise RuntimeError("Lifespan context is not initialized.")
    return app


@mcp.tool()
async def login(ctx: Context[AppContext]) -> dict[str, str]:
    """Authenticate to ILIAS using credentials from .env."""
    app = _app(ctx)
    try:
        message = app.auth_service.login()
        logger.info("Login succeeded.")
        return {"status": "ok", "message": message}
    except IliasAuthError as exc:
        logger.warning("Login failed: %s", exc)
        return {"status": "error", "message": str(exc)}


@mcp.tool()
async def list_courses(ctx: Context[AppContext]) -> dict[str, object]:
    """Return all enrolled ILIAS courses with title, URL and ref_id."""
    app = _app(ctx)
    try:
        courses = app.course_service.list_courses()
    except (IliasAuthError, IliasCourseError) as exc:
        logger.warning("Course listing failed: %s", exc)
        return {"status": "error", "message": str(exc), "courses": []}

    return {
        "status": "ok",
        "count": len(courses),
        "courses": [
            {"title": c.title, "url": c.url, "ref_id": c.ref_id} for c in courses
        ],
    }


@mcp.tool()
async def list_calendar_events(
    ctx: Context[AppContext],
    seed: str = "",
) -> dict[str, object]:
    """List calendar agenda events for a given day (`YYYY-MM-DD`)."""
    app = _app(ctx)
    day = seed.strip() or datetime.now().astimezone().date().isoformat()
    try:
        # ILIAS silently falls back to today for an unparsable seed, which
        # would return events for the wrong day without any error.
        date.fromisoformat(day)
    except ValueError:
        return {
            "status": "error",
            "message": f"seed must be a date in YYYY-MM-DD format, got {day!r}",
            "seed": day,
            "events": [],
        }
    try:
        events = app.calendar_service.list_events(day)
    except (IliasAuthError, IliasCalendarError) as exc:
        logger.warning("Calendar listing failed: %s", exc)
        return {"status": "error", "message": str(exc), "seed": day, "events": []}

    return {
        "status": "ok",
        "seed": day,
        "count": len(events),
        "events": [
            {
                "date": event.date_label,
                "time": event.time_label,
                "title": event.title,
                "action_url": event.action_url,
                "properties": event.properties,
            }
            for event in events
        ],
    }


@mcp.tool()
async def server_info(ctx: Context[AppContext]) -> dict[str, str]:
    """Return non-sensitive runtime configuration metadata."""
    app = _app(ctx)
    return {
        "base_url": app.settings.ilias_base_url,
        "client_id": app.settings.ilias_client_id,
        "lang": app.settings.lang,
        "timeout_seconds": str(app.settings.timeout_seconds),
        "download_dir": app.settings.download_dir,
        "dashboard_news_url": app.settings.dashboard_news_url,
    }


@mcp.tool()
async def list_repository_items(
    ctx: Context[AppContext],
    ref_id: str,
) -> dict[str, object]:
    """List child items (course/folder/file/forum/...) under an ILIAS repository ref_id."""
    app = _app(ctx)
    try:
        items = app.repository_service.list_items(ref_id=ref_id)
    except (IliasAuthError, IliasRepositoryError) as exc:
        logger.warning("Repository listing failed for ref_id=%s: %s", ref_id, exc)
        return {"status": "error", "message": str(exc), "ref_id": ref_id, "items": []}

    return {
        "status": "ok",
        "ref_id": ref_id,
        "count": len(items),
        "items": [
            {
                "title": item.title,
                "type": item.item_type,
                "url": item.url,
                "ref_id": item.ref_id,
            }
            for item in items
        ],
    }


@mcp.tool()
async def get_repository_item_details(
    ctx: Context[AppContext],
    ref_id: str,
) -> dict[str, object]:
    """Get page-level details for a repository item, including detected file URL if available."""
    app = _app(ctx)
    try:
        details = app.repository_service.get_item_details(ref_id=ref_id)
    except (IliasAuthError, IliasRepositoryError) as exc:
        logger.warning("Repository details failed for ref_id=%s: %s", ref_id, exc)
        return {"status": "error", "message": str(exc), "ref_id": ref_id}

    return {"status": "ok", **details}


@mcp.tool()
async def get_file_content(
    ctx: Context[AppContext],
    ref_id: str,
    max_chars: int = 20000,
    max_pdf_pages: int = 20,
) -> dict[str, object]:
    """Download file content by ref_id. PDFs are parsed to text via pypdf."""
    app = _app(ctx)
    try:
        content = app.repository_service.fetch_file_content(
            ref_id=ref_id,
            max_chars=max_chars,
            max_pdf_pages=max_pdf_pages,
        )
    except (IliasAuthError, IliasRepositoryError) as exc:
        logger.warning("File retrieval failed for ref_id=%s: %s", ref_id, exc)
        return {"status": "error", "message": str(exc), "ref_id": ref_id}

    return {
        "status": "ok",
        "ref_id": content.ref_id,
        "title": content.title,
        "file_url": content.file_url,
        "content_type": content.content_type,
        "parsed_with": content.parsed_with,
        "text": content.text,
    }


@mcp.tool()
async def crawl_repository(
    ctx: Context[AppContext],
    ref_id: str,
    max_depth: int = 8,
) -> dict[str, object]:
    """Recursively crawl an ILIAS course/folder and return all discovered repository items."""
    app = _app(ctx)
    try:
        items = app.repository_service.walk(ref_id=ref_id, max_depth=max_depth)
    except (IliasAuthError, IliasRepositoryError) as exc:
        logger.warning("Repository crawl failed for ref_id=%s: %s", ref_id, exc)
        return {"status": "error", "message": str(exc), "ref_id": ref_id, "items": []}

    return {
        "status": "ok",
        "ref_id": ref_id,
        "max_depth": max_depth,
        "count": len(items),
        "items": items,
    }


@mcp.tool()
async def download_repository_files(
    ctx: Context[AppContext],
    ref_id: str,
    extensions: str = "pdf",
    max_depth: int = 8,
    output_dir: str = "",
    overwrite: bool = False,
) -> dict[str, object]:
    """Recursively download files below ref_id. Defaults to PDFs and preserves folders."""
    app = _app(ctx)
    ext_list = [part.strip() for part in extensions.split(",") if part.strip()]
    try:
        files = app.repository_service.download_files(
            ref_id=ref_id,
            output_dir=output_dir or None,
            extensions=ext_list,
            max_depth=max_depth,
            overwrite=overwrite,
        )
    except (IliasAuthError, IliasRepositoryError, OSError) as exc:
        logger.warning("Repository download failed for ref_id=%s: %s", ref_id, exc)
        return {
            "status": "error",
            "message": str(exc),
            "ref_id": ref_id,
            "files": [],
        }

    return {
        "status": "ok",
        "ref_id": ref_id,
        "extensions": ext_list,
        "output_dir": output_dir or app.settings.download_dir,
        "count": len(files),
        "files": [
            {
                "title": file.title,
                "ref_id": file.ref_id,
                "file_url": file.file_url,
                "local_path": file.local_path,
                "content_type": file.content_type,
                "size_bytes": file.size_bytes,
                "status": file.status,
            }
            for file in files
        ],
    }


@mcp.tool()
async def download_file(
    ctx: Context[AppContext],
    ref_id: str,
    output_dir: str = "",
    filename: str = "",
    overwrite: bool = False,
) -> dict[str, object]:
    """Download one ILIAS file object by ref_id."""
    app = _app(ctx)
    try:
        file = app.repository_service.download_file(
            ref_id=ref_id,
            output_dir=output_dir or None,
            filename=filename,
            overwrite=overwrite,
        )
    except (IliasAuthError, IliasRepositoryError, OSError) as exc:
        logger.warning("Single file download failed for ref_id=%s: %s", ref_id, exc)
        return {"status": "error", "message": str(exc), "ref_id": ref_id}

    return {
        "status": "ok",
        "file": {
            "title": file.title,
            "ref_id": file.ref_id,
            "file_url": file.file_url,
            "local_path": file.local_path,
            "content_type": file.content_type,
            "size_bytes": file.size_bytes,
            "status": file.status,
        },
    }


@mcp.tool()
async def list_lecture_videos(
    ctx: Context[AppContext],
    ref_id: str,
    max_depth: int = 3,
) -> dict[str, object]:
    """List lecture recordings (Opencast series and MediaCasts).

    `ref_id` may be a video series itself or a course/folder; for a course the
    folders below it are searched up to `max_depth` levels deep.
    """
    app = _app(ctx)

    def collect() -> list[dict[str, object]]:
        found = []
        for series in app.video_service.find_series(ref_id, max_depth=max_depth):
            videos = app.video_service.list_videos(series)
            found.append(
                {
                    "ref_id": series.ref_id,
                    "title": series.title,
                    "source": series.source,
                    "path": list(series.path),
                    "count": len(videos),
                    "videos": [
                        {
                            "video_id": video.video_id,
                            "title": video.title,
                            "date": video.date,
                            "description": video.description,
                            "duration_seconds": video.duration_seconds,
                            "downloadable": bool(video.download_url),
                            "filename": video.filename,
                        }
                        for video in videos
                    ],
                }
            )
        return found

    try:
        series_list = await anyio.to_thread.run_sync(collect)
    except (IliasAuthError, IliasRepositoryError, IliasVideoError) as exc:
        logger.warning("Listing lecture videos failed for ref_id=%s: %s", ref_id, exc)
        return {"status": "error", "message": str(exc), "ref_id": ref_id, "series": []}

    return {
        "status": "ok",
        "ref_id": ref_id,
        "series_count": len(series_list),
        "video_count": sum(int(series["count"]) for series in series_list),
        "series": series_list,
    }


@mcp.tool()
async def download_lecture_videos(
    ctx: Context[AppContext],
    ref_id: str,
    video_ids: list[str] | None = None,
    max_videos: int = 5,
    output_dir: str = "",
    overwrite: bool = False,
    max_depth: int = 3,
) -> dict[str, object]:
    """Download lecture recordings below a series, course or folder ref_id.

    Pass `video_ids` from list_lecture_videos to pick specific recordings;
    otherwise every recording is selected. At most `max_videos` files are
    downloaded per call (recordings are large); call again to continue, since
    files that already exist are skipped. Files are stored as
    <output_dir>/<course>/<series>/<date - title>.mp4.
    """
    app = _app(ctx)
    try:
        results, remaining = await anyio.to_thread.run_sync(
            lambda: app.video_service.download_videos(
                ref_id=ref_id,
                video_ids=video_ids or [],
                output_dir=output_dir or None,
                overwrite=overwrite,
                max_videos=max_videos,
                max_depth=max_depth,
            )
        )
    except (IliasAuthError, IliasRepositoryError, IliasVideoError, OSError) as exc:
        logger.warning("Lecture video download failed for ref_id=%s: %s", ref_id, exc)
        return {"status": "error", "message": str(exc), "ref_id": ref_id, "videos": []}

    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    return {
        "status": "ok",
        "ref_id": ref_id,
        "output_dir": output_dir or app.settings.download_dir,
        "counts": counts,
        "remaining": remaining,
        "videos": [
            {
                "video_id": result.video_id,
                "title": result.title,
                "series_title": result.series_title,
                "local_path": result.local_path,
                "size_bytes": result.size_bytes,
                "status": result.status,
                "message": result.message,
            }
            for result in results
        ],
    }


@mcp.tool()
async def list_dashboard_news(
    ctx: Context[AppContext],
    limit: int = 30,
) -> dict[str, object]:
    """List news from the personal ILIAS dashboard (`ilPDNewsGUI`)."""
    app = _app(ctx)
    try:
        news = app.news_service.list_dashboard_news(limit=limit)
    except (IliasAuthError, IliasNewsError) as exc:
        logger.warning("Dashboard news listing failed: %s", exc)
        return {"status": "error", "message": str(exc), "news": []}

    return {
        "status": "ok",
        "count": len(news),
        "news": [
            {
                "title": item.title,
                "content": item.content,
                "context_title": item.context_title,
                "context_url": item.context_url,
                "ref_id": item.ref_id,
                "author": item.author,
                "date": item.date_label,
                "url": item.url,
            }
            for item in news
        ],
    }


@mcp.tool()
async def list_upcoming_deadlines(
    ctx: Context[AppContext],
    include_without_deadline: bool = False,
    include_details: bool = True,
) -> dict[str, object]:
    """List open submissions across all courses, earliest deadline first.

    Reads ILIAS' own task list ("Aufgaben"), which holds the currently open
    exercise assignments of every course. With `include_details`, each one is
    enriched with its course, assignment title and submission status; `ref_id`
    and `ass_id` can be passed straight to the submission tools. Tasks without
    a deadline (e.g. unpublished forum drafts) are only included on request.
    """
    app = _app(ctx)
    try:
        tasks = await anyio.to_thread.run_sync(
            lambda: app.task_service.list_tasks(include_details=include_details)
        )
    except (IliasAuthError, IliasTaskError) as exc:
        logger.warning("Listing upcoming deadlines failed: %s", exc)
        return {"status": "error", "message": str(exc), "tasks": []}

    if not include_without_deadline:
        tasks = [task for task in tasks if task.end]
    return {
        "status": "ok",
        "count": len(tasks),
        "tasks": [
            {
                "title": task.title,
                "type": task.item_type,
                "course": task.course,
                "context": task.context,
                "assignment": task.assignment,
                "start": task.start,
                "end": task.end,
                "days_left": TaskService.days_left(task.end),
                "status": task.status,
                "ref_id": task.ref_id,
                "ass_id": task.ass_id,
                "url": task.url,
            }
            for task in tasks
        ],
    }


@mcp.tool()
async def list_exercise_assignments(
    ctx: Context[AppContext],
    ref_id: str,
) -> dict[str, object]:
    """List all assignments (Übungsblätter) for an ILIAS exercise object by ref_id."""
    app = _app(ctx)
    try:
        assignments = app.exercise_service.list_assignments(ref_id=ref_id)
    except (IliasAuthError, IliasExerciseError) as exc:
        logger.warning("Exercise listing failed for ref_id=%s: %s", ref_id, exc)
        return {
            "status": "error",
            "message": str(exc),
            "ref_id": ref_id,
            "assignments": [],
        }

    return {
        "status": "ok",
        "ref_id": ref_id,
        "count": len(assignments),
        "assignments": [
            {
                "ass_id": a.ass_id,
                "title": a.title,
                "deadline": a.deadline,
                "status": a.status,
            }
            for a in assignments
        ],
    }


@mcp.tool()
async def submit_exercise_file(
    ctx: Context[AppContext],
    ref_id: str,
    ass_id: str,
    local_path: str,
) -> dict[str, object]:
    """Upload a local file as a submission for an ILIAS exercise assignment.

    ref_id: ref_id of the exercise object (e.g. Abgabe-Gruppe).
    ass_id: assignment ID obtained from list_exercise_assignments.
    local_path: absolute or home-relative path to the file to upload.
    """
    app = _app(ctx)
    try:
        result = app.exercise_service.submit_file(
            ref_id=ref_id, ass_id=ass_id, local_path=local_path
        )
    except (IliasAuthError, IliasExerciseError, OSError) as exc:
        logger.warning(
            "Exercise submission failed for ref_id=%s ass_id=%s: %s",
            ref_id,
            ass_id,
            exc,
        )
        return {"status": "error", "message": str(exc)}

    return {"status": "ok", **result}


@mcp.tool()
async def list_submitted_files(
    ctx: Context[AppContext],
    ref_id: str,
    ass_id: str,
) -> dict[str, object]:
    """List all files already submitted for an exercise assignment, with their delivery IDs."""
    app = _app(ctx)
    try:
        files = app.exercise_service.list_submitted_files(ref_id=ref_id, ass_id=ass_id)
    except (IliasAuthError, IliasExerciseError) as exc:
        logger.warning(
            "List submitted files failed for ref_id=%s ass_id=%s: %s",
            ref_id,
            ass_id,
            exc,
        )
        return {"status": "error", "message": str(exc), "files": []}
    return {
        "status": "ok",
        "ref_id": ref_id,
        "ass_id": ass_id,
        "count": len(files),
        "files": files,
    }


@mcp.tool()
async def delete_submitted_files(
    ctx: Context[AppContext],
    ref_id: str,
    ass_id: str,
    delivery_ids: list[str],
) -> dict[str, object]:
    """Delete one or more submitted files by their delivery_id (from list_submitted_files).

    delivery_ids: list of delivery_id strings to delete.
    """
    app = _app(ctx)
    try:
        result = app.exercise_service.delete_submitted_files(
            ref_id=ref_id, ass_id=ass_id, delivery_ids=delivery_ids
        )
    except (IliasAuthError, IliasExerciseError) as exc:
        logger.warning(
            "Delete submitted files failed for ref_id=%s ass_id=%s: %s",
            ref_id,
            ass_id,
            exc,
        )
        return {"status": "error", "message": str(exc)}
    return {"status": "ok", **result}


@mcp.tool()
async def list_team_members(
    ctx: Context[AppContext],
    ref_id: str,
    ass_id: str,
) -> dict[str, object]:
    """List current team members for an exercise assignment submission team."""
    app = _app(ctx)
    try:
        members = app.exercise_service.list_team_members(ref_id=ref_id, ass_id=ass_id)
    except (IliasAuthError, IliasExerciseError) as exc:
        logger.warning(
            "Team listing failed for ref_id=%s ass_id=%s: %s", ref_id, ass_id, exc
        )
        return {"status": "error", "message": str(exc), "members": []}

    return {
        "status": "ok",
        "ref_id": ref_id,
        "ass_id": ass_id,
        "count": len(members),
        "members": [{"user_id": m.user_id, "name": m.name} for m in members],
    }


@mcp.tool()
async def search_users(
    ctx: Context[AppContext],
    ref_id: str,
    ass_id: str,
    term: str,
) -> dict[str, object]:
    """Search ILIAS users by name or login fragment.

    Returns login names that can be passed to add_team_member.
    """
    app = _app(ctx)
    try:
        results = app.exercise_service.search_users(
            ref_id=ref_id, ass_id=ass_id, term=term
        )
    except (IliasAuthError, IliasExerciseError) as exc:
        logger.warning("User search failed term=%s: %s", term, exc)
        return {"status": "error", "message": str(exc), "results": []}
    return {"status": "ok", "term": term, "count": len(results), "results": results}


@mcp.tool()
async def add_team_member(
    ctx: Context[AppContext],
    ref_id: str,
    ass_id: str,
    username: str,
) -> dict[str, object]:
    """Add a user to the submission team by their ILIAS login name (e.g. st123456).

    ref_id: ref_id of the exercise object.
    ass_id: assignment ID from list_exercise_assignments.
    username: ILIAS login name of the person to add.
    """
    app = _app(ctx)
    try:
        result = app.exercise_service.add_team_member(
            ref_id=ref_id, ass_id=ass_id, username=username
        )
    except (IliasAuthError, IliasExerciseError) as exc:
        logger.warning(
            "Add team member failed for ref_id=%s ass_id=%s user=%s: %s",
            ref_id,
            ass_id,
            username,
            exc,
        )
        return {"status": "error", "message": str(exc)}

    return {"status": "ok", **result}


@mcp.tool()
async def remove_team_member(
    ctx: Context[AppContext],
    ref_id: str,
    ass_id: str,
    user_id: str,
) -> dict[str, object]:
    """Remove a user from the submission team by their ILIAS user_id.

    user_id can be obtained from list_team_members.
    """
    app = _app(ctx)
    try:
        result = app.exercise_service.remove_team_member(
            ref_id=ref_id, ass_id=ass_id, user_id=user_id
        )
    except (IliasAuthError, IliasExerciseError) as exc:
        logger.warning(
            "Remove team member failed for ref_id=%s ass_id=%s user_id=%s: %s",
            ref_id,
            ass_id,
            user_id,
            exc,
        )
        return {"status": "error", "message": str(exc)}

    return {"status": "ok", **result}


@mcp.resource("ilias://courses")
async def courses_resource() -> str:
    """All enrolled ILIAS courses as a context document."""
    app = _APP_STATE
    if app is None:
        return "Error fetching courses: server is not initialized."

    try:
        app.auth_service.ensure_logged_in()
        courses = app.course_service.list_courses()
    except (IliasAuthError, IliasCourseError) as exc:
        return f"Error fetching courses: {exc}"

    if not courses:
        return "No enrolled courses found."

    lines = ["# Enrolled ILIAS Courses\n"]
    for c in courses:
        lines.append(f"- **{c.title}** (ref_id: `{c.ref_id}`, url: {c.url})")
    return "\n".join(lines)


@mcp.prompt(
    title="Summarize latest course lecture",
    description=(
        "Summarize the latest lecture for a course and relate it to recent "
        "exercise sheets."
    ),
)
def summarize_latest_course_lecture(
    course_name: str,
    course_ref_id: str = "",
    lecture_hint: str = "",
    exercise_hint: str = "",
) -> str:
    """Create a reusable study prompt for the latest lecture of a course."""
    course_selector = (
        f"Use the course with ref_id `{course_ref_id}`."
        if course_ref_id.strip()
        else f"Find the course by the name `{course_name}`."
    )
    lecture_selector = (
        f"If multiple lecture files could match, prefer material matching this hint: `{lecture_hint}`."
        if lecture_hint.strip()
        else "Identify the latest lecture from dates, order, filenames, or folder structure."
    )
    exercise_selector = (
        f"When looking at exercise sheets, especially consider this hint: `{exercise_hint}`."
        if exercise_hint.strip()
        else "Identify the newest exercise sheets from dates, deadlines, order, filenames, or folder structure."
    )

    return f"""
Summarize the latest lecture for the course `{course_name}`.

Use the ILIAS MCP server:
1. Call `login` first.
2. {course_selector}
3. Use `list_courses`, `crawl_repository`, `list_repository_items`, `get_repository_item_details`, and `get_file_content` to find and read the relevant lecture material.
4. {lecture_selector}
5. Search the same course for the newest exercise sheets. Use repository files and, if an exercise object exists, `list_exercise_assignments`.
6. {exercise_selector}

Answer in the same language as the current conversation with the user. Do not choose the response language based on this prompt being written in English.

Use this structure:

## Table of Contents
First list the core topics of the latest lecture. Explain each topic directly in 2-4 sentences, not just as a keyword.

## Latest Lecture Summary
Summarize the lecture precisely. Put definitions, theorems, examples, and proof ideas into a clear conceptual order.

## Relevant Formulas
List the important formulas, equations, algorithms, or calculation rules. Explain the meaning of the variables and when each formula is used.

## Exam Relevance
Assess which content is likely to be relevant for the exam. Justify the assessment using the lecture material and the newest exercise sheets.

## Exercise Relevance
Show which topics are directly needed for current or newest exercise sheets. Refer to concrete sheet or task titles when they are identifiable from the material.

## Study Plan
Give a short prioritized study order for this material.

If you cannot clearly identify the latest lecture or the newest exercise sheets, say so transparently and name the heuristic you used.
""".strip()


def main() -> None:
    logger.info("Starting ILIAS MCP server process...")
    mcp.run()


if __name__ == "__main__":
    main()
