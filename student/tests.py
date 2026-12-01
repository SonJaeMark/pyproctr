from django.test import TestCase
from django.urls import reverse


class HealthCheckTests(TestCase):
    def test_health_check_returns_ok(self):
        response = self.client.get(reverse("student:health"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_health_check_accepts_path_without_trailing_slash(self):
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})


from unittest.mock import patch

from django.conf import settings
from django.test import override_settings

from student.gateway_client import GatewayError

STUDENT = {
    "userId": "usr_8f92a1b4",
    "email": "student@example.com",
    "fullName": "Jane Doe",
    "role": "STUDENT",
}
EXAMS = [
    {
        "examId": "exm_a",
        "title": "Midterm A",
        "duration": 60,
        "startTime": "2020-01-01T00:00:00Z",
        "endTime": "2099-01-01T00:00:00Z",
    },
    {
        "examId": "exm_b",
        "title": "Midterm B",
        "duration": 30,
        "startTime": "2098-01-01T00:00:00Z",
        "endTime": "2099-01-01T00:00:00Z",
    },
]


class LandingPageTests(TestCase):
    def _login_session(self):
        session = self.client.session
        session["access_token"] = "tok"
        session["refresh_token"] = "ref"
        session.save()
        # signed_cookies backend: the cookie value IS the session data
        self.client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key

    def test_redirects_to_login_without_session(self):
        response = self.client.get(reverse("student:landing_page"))
        self.assertRedirects(
            response, reverse("student:login_page"), fetch_redirect_response=False
        )

    @override_settings(EXAM_LIST_IS_SERVER_FILTERED=False)
    @patch("student.views.list_exams")
    @patch("student.views.get_current_user", return_value=(200, STUDENT))
    def test_list_is_not_fetched_or_shown_until_filtering_confirmed(
        self, _me, mock_list
    ):
        self._login_session()
        response = self.client.get(reverse("student:landing_page"))

        self.assertEqual(response.status_code, 200)
        mock_list.assert_not_called()
        self.assertContains(response, "once the Exam Service")
        self.assertNotContains(response, "No assigned examinations available.")

    @override_settings(EXAM_LIST_IS_SERVER_FILTERED=True)
    @patch("student.views.list_exams", return_value=(200, EXAMS))
    @patch("student.views.get_current_user", return_value=(200, STUDENT))
    def test_shows_exams_returned_for_the_student(self, _me, mock_list):
        self._login_session()
        response = self.client.get(reverse("student:landing_page"))

        mock_list.assert_called_once_with("tok")
        self.assertContains(response, "Midterm A")
        self.assertContains(response, "Midterm B")
        self.assertContains(response, "Open")
        self.assertContains(response, "Not yet open")

    @override_settings(EXAM_LIST_IS_SERVER_FILTERED=True)
    @patch("student.views.list_exams", return_value=(200, []))
    @patch("student.views.get_current_user", return_value=(200, STUDENT))
    def test_empty_list_shows_required_message(self, _me, _list):
        self._login_session()
        response = self.client.get(reverse("student:landing_page"))
        self.assertContains(response, "No assigned examinations available.")

    @override_settings(EXAM_LIST_IS_SERVER_FILTERED=True)
    @patch("student.views.list_exams", return_value=(200, [{"title": "no id"}, "junk"]))
    @patch("student.views.get_current_user", return_value=(200, STUDENT))
    def test_malformed_records_are_skipped(self, _me, _list):
        self._login_session()
        response = self.client.get(reverse("student:landing_page"))
        self.assertNotContains(response, "no id")
        self.assertContains(response, "No assigned examinations available.")

    @override_settings(EXAM_LIST_IS_SERVER_FILTERED=True)
    @patch("student.views.list_exams")
    @patch(
        "student.views.get_current_user",
        return_value=(200, {**STUDENT, "role": "INSTRUCTOR"}),
    )
    def test_non_student_role_is_rejected(self, _me, mock_list):
        self._login_session()
        response = self.client.get(reverse("student:landing_page"))
        mock_list.assert_not_called()
        self.assertContains(response, "student accounts only")

    @override_settings(EXAM_LIST_IS_SERVER_FILTERED=True)
    @patch("student.views.list_exams", side_effect=GatewayError("boom"))
    @patch("student.views.get_current_user", return_value=(200, STUDENT))
    def test_gateway_error_is_shown(self, _me, _list):
        self._login_session()
        response = self.client.get(reverse("student:landing_page"))
        self.assertContains(response, "boom")
        self.assertNotContains(response, "No assigned examinations available.")

    @override_settings(EXAM_LIST_IS_SERVER_FILTERED=True)
    @patch("student.views.list_exams", return_value=(500, None))
    @patch("student.views.get_current_user", return_value=(200, STUDENT))
    def test_non_200_list_response_is_an_error_not_an_empty_list(self, _me, _list):
        self._login_session()
        response = self.client.get(reverse("student:landing_page"))
        self.assertContains(response, "HTTP 500")
        self.assertNotContains(response, "No assigned examinations available.")


class ListExamsClientTests(TestCase):
    def _resp(self, status, body):
        import json as _json

        from requests import Response

        r = Response()
        r.status_code = status
        r._content = _json.dumps(body).encode()
        return r

    @patch("student.gateway_client.requests.get")
    def test_returns_list_and_sends_bearer_token(self, mock_get):
        from student.gateway_client import list_exams

        mock_get.return_value = self._resp(200, EXAMS)
        status, exams = list_exams("tok")

        self.assertEqual((status, exams), (200, EXAMS))
        args, kwargs = mock_get.call_args
        self.assertTrue(args[0].endswith("/api/v1/exam"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok")

    @patch("student.gateway_client.requests.get")
    def test_rejects_non_list_body(self, mock_get):
        from student.gateway_client import list_exams

        mock_get.return_value = self._resp(200, {"error": "x"})
        with self.assertRaises(GatewayError):
            list_exams("tok")
