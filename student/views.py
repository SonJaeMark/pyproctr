from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST


from .gateway_client import (
    GatewayError,
    get_current_user,
    list_exams,
    login_student,
    logout_session,
    refresh_access_token,
)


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


def landing_page(request):
    access_token = request.session.get("access_token")
    refresh_token = request.session.get("refresh_token")

    if not access_token:
        return redirect("student:login_page")

    try:
        status_code, profile = get_current_user(access_token)

        if status_code == 401 and refresh_token:
            refreshed = refresh_access_token(refresh_token)
            if refreshed and refreshed.get("accessToken"):
                access_token = refreshed["accessToken"]
                request.session["access_token"] = access_token
                status_code, profile = get_current_user(access_token)
    except GatewayError as exc:
        return render(
            request,
            "student/landing.html",
            {"profile": None, "gateway_error": str(exc)},
        )

    if status_code != 200:
        request.session.flush()
        return redirect("student:login_page")

    # The portal is student-only. Anything else is rejected, not shown a list.
    if (profile or {}).get("role") != "STUDENT":
        request.session.flush()
        return render(
            request,
            "student/login.html",
            {"error": "This portal is for student accounts only."},
        )

    context = {
        "profile": profile,
        "exams": [],
        "exams_pending_filter": False,
        "exams_error": None,
    }

    # GET /api/v1/exam is not documented as filtered to the caller. Until the
    # Exam Service team confirms it, do not display (or fetch) the list: showing
    # every exam would break "only my assigned exams".
    if not settings.EXAM_LIST_IS_SERVER_FILTERED:
        context["exams_pending_filter"] = True
        return render(request, "student/landing.html", context)

    try:
        exams_status, exams = list_exams(access_token)
    except GatewayError as exc:
        context["exams_error"] = str(exc)
        return render(request, "student/landing.html", context)

    if exams_status == 401:
        request.session.flush()
        return redirect("student:login_page")
    if exams_status != 200 or exams is None:
        context["exams_error"] = (
            f"Could not load your examinations (HTTP {exams_status}). Please try again."
        )
        return render(request, "student/landing.html", context)

    context["exams"] = _prepare_exams(exams)
    return render(request, "student/landing.html", context)


def _prepare_exams(raw_exams: list) -> list[dict]:
    """Shape API records for display. Display-only: this never decides who an
    exam is assigned to, and skips records that are not usable objects."""
    now = timezone.now()
    prepared = []
    for item in raw_exams:
        if not isinstance(item, dict) or not item.get("examId"):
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
            }
        )
    prepared.sort(key=lambda e: (e["start"] is None, e["start"]))
    return prepared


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