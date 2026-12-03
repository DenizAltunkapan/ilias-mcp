from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, datetime
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, Tag

from core.config import Settings
from core.dates import parse_ilias_date
from domain.models import ExerciseOverview, IliasTask
from services.auth_service import AuthService
from services.exercise_service import ExerciseService, IliasExerciseError
from services.repository_service import RepositoryService

# Property labels of the task list, German and English UI.
_START_LABELS = {"beginn", "start"}
_END_LABELS = {"ende", "end", "deadline"}
_EXERCISE_ASSIGNMENT = re.compile(r"/go/exc/\d+/(\d+)")


class IliasTaskError(RuntimeError):
    pass


class TaskService:
    """Open tasks (submissions, drafts) from ILIAS' own task list."""

    def __init__(
        self,
        settings: Settings,
        session: requests.Session,
        auth_service: AuthService,
        exercise_service: ExerciseService,
    ) -> None:
        self.settings = settings
        self.session = session
        self.auth_service = auth_service
        self.exercise_service = exercise_service

    def list_tasks(self, include_details: bool = True) -> list[IliasTask]:
        """Return all open tasks, those with the earliest end first.

        With include_details, every exercise task is enriched with its course,
        assignment title and submission status (one request per exercise).
        """
        self.auth_service.ensure_logged_in()
        try:
            resp = self.auth_service.get(self.settings.tasks_url)
        except requests.RequestException as exc:
            raise IliasTaskError(f"Failed to fetch task list: {exc}") from exc

        tasks = self._parse_tasks(resp.text)
        if include_details:
            tasks = self._with_exercise_details(tasks)
        return sorted(tasks, key=lambda task: (not task.end, task.end, task.title))

    def _parse_tasks(self, html: str, today: date | None = None) -> list[IliasTask]:
        soup = BeautifulSoup(html, "html.parser")
        scope = soup.select_one("#il_center_col") or soup
        tasks: list[IliasTask] = []
        for item in scope.select(".il-item"):
            title_node = item.select_one(".il-item-title")
            if title_node is None:
                continue
            link = title_node.find(["a", "button"])
            href = str(
                (link.get("href") or link.get("data-action") or "") if link else ""
            )
            url = urljoin(f"{self.settings.ilias_base_url}/", href) if href else ""

            context = start = end = ""
            for name, value in self._properties(item):
                label = name.lower()
                if label in _START_LABELS:
                    start = parse_ilias_date(value, today) or value
                elif label in _END_LABELS:
                    end = parse_ilias_date(value, today) or value
                elif name and value and not context:
                    # The first other property names the object, e.g.
                    # "Übung: Homework Submissions" or "Forum: Frageforum".
                    context = value

            assignment = _EXERCISE_ASSIGNMENT.search(url)
            tasks.append(
                IliasTask(
                    title=RepositoryService._clean(
                        title_node.get_text(" ", strip=True)
                    ),
                    item_type=RepositoryService._guess_item_type(url, ""),
                    context=context,
                    start=start,
                    end=end,
                    url=url,
                    ref_id=RepositoryService._extract_ref_id(url),
                    ass_id=assignment.group(1) if assignment else "",
                )
            )
        return tasks

    def _with_exercise_details(self, tasks: list[IliasTask]) -> list[IliasTask]:
        overviews: dict[str, ExerciseOverview | None] = {}
        enriched: list[IliasTask] = []
        for task in tasks:
            if task.item_type != "exercise" or not task.ref_id:
                enriched.append(task)
                continue
            if task.ref_id not in overviews:
                try:
                    overviews[task.ref_id] = self.exercise_service.overview(task.ref_id)
                except IliasExerciseError:
                    # The task itself is still worth reporting without details.
                    overviews[task.ref_id] = None
            overview = overviews[task.ref_id]
            if overview is None:
                enriched.append(task)
                continue
            assignment = next(
                (a for a in overview.assignments if a.ass_id == task.ass_id), None
            )
            enriched.append(
                replace(
                    task,
                    course=overview.course_title,
                    assignment=assignment.title if assignment else "",
                    status=assignment.status if assignment else "",
                )
            )
        return enriched

    @staticmethod
    def _properties(item: Tag) -> list[tuple[str, str]]:
        pairs = []
        for name in item.select(".il-item-property-name"):
            value = name.find_next_sibling(class_="il-item-property-value")
            pairs.append(
                (
                    RepositoryService._clean(name.get_text(" ", strip=True)),
                    RepositoryService._clean(value.get_text(" ", strip=True))
                    if value
                    else "",
                )
            )
        return pairs

    @staticmethod
    def days_left(end: str, now: datetime | None = None) -> float | None:
        """Days until an ISO 'YYYY-MM-DD[ HH:MM]' end, rounded to 0.1."""
        if not end:
            return None
        try:
            deadline = datetime.fromisoformat(end)
        except ValueError:
            return None
        now = now or datetime.now()
        return round((deadline - now).total_seconds() / 86400, 1)
