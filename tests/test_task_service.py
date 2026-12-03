from datetime import date, datetime

from core.config import Settings
from domain.models import ExerciseAssignment, ExerciseOverview
from services.exercise_service import IliasExerciseError
from services.task_service import TaskService

BASE = "https://ilias3.uni-stuttgart.de"

# Trimmed copy of ILIAS' "Aufgaben" page (ilderivedtasksgui).
TASKS_PAGE = """
<div id="il_center_col">
  <div class="panel-heading ilHeader">Mit Endtermin</div>
  <div class="il-item-group-items">
    <div class="il-item il-std-item">
      <h4 class="il-item-title">
        <button class="btn btn-link"
                data-action="https://ilias3.uni-stuttgart.de/go/exc/4621901/140398">
          Abgabe zur Übungseinheit "Homework 4"
        </button>
      </h4>
      <div class="row">
        <div><span class="il-item-property-name">Übung</span>
             <span class="il-item-property-value">Homework Submissions</span></div>
        <div><span class="il-item-property-name">Beginn</span>
             <span class="il-item-property-value">27. Nov 2026, 14:00</span></div>
      </div>
      <div class="row">
        <div><span class="il-item-property-name">Ende</span>
             <span class="il-item-property-value">8. Jan 2027, 14:00</span></div>
        <div><span class="il-item-property-name"></span>
             <span class="il-item-property-value"></span></div>
      </div>
    </div>
    <div class="il-item il-std-item">
      <h4 class="il-item-title">
        <button class="btn btn-link"
                data-action="https://ilias3.uni-stuttgart.de/go/exc/4675369/145350">
          Abgabe zur Übungseinheit "Requirements Specification"
        </button>
      </h4>
      <div class="row">
        <div><span class="il-item-property-name">Übung</span>
             <span class="il-item-property-value">Project Deliverables</span></div>
        <div><span class="il-item-property-name">Ende</span>
             <span class="il-item-property-value">12. Dez 2026, 00:00</span></div>
      </div>
    </div>
  </div>
  <div class="panel-heading ilHeader">Ohne Endtermin</div>
  <div class="il-item-group-items">
    <div class="il-item il-std-item">
      <h4 class="il-item-title">
        <button class="btn btn-link"
                data-action="ilias.php?baseClass=ilrepositorygui&amp;cmdClass=ilObjForumGUI&amp;cmd=editThreadDraft&amp;ref_id=4468287&amp;draft_id=1">
          Veröffentlichen des Entwurfs „Frage zu Structs“
        </button>
      </h4>
      <div class="row">
        <div><span class="il-item-property-name">Forum</span>
             <span class="il-item-property-value">Allgemeines Diskussionsforum</span></div>
      </div>
    </div>
  </div>
</div>
"""


def _service(exercise_service: object = None) -> TaskService:
    service = TaskService.__new__(TaskService)
    service.settings = Settings(
        ilias_user="user",
        ilias_pass="pass",
        ilias_base_url=BASE,
        ilias_client_id="Uni_Stuttgart",
    )
    service.exercise_service = exercise_service
    return service


def test_parse_task_list() -> None:
    tasks = _service()._parse_tasks(TASKS_PAGE, today=date(2026, 12, 3))

    assert [
        (t.item_type, t.context, t.start, t.end, t.ref_id, t.ass_id) for t in tasks
    ] == [
        (
            "exercise",
            "Homework Submissions",
            "2026-11-27 14:00",
            "2027-01-08 14:00",
            "4621901",
            "140398",
        ),
        (
            "exercise",
            "Project Deliverables",
            "",
            "2026-12-12 00:00",
            "4675369",
            "145350",
        ),
        ("forum", "Allgemeines Diskussionsforum", "", "", "4468287", ""),
    ]
    assert tasks[0].title == 'Abgabe zur Übungseinheit "Homework 4"'
    assert tasks[2].url.startswith(f"{BASE}/ilias.php?")


def test_list_tasks_enriches_exercises_once_and_sorts_by_end(monkeypatch) -> None:
    calls: list[str] = []

    class Exercises:
        @staticmethod
        def overview(ref_id: str) -> ExerciseOverview:
            calls.append(ref_id)
            if ref_id == "4675369":
                raise IliasExerciseError("500 Server Error")
            return ExerciseOverview(
                course_title="Post-Quantum Cryptography",
                assignments=[
                    ExerciseAssignment("140398", "Homework 4", "", "nicht abgegeben")
                ],
            )

    class Page:
        text = TASKS_PAGE

    class Auth:
        @staticmethod
        def ensure_logged_in() -> None:
            return None

        @staticmethod
        def get(url: str) -> Page:
            return Page()

    service = _service(Exercises())
    service.auth_service = Auth()

    tasks = service.list_tasks()

    # Earliest end first, tasks without an end last.
    assert [t.ass_id for t in tasks] == ["145350", "140398", ""]
    homework = tasks[1]
    assert (homework.course, homework.assignment, homework.status) == (
        "Post-Quantum Cryptography",
        "Homework 4",
        "nicht abgegeben",
    )
    # A failing exercise page keeps the task, just without details.
    assert (tasks[0].course, tasks[0].status) == ("", "")
    assert sorted(calls) == ["4621901", "4675369"]

    plain = service.list_tasks(include_details=False)
    assert all(not t.course for t in plain)
    assert len(calls) == 2


def test_days_left() -> None:
    now = datetime(2026, 12, 3, 14, 0)
    assert TaskService.days_left("2026-12-11 14:00", now) == 8.0
    assert TaskService.days_left("2026-12-03 02:00", now) == -0.5
    assert TaskService.days_left("2026-12-04", now) == 0.4
    assert TaskService.days_left("", now) is None
    assert TaskService.days_left("8. Jan", now) is None
