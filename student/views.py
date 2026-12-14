import json
import logging
import re
import time

from django.conf import settings
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from .gateway_client import (
    GatewayError,
    change_student_password,
    get_attempt_result,
    get_current_user,
    get_exam_questions,
    get_student_results,
    list_exams,
    login_student,
    logout_session,
    refresh_access_token,
    start_exam_session,
    submit_exam_session,
)

# IDs from the API are used in URLs; anything else is skipped / rejected.
_SAFE_ID = re.compile(r"^[\w-]+$")

# Submission is still waiting on the Exam Service request body. Flip this only
# when a submit view that calls the real endpoint exists.
SUBMIT_INTEGRATED = True


def health_check(request):
    return JsonResponse({"status": "ok"})


def login_page(request):
    if request.method == "POST":
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "")

        if not email or not password:
            return render(
                request,
                "student/login.html",
                {"error": "Please enter both email and password.", "email": email},
            )

        try:
            tokens = login_student(email=email, password=password)
        except GatewayError as exc:
            return render(
                request,
                "student/login.html",
                {"error": str(exc), "email": email},
            )

        access_token = tokens.get("accessToken")
        if not access_token:
            return render(
                request,
                "student/login.html",
                {
                    "error": "Authentication succeeded, but no access token was returned.",
                    "email": email,
                },
            )

        request.session.cycle_key()
        request.session["access_token"] = access_token
        if tokens.get("refreshToken"):
            request.session["refresh_token"] = tokens["refreshToken"]
        request.session["student_email"] = email

        return redirect("student:landing_page")

    return render(request, "student/login.html")


def _require_student(request):
    """Resolve the signed-in student via /auth/me (refreshing the token once).

    Returns (access_token, profile, None) on success, or (None, None, response)
    when the caller should return that response instead.
    """
    access_token = request.session.get("access_token")
    refresh_token = request.session.get("refresh_token")

    if not access_token:
        return None, None, redirect("student:login_page")

    try:
        status_code, profile = get_current_user(access_token)

        if status_code == 401 and refresh_token:
            refreshed = refresh_access_token(refresh_token)
            if refreshed and refreshed.get("accessToken"):
                access_token = refreshed["accessToken"]
                request.session["access_token"] = access_token
                status_code, profile = get_current_user(access_token)
    except GatewayError as exc:
        return (
            None,
            None,
            render(
                request,
                "student/landing.html",
                {"profile": None, "gateway_error": str(exc)},
            ),
        )

    if status_code != 200:
        request.session.flush()
        return None, None, redirect("student:login_page")

    # The portal is student-only. Anything else is rejected, not shown a list.
    if (profile or {}).get("role") != "STUDENT":
        request.session.flush()
        return (
            None,
            None,
            render(
                request,
                "student/login.html",
                {"error": "This portal is for student accounts only."},
            ),
        )

    return access_token, profile, None


def _load_exams(access_token):
    """Fetch the exam list. Returns (exams, state, message).

    state: "ok" | "pending" | "error" | "unauthorized".
    GET /api/v1/exam is not documented as filtered to the caller. Until the
    Exam Service team confirms it, the list is neither fetched nor shown:
    showing every exam would break "only my assigned exams".
    """
    if not settings.EXAM_LIST_IS_SERVER_FILTERED:
        return None, "pending", None

    try:
        exams_status, exams = list_exams(access_token)
    except GatewayError as exc:
        return None, "error", str(exc)

    if exams_status == 401:
        return None, "unauthorized", None
    if exams_status != 200 or exams is None:
        return (
            None,
            "error",
            f"Could not load your examinations (HTTP {exams_status}). Please try again.",
        )
    return _prepare_exams(exams), "ok", None


def landing_page(request):
    access_token, profile, response = _require_student(request)
    if response:
        return response

    exams, state, message = _load_exams(access_token)
    if state == "unauthorized":
        request.session.flush()
        return redirect("student:login_page")

    return render(
        request,
        "student/landing.html",
        {
            "profile": profile,
            "exams": exams or [],
            "exams_pending_filter": state == "pending",
            "exams_error": message if state == "error" else None,
            # Developer-only hint on the pending state; never shown when DEBUG is off.
            "show_dev_hint": settings.DEBUG,
        },
    )


def settings_page(request):
    access_token, profile, response = _require_student(request)
    if response:
        return response
    return render(request, "student/settings.html", {"profile": profile})


def change_password_page(request):
    access_token, profile, response = _require_student(request)
    if response:
        return response

    password_error = None
    password_success = None
    if request.method == "POST":
        current_password = request.POST.get("current_password", "")
        new_password = request.POST.get("new_password", "")
        confirm_password = request.POST.get("confirm_password", "")

        if not current_password or not new_password or not confirm_password:
            password_error = "Please complete all password fields."
        elif new_password != confirm_password:
            password_error = "New password and confirmation do not match."
        elif len(new_password) < 8:
            password_error = "Your new password must be at least 8 characters."
        elif new_password == current_password:
            password_error = "Your new password must differ from your current password."
        else:
            try:
                status_code, data = change_student_password(
                    access_token, current_password, new_password
                )
            except GatewayError as exc:
                password_error = str(exc)
            else:
                if status_code == 401:
                    request.session.flush()
                    return render(
                        request,
                        "student/login.html",
                        {"error": "Your session expired. Please sign in again."},
                    )

                if status_code == 200:
                    new_access_token = (data or {}).get("accessToken")
                    new_refresh_token = (data or {}).get("refreshToken")
                    if not (
                        isinstance(new_access_token, str)
                        and new_access_token
                        and isinstance(new_refresh_token, str)
                        and new_refresh_token
                    ):
                        request.session.flush()
                        return render(
                            request,
                            "student/login.html",
                            {
                                "error": (
                                    "Your password was changed, but a new session "
                                    "could not be started. Please sign in again."
                                )
                            },
                        )

                    request.session["access_token"] = new_access_token
                    request.session["refresh_token"] = new_refresh_token
                    password_success = "Your password has been changed."
                else:
                    password_error = (
                        (data or {}).get("error")
                        or (data or {}).get("detail")
                        or f"Could not change your password (HTTP {status_code})."
                    )

    return render(
        request,
        "student/change_password.html",
        {
            "profile": profile,
            "password_error": password_error,
            "password_success": password_success,
        },
    )


def _find_exam(request, access_token, profile, exam_id):
    """Find one exam inside the list the Exam Service returned for this student.

    There is no documented single-exam endpoint, so details come from that same
    list. An exam that is not in it is a 404, which also stops students from
    opening an exam by typing its ID.
    Returns (exam, None) or (None, response).
    """
    exams, state, message = _load_exams(access_token)
    if state == "unauthorized":
        request.session.flush()
        return None, redirect("student:login_page")
    if state == "pending":
        return None, redirect("student:landing_page")
    if state == "error":
        return None, render(
            request,
            "student/landing.html",
            {"profile": profile, "exams": [], "exams_error": message},
        )
    exam = next((e for e in exams if e["exam_id"] == exam_id), None)
    if exam is None:
        raise Http404("Examination not found.")
    return exam, None


def _start_block_reason(exam):
    if exam["availability"] == "upcoming":
        return "This examination is not open yet."
    if exam["availability"] == "closed":
        return "This examination has closed."
    if exam["availability"] != "open":
        return "This examination's availability could not be determined."
    if not settings.EXAM_START_ENABLED:
        return "Starting examinations is not available yet."
    return None


def _render_detail(request, profile, exam, action_error=None, resume_url=None):
    return render(
        request,
        "student/exam_detail.html",
        {
            "profile": profile,
            "exam": exam,
            "start_block_reason": _start_block_reason(exam),
            "action_error": action_error,
            "resume_url": resume_url,
        },
    )


_logger = logging.getLogger(__name__)
_CHOICE_TYPES = ("MULTIPLE_CHOICE", "TRUE_FALSE")


def _map_questions(raw: list) -> list[dict]:
    """Map the Exam Service questions to the shape question_block.html expects:
    {id, number, text, type, choices: [{id, text}]}.

    Only the fields you listed are read (questionId, orderNumber, questionText,
    questionType, choiceId, choiceText); anything else (e.g. isCorrect) is
    dropped on purpose. Choices are read from the `choices` key, the name used
    by the documented POST payload. A response that does not fit raises
    ValueError instead of rendering a half-empty exam.
    """
    questions = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("question is not an object")
        qid, text, qtype = item.get("questionId"), item.get("questionText"), item.get("questionType")
        number = item.get("orderNumber")
        if not all(isinstance(v, str) and v for v in (qid, text, qtype)):
            raise ValueError("missing questionId, questionText or questionType")
        if isinstance(number, bool) or not isinstance(number, int):
            raise ValueError(f"question {qid} has no integer orderNumber")

        choices = []
        if qtype in _CHOICE_TYPES:
            raw_choices = item.get("choices")
            if not isinstance(raw_choices, list) or not raw_choices:
                raise ValueError(f"question {qid} has no choices list")
            for choice in raw_choices:
                if (
                    not isinstance(choice, dict)
                    or not isinstance(choice.get("choiceId"), str)
                    or not isinstance(choice.get("choiceText"), str)
                ):
                    raise ValueError(f"question {qid} has a choice without choiceId/choiceText")
                choices.append({"id": choice["choiceId"], "text": choice["choiceText"]})

        questions.append({"id": qid, "number": number, "text": text, "type": qtype, "choices": choices})

    questions.sort(key=lambda q: q["number"])
    return questions

def _load_questions(access_token, exam_id):
    try:
        status_code, data = get_exam_questions(
            access_token, exam_id
        )
    except GatewayError as exc:
        return None, str(exc)

    if status_code != 200 or not isinstance(data, dict):
        return None, f"Could not load questions (HTTP {status_code})."

    if data.get("examId") != exam_id:
        return None, "The returned examination ID does not match."

    raw_questions = data.get("questions")

    if not isinstance(raw_questions, list):
        return None, "Invalid questions response."

    try:
        return _map_questions(raw_questions), None
    except ValueError as exc:
        _logger.warning("Invalid questions for %s: %s", exam_id, exc)
        return None, "The examination questions could not be read."


def exam_detail(request, exam_id):
    access_token, profile, response = _require_student(request)
    if response:
        return response
    exam, response = _find_exam(request, access_token, profile, exam_id)
    if response:
        return response
    return _render_detail(request, profile, exam)


@require_POST
def start_exam(request, exam_id):
    access_token, profile, response = _require_student(request)
    if response:
        return response
    exam, response = _find_exam(request, access_token, profile, exam_id)
    if response:
        return response

    reason = _start_block_reason(exam)
    if reason:
        return _render_detail(request, profile, exam, action_error=reason)

    student_id = profile.get("userId")
    if not student_id:
        return _render_detail(
            request, profile, exam, action_error="Your student ID could not be determined."
        )
        
    status_code, attempt = start_exam_session(access_token, exam["exam_id"])

    try:
        status_code, attempt = start_exam_session(access_token, exam["exam_id"])
    except GatewayError as exc:
        return _render_detail(request, profile, exam, action_error=str(exc))

    attempt_id = (attempt or {}).get("attemptId")

    if (
        status_code not in (200, 201)
        or not isinstance(attempt_id, str)
        or not _SAFE_ID.match(attempt_id)
    ):
        error_detail = (
            (attempt or {}).get("message")
            or (attempt or {}).get("detail")
            or (attempt or {}).get("error")
            or (attempt or {}).get("details")
        )

        _logger.warning(
            "Start examination failed: exam_id=%s status=%s response=%s",
            exam["exam_id"],
            status_code,
            attempt,
        )

        message = f"The examination could not be started (HTTP {status_code})."

        if isinstance(error_detail, str) and error_detail:
            message += f" Reason: {error_detail}"

        return _render_detail(
            request,
            profile,
            exam,
            action_error=message,
        )

    time_remaining = attempt.get("timeRemaining")
    request.session["attempt"] = {
        "attempt_id": attempt_id,
        "exam_id": exam["exam_id"],
        "title": exam["title"],
        "duration": exam["duration"],
        # None when the API gave no usable timeRemaining: the page then says the
        # timer is unavailable instead of guessing one.
        "deadline": int(time.time()) + int(time_remaining)
        if isinstance(time_remaining, (int, float)) and time_remaining >= 0
        else None,
    }

    # The session now exists on the server, so keep `attempt` above even if the
    # questions fail: the student can still open it, and sees the error.
    questions, questions_error = _load_questions(access_token, exam["exam_id"])
    if questions_error:
        return _render_detail(
            request,
            profile,
            exam,
            action_error=f"Your examination has started, but it could not be opened. {questions_error}",
            resume_url=reverse("student:exam_session", args=[attempt_id]),
        )
    return redirect(
    "student:exam_session",
    attempt_id=attempt_id,
)


def exam_session(request, attempt_id):
    access_token, profile, response = _require_student(request)
    if response:
        return response

    attempt = request.session.get("attempt")
    if not attempt or attempt.get("attempt_id") != attempt_id:
        return redirect("student:landing_page")

    deadline = attempt.get("deadline")
    remaining = max(0, deadline - int(time.time())) if deadline is not None else None
    total = attempt["duration"] * 60 if isinstance(attempt.get("duration"), (int, float)) else None

    # Fetched here (not kept in the session): signed-cookie sessions hold ~4 KB,
    # which a real question list can exceed and silently log the student out.
    questions, questions_error = _load_questions(access_token, attempt["exam_id"])

    return render(
        request,
        "student/exam_session.html",
        {
            "profile": profile,
            "attempt": attempt,
            "remaining_seconds": remaining,
            "total_seconds": total,
            # Submit needs questions to have loaded (never submit a blank exam).
            "questions": questions or [],
            "questions_error": questions_error,
            "submit_enabled": SUBMIT_INTEGRATED and bool(questions),
        },
    )


def _clean_answers(raw) -> list[dict]:
    """Keep only what the Exam Service accepts: questionId plus a string
    selectedChoiceId and/or answerText. Empty answers are dropped."""
    if not isinstance(raw, list):
        raise ValueError("answers must be a list")
    cleaned = []
    for answer in raw:
        if not isinstance(answer, dict) or not isinstance(answer.get("questionId"), str):
            raise ValueError("each answer needs a string questionId")
        item = {"questionId": answer["questionId"]}
        for key in ("selectedChoiceId", "answerText"):
            value = answer.get(key)
            if value in (None, ""):
                continue
            if not isinstance(value, str):
                raise ValueError(f"{key} must be text")
            item[key] = value
        cleaned.append(item)
    return cleaned


def _submit_error_message(status_code, detail):
    if status_code in (502, 504):
        # The gateway gives up after 10 s, but the Exam Service may still have
        # saved the submission. A retry then answers "already submitted".
        return (
            "We could not confirm your submission because the server took too long. "
            "Please press submit again; if it was already received you will be "
            "taken to the confirmation page."
        )
    return detail or f"Your examination could not be submitted (HTTP {status_code})."


@require_POST
def submit_exam(request, attempt_id):
    """Submit the student's answers. Called by the page's JavaScript and answers
    with JSON, so the page (and the typed answers) stay put when it fails."""
    access_token, profile, response = _require_student(request)
    if response:
        return response

    attempt = request.session.get("attempt")
    if not attempt or attempt.get("attempt_id") != attempt_id:
        return JsonResponse(
            {"ok": False, "error": "This examination session is no longer active."},
            status=409,
        )

    try:
        answers = _clean_answers(json.loads(request.body or b"{}").get("answers", []))
    except (ValueError, AttributeError):
        return JsonResponse({"ok": False, "error": "Your answers could not be read."}, status=400)

    try:
        status_code, body = submit_exam_session(access_token, attempt_id, answers)
    except GatewayError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=502)

    detail = (body or {}).get("error") or ""
    # The service says 409 "...already submitted" when an earlier submit got through.
    already_submitted = status_code == 409 and "already submitted" in detail.lower()
    if (status_code == 200 and (body or {}).get("status") == "SUBMITTED") or already_submitted:
        submitted = request.session.get("submitted_attempts", [])
        if attempt_id not in submitted:
            request.session["submitted_attempts"] = [*submitted, attempt_id]
        request.session.pop("attempt", None)
        return JsonResponse(
            {"ok": True, "redirect": reverse("student:exam_submitted", args=[attempt_id])}
        )

    return JsonResponse(
        {"ok": False, "error": _submit_error_message(status_code, detail)},
        status=status_code if 400 <= status_code < 600 else 502,
    )


def exam_submitted(request, attempt_id):
    """Confirmation page. Only reachable after a submit view has recorded a
    successful API response for this attempt; typing the URL shows nothing."""
    access_token, profile, response = _require_student(request)
    if response:
        return response

    if attempt_id not in request.session.get("submitted_attempts", []):
        return redirect("student:landing_page")

    return render(request, "student/submitted.html", {"profile": profile})


def _prepare_exams(raw_exams: list) -> list[dict]:
    """Shape API records for display. Display-only: this never decides who an
    exam is assigned to, and skips records that are not usable objects."""
    now = timezone.now()
    prepared = []
    for item in raw_exams:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("examId"), str)
            or not _SAFE_ID.match(item["examId"])
        ):
            continue
        # The Exam Service reports this student's own attempt on every exam
        # (attemptStatus: null, IN_PROGRESS, PAUSED or SUBMITTED). A submitted
        # exam is finished, so it is not listed, opened or started again.
        if item.get("attemptStatus") == "SUBMITTED":
            continue
        start = parse_datetime(item.get("startTime") or "")
        end = parse_datetime(item.get("endTime") or "")
        if start and now < start:
            availability = "upcoming"
        elif end and now > end:
            availability = "closed"
        elif start or end:
            availability = "open"
        else:
            availability = "unknown"
        prepared.append(
            {
                "exam_id": item["examId"],
                "title": item.get("title") or "Untitled examination",
                "duration": item.get("duration"),
                "start": start,
                "end": end,
                "availability": availability,
                # Only present if the API returns them (they exist on the create
                # payload; the list response in the docs does not include them).
                "description": item.get("description") or "",
                "instruction": item.get("instruction") or "",
            }
        )
    # Open first, then upcoming, then anything undetermined, then closed;
    # earliest start first inside each group.
    rank = {"open": 0, "upcoming": 1, "unknown": 2, "closed": 3}
    prepared.sort(
        key=lambda e: (
            rank[e["availability"]],
            e["start"] is None,
            e["start"].timestamp() if e["start"] else 0,
        )
    )
    return prepared

def _fmt_result(r: dict) -> dict:
    return {
        "result_id": r.get("result_id"),
        "attempt_id": r.get("attempt_id"),
        "exam_id": r.get("exam_id"),
        "score": r.get("score"),
        "total": r.get("total_points_possible"),
        "percentage": r.get("percentage"),
        "status": r.get("status"),
        "seconds": r.get("time_accumulated_seconds"),
        "submitted_at": parse_datetime(r.get("submitted_at") or ""),
    }


def _exam_titles(access_token) -> dict:
    """Results Service sends exam_title = null, so look titles up from the exam list."""
    try:
        status_code, exams = list_exams(access_token)
    except GatewayError:
        return {}
    if status_code != 200 or not exams:
        return {}
    return {
        e["examId"]: e.get("title")
        for e in exams
        if isinstance(e, dict) and isinstance(e.get("examId"), str)
    }


def results_page(request):
    access_token, profile, response = _require_student(request)
    if response:
        return response

    results, error = [], None
    student_id = profile.get("userId")
    if not student_id:
        error = "Your student ID could not be determined."
    else:
        try:
            status_code, data = get_student_results(access_token, student_id)
            if status_code != 200 or not isinstance(data, dict):
                error = f"Could not load your results (HTTP {status_code}). Please try again."
            else:
                titles = _exam_titles(access_token)
                for r in data.get("results", []):
                    if not isinstance(r, dict) or not isinstance(r.get("attempt_id"), str):
                        continue
                    if not _SAFE_ID.match(r["attempt_id"]):
                        continue
                    row = _fmt_result(r)
                    row["title"] = titles.get(row["exam_id"]) or "Examination"
                    results.append(row)
        except GatewayError as exc:
            error = str(exc)

    return render(
        request,
        "student/results.html",
        {"profile": profile, "results": results, "results_error": error},
    )


def result_detail(request, attempt_id):
    access_token, profile, response = _require_student(request)
    if response:
        return response
    if not _SAFE_ID.match(attempt_id):
        raise Http404("Result not found.")

    try:
        status_code, data = get_attempt_result(access_token, attempt_id)
    except GatewayError as exc:
        return render(
            request,
            "student/result_detail.html",
            {"profile": profile, "result_error": str(exc)},
        )

    if status_code in (403, 404):
        raise Http404("Result not found.")
    if status_code != 200 or not isinstance(data, dict):
        return render(
            request,
            "student/result_detail.html",
            {
                "profile": profile,
                "result_error": f"Could not load this result (HTTP {status_code}).",
            },
        )

    result = _fmt_result(data)
    result["title"] = _exam_titles(access_token).get(result["exam_id"]) or "Examination"
    result["passing_score"] = data.get("passing_score")
    breakdown = [b for b in data.get("breakdown", []) if isinstance(b, dict)]
    return render(
        request,
        "student/result_detail.html",
        {"profile": profile, "result": result, "breakdown": breakdown},
    )

@require_POST
def logout_view(request):
    access_token = request.session.get("access_token")
    refresh_token = request.session.get("refresh_token")

    if access_token:
        revoked = logout_session(access_token, refresh_token)

        # Access token may have expired; refresh once so the refresh token
        # still gets revoked server-side.
        if not revoked and refresh_token:
            refreshed = refresh_access_token(refresh_token)
            if refreshed and refreshed.get("accessToken"):
                logout_session(refreshed["accessToken"], refresh_token)

    # Always clear the local session, even if the gateway call failed.
    request.session.flush()
    return redirect("student:login_page")