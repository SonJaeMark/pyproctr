import gzip
import json
from urllib.parse import quote

import requests
from django.conf import settings


class GatewayError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


def _gateway_url(path: str) -> str:
    base = settings.API_GATEWAY_URL.rstrip("/")
    clean_path = path if path.startswith("/") else f"/{path}"
    return f"{base}{clean_path}"


def _parse_json_safe(resp: requests.Response, expect: type = dict):
    raw = resp.content
    if not raw or not raw.strip():
        raise GatewayError(
            f"Gateway returned an empty response (HTTP {resp.status_code}). Please try again.",
            status_code=resp.status_code or 502,
        )

    # Body is still gzipped after requests' own decoding (double compression)
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except OSError as exc:
            raise GatewayError(
                "Gateway returned a corrupt compressed response.",
                status_code=resp.status_code or 502,
            ) from exc

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        content_type = resp.headers.get("Content-Type", "unknown")
        content_encoding = resp.headers.get("Content-Encoding", "none")
        raise GatewayError(
            f"Gateway returned non-JSON payload (HTTP {resp.status_code}, {len(raw)} bytes, "
            f"Content-Type: {content_type}, Content-Encoding: {content_encoding}).",
            status_code=resp.status_code or 502,
        ) from exc

    if not isinstance(data, expect):
        raise GatewayError(
            "Unexpected response format from the gateway.",
            status_code=502,
        )
    return data


def login_student(email: str, password: str) -> dict:
    try:
        resp = requests.post(
            _gateway_url("/api/v1/auth/login"),
            json={"email": email, "password": password},
            headers={"Accept": "application/json"},
            timeout=settings.API_GATEWAY_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise GatewayError(
            "Unable to reach the authentication gateway. Please try again."
        ) from exc

    if resp.status_code == 429:
        raise GatewayError(
            "Too many login attempts. Please wait a moment and try again.",
            status_code=429,
        )

    if resp.status_code in (400, 401):
        detail = ""
        if resp.content and resp.content.strip():
            try:
                parsed = json.loads(resp.content.decode("utf-8"))
                if isinstance(parsed, dict):
                    detail = parsed.get("message") or parsed.get("detail") or ""
            except (UnicodeDecodeError, ValueError):
                detail = ""
        raise GatewayError(
            detail or "Invalid student email or password.",
            status_code=resp.status_code,
        )

    if not resp.ok:
        raise GatewayError(
            f"Authentication gateway error (HTTP {resp.status_code}).",
            status_code=resp.status_code,
        )

    return _parse_json_safe(resp)


def get_current_user(access_token: str) -> tuple[int, dict | None]:
    try:
        resp = requests.get(
            _gateway_url("/api/v1/auth/me"),
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
            timeout=settings.API_GATEWAY_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise GatewayError("Unable to load student profile from gateway.") from exc

    if resp.status_code == 200:
        return 200, _parse_json_safe(resp)
    return resp.status_code, None


def refresh_access_token(refresh_token: str) -> dict | None:
    try:
        resp = requests.post(
            _gateway_url("/api/v1/auth/refresh"),
            json={"refreshToken": refresh_token},
            headers={"Accept": "application/json"},
            timeout=settings.API_GATEWAY_TIMEOUT,
        )
    except requests.RequestException:
        return None

    if resp.status_code == 200:
        try:
            return _parse_json_safe(resp)
        except GatewayError:
            return None
    return None

def logout_session(access_token: str, refresh_token: str | None) -> bool:
    """Best-effort revoke of the refresh token via the gateway. Returns True on 204."""
    try:
        resp = requests.post(
            _gateway_url("/api/v1/auth/logout"),
            json={"refreshToken": refresh_token or ""},
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
            timeout=settings.API_GATEWAY_TIMEOUT,
        )
    except requests.RequestException:
        return False
    return resp.status_code == 204


def list_exams(access_token: str) -> tuple[int, list | None]:
    """GET /api/v1/exam with the student's own bearer token.

    Documented response: a JSON array of
    {examId, title, duration, startTime, endTime}.

    NOTE: the API contract does not say the list is filtered to the caller's
    assignments. The view must not treat this as "assigned exams" until the
    Exam Service team confirms that (see EXAM_LIST_IS_SERVER_FILTERED).
    """
    try:
        resp = requests.get(
            _gateway_url("/api/v1/exam"),
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
            timeout=settings.API_GATEWAY_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise GatewayError("Unable to load examinations from the gateway.") from exc

    if resp.status_code == 200:
        return 200, _parse_json_safe(resp, expect=list)
    return resp.status_code, None


def start_exam_session(
    access_token: str, exam_id: str, student_id: str
) -> tuple[int, dict | None]:
    """POST /api/v1/exam/{examId}/sessions/start  (body: {"studentId": ...}).

    Follows the documented contract. Currently returns 404 "Exam not found" in
    Postman, so the view keeps this behind EXAM_START_ENABLED until the Exam
    Service team explains why.
    """
    try:
        resp = requests.post(
            _gateway_url(f"/api/v1/exam/{quote(exam_id, safe='')}/sessions/start"),
            json={"studentId": student_id},
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
            timeout=settings.API_GATEWAY_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise GatewayError("Unable to reach the examination service.") from exc

    if resp.status_code in (200, 201):
        return resp.status_code, _parse_json_safe(resp)
    return resp.status_code, None


def get_exam_questions(access_token: str, exam_id: str) -> tuple[int, list | None]:
    """GET /api/v1/exam/{examId}/questions with the student's bearer token.

    Only the POST on this path is in the API docs, so the GET response shape is
    not documented. The caller validates it and reports anything unexpected.
    """
    try:
        resp = requests.get(
            _gateway_url(f"/api/v1/exam/{quote(exam_id, safe='')}/questions"),
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
            timeout=settings.API_GATEWAY_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise GatewayError("Unable to load the examination questions from the gateway.") from exc

    if resp.status_code == 200:
        return 200, _parse_json_safe(resp, expect=list)
    return resp.status_code, None
