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
        self.assertContains(response, "Your examinations will appear here.")
        self.assertNotContains(response, "Exam Service")  # no internals for students
        self.assertNotContains(response, "No assigned examinations available.")

    @override_settings(EXAM_LIST_IS_SERVER_FILTERED=False, DEBUG=True)
    @patch("student.views.get_current_user", return_value=(200, STUDENT))
    def test_dev_hint_only_shown_when_debug_is_on(self, _me):
        self._login_session()
        response = self.client.get(reverse("student:landing_page"))
        self.assertContains(response, "EXAM_LIST_IS_SERVER_FILTERED=1")

    @override_settings(EXAM_LIST_IS_SERVER_FILTERED=True)
    @patch("student.views.list_exams", return_value=(200, EXAMS))
    @patch("student.views.get_current_user", return_value=(200, STUDENT))
    def test_shows_exams_returned_for_the_student(self, _me, mock_list):
        self._login_session()
        response = self.client.get(reverse("student:landing_page"))

        mock_list.assert_called_once_with("tok")
        self.assertContains(response, "Welcome back, Jane Doe!")
        self.assertContains(response, "My Assigned Examinations")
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
        self.assertContains(
            response, "You currently have no examinations assigned to your account."
        )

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


from django.template.loader import render_to_string

OPEN_EXAM = {
    "examId": "exm_open",
    "title": "Open Exam",
    "duration": 60,
    "startTime": "2020-01-01T00:00:00Z",
    "endTime": "2099-01-01T00:00:00Z",
    "instruction": "Bring a calculator.",
}
FUTURE_EXAM = {**OPEN_EXAM, "examId": "exm_future", "title": "Future Exam",
               "startTime": "2098-01-01T00:00:00Z"}
PAST_EXAM = {**OPEN_EXAM, "examId": "exm_past", "title": "Past Exam",
             "endTime": "2021-01-01T00:00:00Z"}
ALL = [OPEN_EXAM, FUTURE_EXAM, PAST_EXAM]


class _LoggedIn:
    def _login_session(self, **extra):
        session = self.client.session
        session["access_token"] = "tok"
        session["refresh_token"] = "ref"
        for k, v in extra.items():
            session[k] = v
        session.save()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = session.session_key


@override_settings(EXAM_LIST_IS_SERVER_FILTERED=True, EXAM_START_ENABLED=False)
@patch("student.views.list_exams", return_value=(200, ALL))
@patch("student.views.get_current_user", return_value=(200, STUDENT))
class ExamDetailTests(_LoggedIn, TestCase):
    def test_requires_login(self, *_):
        r = self.client.get(reverse("student:exam_detail", args=["exm_open"]))
        self.assertRedirects(r, reverse("student:login_page"), fetch_redirect_response=False)

    def test_shows_details_and_optional_instruction(self, *_):
        self._login_session()
        r = self.client.get(reverse("student:exam_detail", args=["exm_open"]))
        self.assertContains(r, "Open Exam")
        self.assertContains(r, "60 minutes")
        self.assertContains(r, "Bring a calculator.")

    def test_no_invented_instruction_when_api_has_none(self, *_):
        self._login_session()
        r = self.client.get(reverse("student:exam_detail", args=["exm_future"]))
        # FUTURE_EXAM inherits an instruction; use one without it
        with patch("student.views.list_exams", return_value=(200, [
            {k: v for k, v in OPEN_EXAM.items() if k != "instruction"}])):
            r = self.client.get(reverse("student:exam_detail", args=["exm_open"]))
        self.assertNotContains(r, "Instructions</h2>")

    def test_exam_not_in_list_is_404(self, *_):
        self._login_session()
        r = self.client.get(reverse("student:exam_detail", args=["exm_other_student"]))
        self.assertEqual(r.status_code, 404)

    def test_start_is_disabled_while_start_not_enabled(self, *_):
        self._login_session()
        r = self.client.get(reverse("student:exam_detail", args=["exm_open"]))
        self.assertContains(r, "Starting examinations is not available yet.")
        self.assertNotContains(r, 'id="start-dialog"')

    @override_settings(EXAM_START_ENABLED=True)
    def test_start_dialog_present_for_open_exam_when_enabled(self, *_):
        self._login_session()
        r = self.client.get(reverse("student:exam_detail", args=["exm_open"]))
        self.assertContains(r, 'id="start-dialog"')

    @override_settings(EXAM_START_ENABLED=True)
    def test_upcoming_and_closed_cannot_be_started(self, *_):
        self._login_session()
        r = self.client.get(reverse("student:exam_detail", args=["exm_future"]))
        self.assertContains(r, "not open yet")
        r = self.client.get(reverse("student:exam_detail", args=["exm_past"]))
        self.assertContains(r, "has closed")

    @override_settings(EXAM_LIST_IS_SERVER_FILTERED=False)
    def test_redirects_to_landing_while_list_unverified(self, _me, mock_list):
        self._login_session()
        r = self.client.get(reverse("student:exam_detail", args=["exm_open"]))
        self.assertRedirects(r, reverse("student:landing_page"), fetch_redirect_response=False)
        mock_list.assert_not_called()


@override_settings(EXAM_LIST_IS_SERVER_FILTERED=True, EXAM_START_ENABLED=True)
@patch("student.views.list_exams", return_value=(200, ALL))
@patch("student.views.get_current_user", return_value=(200, STUDENT))
class StartExamTests(_LoggedIn, TestCase):
    URL = staticmethod(lambda eid: reverse("student:start_exam", args=[eid]))

    def test_get_not_allowed(self, *_):
        self._login_session()
        self.assertEqual(self.client.get(self.URL("exm_open")).status_code, 405)

    @patch("student.views.get_exam_questions", return_value=(200, []))
    @patch("student.views.start_exam_session")
    def test_success_stores_attempt_and_redirects(self, mock_start, *_):
        mock_start.return_value = (201, {"attemptId": "att_1", "timeRemaining": 3600})
        self._login_session()
        r = self.client.post(self.URL("exm_open"))
        self.assertRedirects(
            r, reverse("student:exam_session", args=["att_1"]), fetch_redirect_response=False
        )
        mock_start.assert_called_once_with("tok", "exm_open", "usr_8f92a1b4")
        self.assertEqual(self.client.session["attempt"]["attempt_id"], "att_1")

    @patch("student.views.start_exam_session", return_value=(404, None))
    def test_api_404_shows_error_and_no_attempt(self, _start, *_):
        self._login_session()
        r = self.client.post(self.URL("exm_open"))
        self.assertContains(r, "could not be started (HTTP 404)")
        self.assertNotIn("attempt", self.client.session)

    @patch("student.views.start_exam_session", return_value=(201, {"attemptId": "../x"}))
    def test_unsafe_attempt_id_is_rejected(self, _start, *_):
        self._login_session()
        r = self.client.post(self.URL("exm_open"))
        self.assertContains(r, "could not be started")

    @patch("student.views.start_exam_session")
    def test_closed_exam_does_not_call_api(self, mock_start, *_):
        self._login_session()
        r = self.client.post(self.URL("exm_past"))
        mock_start.assert_not_called()
        self.assertContains(r, "has closed")

    @patch("student.views.start_exam_session")
    def test_unlisted_exam_does_not_call_api(self, mock_start, *_):
        self._login_session()
        r = self.client.post(self.URL("exm_someone_elses"))
        self.assertEqual(r.status_code, 404)
        mock_start.assert_not_called()

    @override_settings(EXAM_START_ENABLED=False)
    @patch("student.views.start_exam_session")
    def test_flag_off_blocks_start(self, mock_start, *_):
        self._login_session()
        r = self.client.post(self.URL("exm_open"))
        mock_start.assert_not_called()
        self.assertContains(r, "not available yet")


@patch("student.views.get_exam_questions", return_value=(200, []))
@patch("student.views.get_current_user", return_value=(200, STUDENT))
class ExamSessionAndSubmittedTests(_LoggedIn, TestCase):
    ATTEMPT = {"attempt_id": "att_1", "exam_id": "exm_open", "title": "Open Exam",
               "duration": 60, "deadline": 4102444800}

    def test_session_requires_matching_attempt(self, *_):
        self._login_session()
        r = self.client.get(reverse("student:exam_session", args=["att_1"]))
        self.assertRedirects(r, reverse("student:landing_page"), fetch_redirect_response=False)
        self._login_session(attempt=self.ATTEMPT)
        r = self.client.get(reverse("student:exam_session", args=["att_other"]))
        self.assertRedirects(r, reverse("student:landing_page"), fetch_redirect_response=False)

    def test_session_page_is_honest_about_pending_integrations(self, *_):
        self._login_session(attempt=self.ATTEMPT)
        r = self.client.get(reverse("student:exam_session", args=["att_1"]))
        self.assertContains(r, "Open Exam")
        self.assertContains(r, 'role="timer"')
        self.assertContains(r, "questions are not available yet")
        self.assertContains(r, "Autosave is not connected yet")
        self.assertContains(r, "Submission is not available yet.")
        self.assertNotContains(r, "Examination Submitted")

    def test_session_without_deadline_says_timer_unavailable(self, *_):
        self._login_session(attempt={**self.ATTEMPT, "deadline": None})
        r = self.client.get(reverse("student:exam_session", args=["att_1"]))
        self.assertContains(r, "Timer unavailable")

    def test_submitted_page_not_reachable_without_recorded_success(self, *_):
        self._login_session(attempt=self.ATTEMPT)
        r = self.client.get(reverse("student:exam_submitted", args=["att_1"]))
        self.assertRedirects(r, reverse("student:landing_page"), fetch_redirect_response=False)

    def test_submitted_page_shows_after_recorded_success(self, *_):
        self._login_session(submitted_attempts=["att_1"])
        r = self.client.get(reverse("student:exam_submitted", args=["att_1"]))
        self.assertContains(r, "Examination Submitted Successfully")


class QuestionPartialTests(TestCase):
    """Renders the reusable block with a throwaway view-model (test data only)."""

    def _render(self, **q):
        base = {"id": "x1", "number": 1, "text": "T?", "choices": []}
        return render_to_string("student/question_block.html", {"question": {**base, **q}})

    def test_choice_types_use_radios(self):
        html = self._render(type="MULTIPLE_CHOICE", choices=[{"id": "a", "text": "A"}, {"id": "b", "text": "B"}])
        self.assertEqual(html.count('type="radio"'), 2)
        html = self._render(type="TRUE_FALSE", choices=[{"id": "t", "text": "True"}])
        self.assertIn('type="radio"', html)

    def test_identification_is_text_input_and_essay_is_textarea(self):
        self.assertIn('type="text"', self._render(type="IDENTIFICATION"))
        self.assertIn("<textarea", self._render(type="ESSAY"))

    def test_unknown_type_is_flagged_not_guessed(self):
        self.assertIn("not supported", self._render(type="SOMETHING_NEW"))

    def test_template_comment_does_not_leak_into_page(self):
        html = self._render(type="ESSAY")
        self.assertNotIn("{#", html)
        self.assertNotIn("Reusable question block", html)

    def test_question_text_is_escaped(self):
        self.assertIn("&lt;script&gt;", self._render(type="ESSAY", text="<script>"))


class ResultFormattingTests(TestCase):
    def test_result_scores_and_points_render_as_whole_numbers(self):
        results_html = render_to_string(
            "student/results.html",
            {
                "results": [
                    {
                        "attempt_id": "att_1",
                        "title": "Midterm",
                        "status": "PASSED",
                        "score": 7.6,
                        "total": 10.4,
                        "percentage": 75.5,
                    }
                ]
            },
        )
        self.assertIn("8 / 10", results_html)
        self.assertIn("76%", results_html)

        detail_html = render_to_string(
            "student/result_detail.html",
            {
                "result": {
                    "title": "Midterm",
                    "status": "PASSED",
                    "score": 7.6,
                    "total": 10.4,
                    "percentage": 75.5,
                    "passing_score": 5.5,
                },
                "breakdown": [
                    {
                        "order_number": 1,
                        "points_earned": 1.6,
                        "points_possible": 2.4,
                        "is_correct": False,
                        "feedback": "",
                    }
                ],
            },
        )
        self.assertIn("8 / 10", detail_html)
        self.assertIn("76%", detail_html)
        self.assertIn("6 pts", detail_html)
        self.assertIn("2 / 2", detail_html)


class StartClientTests(TestCase):
    @patch("student.gateway_client.requests.post")
    def test_posts_documented_body_to_quoted_path(self, mock_post):
        import json as _json
        from requests import Response
        from student.gateway_client import start_exam_session

        r = Response(); r.status_code = 201
        r._content = _json.dumps({"attemptId": "att_1"}).encode()
        mock_post.return_value = r
        status, body = start_exam_session("tok", "exm_1", "usr_1")

        self.assertEqual((status, body), (201, {"attemptId": "att_1"}))
        args, kwargs = mock_post.call_args
        self.assertTrue(args[0].endswith("/api/v1/exam/exm_1/sessions/start"))
        self.assertEqual(kwargs["json"], {"studentId": "usr_1"})
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok")

    @patch("student.gateway_client.requests.post")
    def test_non_success_returns_status_and_no_body(self, mock_post):
        from requests import Response
        from student.gateway_client import start_exam_session

        r = Response(); r.status_code = 404; r._content = b'{"error":"Exam not found"}'
        mock_post.return_value = r
        self.assertEqual(start_exam_session("tok", "exm_1", "usr_1"), (404, None))


class ExamOrderingTests(TestCase):
    def test_open_first_then_upcoming_then_closed(self):
        from student.views import _prepare_exams

        ordered = _prepare_exams([PAST_EXAM, FUTURE_EXAM, OPEN_EXAM])
        self.assertEqual([e["exam_id"] for e in ordered], ["exm_open", "exm_future", "exm_past"])

    def test_unsafe_exam_ids_are_skipped(self):
        from student.views import _prepare_exams

        self.assertEqual(_prepare_exams([{**OPEN_EXAM, "examId": "a/b"}, {**OPEN_EXAM, "examId": 5}]), [])


# ---------------------------------------------------------------------------
# Question retrieval (GET /api/v1/exam/{examId}/questions)
# ---------------------------------------------------------------------------
from student.views import _map_questions

# Shape = the fields named in the task, with choices under `choices`.
RAW_QUESTIONS = [
    {"questionId": "qst_2", "orderNumber": 2, "questionText": "Capital?", "questionType": "IDENTIFICATION"},
    {
        "questionId": "qst_1", "orderNumber": 1, "questionText": "Stateless?", "questionType": "MULTIPLE_CHOICE",
        "choices": [
            {"choiceId": "chc_a", "choiceText": "HTTP", "isCorrect": True},
            {"choiceId": "chc_b", "choiceText": "FTP", "isCorrect": False},
        ],
    },
]


class MapQuestionsTests(TestCase):
    def test_maps_named_fields_and_sorts_by_order_number(self):
        mapped = _map_questions(RAW_QUESTIONS)
        self.assertEqual([q["number"] for q in mapped], [1, 2])
        first = mapped[0]
        self.assertEqual(
            (first["id"], first["number"], first["text"], first["type"]),
            ("qst_1", 1, "Stateless?", "MULTIPLE_CHOICE"),
        )
        self.assertEqual(first["choices"], [{"id": "chc_a", "text": "HTTP"}, {"id": "chc_b", "text": "FTP"}])
        self.assertEqual(mapped[1]["choices"], [])

    def test_answer_key_is_never_passed_to_the_page(self):
        self.assertNotIn("isCorrect", str(_map_questions(RAW_QUESTIONS)))

    def test_bad_shapes_raise_instead_of_rendering_half_a_question(self):
        bad = [
            ["not an object"],
            [{**RAW_QUESTIONS[0], "questionId": None}],
            [{**RAW_QUESTIONS[0], "orderNumber": "1"}],
            [{**RAW_QUESTIONS[1], "choices": []}],
            [{**RAW_QUESTIONS[1], "choices": [{"choiceId": "x"}]}],
        ]
        for raw in bad:
            with self.assertRaises(ValueError, msg=raw):
                _map_questions(raw)


@override_settings(EXAM_LIST_IS_SERVER_FILTERED=True, EXAM_START_ENABLED=True)
@patch("student.views.list_exams", return_value=(200, ALL))
@patch("student.views.get_current_user", return_value=(200, STUDENT))
class StartExamQuestionsTests(_LoggedIn, TestCase):
    URL = staticmethod(lambda eid: reverse("student:start_exam", args=[eid]))
    STARTED = (201, {"attemptId": "att_1", "timeRemaining": 3600})

    @patch("student.views.get_exam_questions", return_value=(200, RAW_QUESTIONS))
    @patch("student.views.start_exam_session", return_value=STARTED)
    def test_questions_are_fetched_after_start_with_the_students_token(self, _start, mock_q, *_):
        self._login_session()
        r = self.client.post(self.URL("exm_open"))
        mock_q.assert_called_once_with("tok", "exm_open")
        self.assertRedirects(r, reverse("student:exam_session", args=["att_1"]), fetch_redirect_response=False)

    @patch("student.views.get_exam_questions")
    @patch("student.views.start_exam_session", return_value=(404, None))
    def test_questions_not_requested_when_start_fails(self, _start, mock_q, *_):
        self._login_session()
        self.client.post(self.URL("exm_open"))
        mock_q.assert_not_called()

    def _assert_visible_error_no_redirect(self, r):
        self.assertEqual(r.status_code, 200)  # rendered, not redirected
        self.assertContains(r, "could not be opened")
        self.assertContains(r, reverse("student:exam_session", args=["att_1"]))  # resume link
        self.assertEqual(self.client.session["attempt"]["attempt_id"], "att_1")

    @patch("student.views.get_exam_questions", return_value=(404, None))
    @patch("student.views.start_exam_session", return_value=STARTED)
    def test_http_error_is_shown(self, _start, _q, *_):
        self._login_session()
        r = self.client.post(self.URL("exm_open"))
        self._assert_visible_error_no_redirect(r)
        self.assertContains(r, "HTTP 404")

    @patch("student.views.get_exam_questions", side_effect=GatewayError("gateway down"))
    @patch("student.views.start_exam_session", return_value=STARTED)
    def test_gateway_error_is_shown(self, _start, _q, *_):
        self._login_session()
        r = self.client.post(self.URL("exm_open"))
        self._assert_visible_error_no_redirect(r)
        self.assertContains(r, "gateway down")

    @patch("student.views.get_exam_questions", return_value=(200, [{"questionId": "q"}]))
    @patch("student.views.start_exam_session", return_value=STARTED)
    def test_unexpected_format_is_shown(self, _start, _q, *_):
        self._login_session()
        r = self.client.post(self.URL("exm_open"))
        self._assert_visible_error_no_redirect(r)
        self.assertContains(r, "could not be read")


@patch("student.views.get_current_user", return_value=(200, STUDENT))
class SessionPageQuestionsTests(_LoggedIn, TestCase):
    ATTEMPT = {"attempt_id": "att_1", "exam_id": "exm_open", "title": "Open Exam",
               "duration": 60, "deadline": 4102444800}

    @patch("student.views.get_exam_questions", return_value=(200, RAW_QUESTIONS))
    def test_questions_render_in_order_with_choices_and_timer_kept(self, mock_q, _me):
        self._login_session(attempt=self.ATTEMPT)
        r = self.client.get(reverse("student:exam_session", args=["att_1"]))
        mock_q.assert_called_once_with("tok", "exm_open")
        html = r.content.decode()
        self.assertLess(html.index("Stateless?"), html.index("Capital?"))
        self.assertIn('value="chc_a"', html)
        self.assertIn('name="q_qst_2"', html)
        self.assertContains(r, 'role="timer"')
        self.assertNotContains(r, "isCorrect")
        self.assertNotContains(r, "questions are not available yet")

    @patch("student.views.get_exam_questions", return_value=(500, None))
    def test_question_error_is_shown_not_the_pending_message(self, _q, _me):
        self._login_session(attempt=self.ATTEMPT)
        r = self.client.get(reverse("student:exam_session", args=["att_1"]))
        self.assertContains(r, "HTTP 500")
        self.assertNotContains(r, "questions are not available yet")


class QuestionsClientTests(TestCase):
    def _resp(self, status, body):
        import json as _json
        from requests import Response
        r = Response(); r.status_code = status; r._content = _json.dumps(body).encode()
        return r

    @patch("student.gateway_client.requests.get")
    def test_gets_documented_path_with_bearer_token(self, mock_get):
        from student.gateway_client import get_exam_questions
        mock_get.return_value = self._resp(200, RAW_QUESTIONS)
        self.assertEqual(get_exam_questions("tok", "exm_e34f35"), (200, RAW_QUESTIONS))
        args, kwargs = mock_get.call_args
        self.assertTrue(args[0].endswith("/api/v1/exam/exm_e34f35/questions"))
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok")

    @patch("student.gateway_client.requests.get")
    def test_non_200_returns_status_and_object_body_is_rejected(self, mock_get):
        from student.gateway_client import get_exam_questions
        mock_get.return_value = self._resp(403, {"error": "no"})
        self.assertEqual(get_exam_questions("tok", "exm_1"), (403, None))
        mock_get.return_value = self._resp(200, {"questions": []})
        with self.assertRaises(GatewayError):
            get_exam_questions("tok", "exm_1")


# ---------------------------------------------------------------------------
# Submitted exams are hidden using the Exam Service's own `attemptStatus`
# ---------------------------------------------------------------------------
def _with_status(exam, status, attempt_id=None):
    return {**exam, "attemptStatus": status, "attemptId": attempt_id}


@override_settings(EXAM_LIST_IS_SERVER_FILTERED=True, EXAM_START_ENABLED=True)
@patch("student.views.get_current_user", return_value=(200, STUDENT))
class SubmittedExamFilterTests(_LoggedIn, TestCase):
    LIST = [
        _with_status({**OPEN_EXAM, "examId": "exm_done", "title": "Done Exam"}, "SUBMITTED", "att_1"),
        _with_status({**OPEN_EXAM, "examId": "exm_going", "title": "Going Exam"}, "IN_PROGRESS", "att_2"),
        _with_status({**OPEN_EXAM, "examId": "exm_paused", "title": "Paused Exam"}, "PAUSED", "att_3"),
        _with_status({**OPEN_EXAM, "examId": "exm_new", "title": "New Exam"}, None),
        {**OPEN_EXAM, "examId": "exm_nofield", "title": "No Field Exam"},  # service without attemptStatus
    ]

    def test_dashboard_hides_only_submitted_exams(self, _me):
        self._login_session()
        with patch("student.views.list_exams", return_value=(200, self.LIST)):
            r = self.client.get(reverse("student:landing_page"))
        self.assertNotContains(r, "Done Exam")
        for title in ("Going Exam", "Paused Exam", "New Exam", "No Field Exam"):
            self.assertContains(r, title)

    def test_hidden_on_every_reload_because_it_comes_from_the_api_not_the_session(self, _me):
        self._login_session()
        with patch("student.views.list_exams", return_value=(200, self.LIST)):
            for _ in range(2):
                self.assertNotContains(self.client.get(reverse("student:landing_page")), "Done Exam")
            self.client.cookies.clear()          # "log out"
            self._login_session()                # "log back in": brand-new session
            self.assertNotContains(self.client.get(reverse("student:landing_page")), "Done Exam")
            self.assertNotIn("submitted_attempts", self.client.session)

    def test_submitted_exam_cannot_be_opened_or_started_by_url(self, _me):
        self._login_session()
        with patch("student.views.list_exams", return_value=(200, self.LIST)), \
                patch("student.views.start_exam_session") as mock_start:
            self.assertEqual(self.client.get(reverse("student:exam_detail", args=["exm_done"])).status_code, 404)
            self.assertEqual(self.client.post(reverse("student:start_exam", args=["exm_done"])).status_code, 404)
        mock_start.assert_not_called()

    def test_all_submitted_shows_the_empty_state(self, _me):
        self._login_session()
        only_done = [_with_status(OPEN_EXAM, "SUBMITTED", "att_1")]
        with patch("student.views.list_exams", return_value=(200, only_done)):
            r = self.client.get(reverse("student:landing_page"))
        self.assertContains(r, "No assigned examinations available.")


# ---------------------------------------------------------------------------
# Submit (POST /api/v1/exams/sessions/{attemptId}/submit)
# ---------------------------------------------------------------------------
import json as _json

from student.views import _clean_answers

QUESTIONS_OBJ = {"examId": "exm_open", "questions": RAW_QUESTIONS}


class CleanAnswersTests(TestCase):
    def test_keeps_only_accepted_fields_and_drops_empty_answers(self):
        raw = [
            {"questionId": "q1", "selectedChoiceId": "c1", "isCorrect": True, "x": 1},
            {"questionId": "q2", "answerText": "Manila"},
            {"questionId": "q3", "selectedChoiceId": "", "answerText": None},
        ]
        self.assertEqual(
            _clean_answers(raw),
            [{"questionId": "q1", "selectedChoiceId": "c1"},
             {"questionId": "q2", "answerText": "Manila"},
             {"questionId": "q3"}],
        )

    def test_bad_input_raises(self):
        for raw in ("x", [1], [{"selectedChoiceId": "c"}], [{"questionId": 5}], [{"questionId": "q", "answerText": 7}]):
            with self.assertRaises(ValueError, msg=raw):
                _clean_answers(raw)


@patch("student.views.get_current_user", return_value=(200, STUDENT))
class SubmitExamTests(_LoggedIn, TestCase):
    ATTEMPT = {"attempt_id": "att_1", "exam_id": "exm_open", "title": "Open Exam",
               "duration": 60, "deadline": 4102444800}
    URL = staticmethod(lambda: reverse("student:submit_exam", args=["att_1"]))
    ANSWERS = [{"questionId": "qst_1", "selectedChoiceId": "chc_a"}, {"questionId": "qst_2", "answerText": "Manila"}]

    def _post(self, answers=None):
        return self.client.post(
            self.URL(), data=_json.dumps({"answers": self.ANSWERS if answers is None else answers}),
            content_type="application/json",
        )

    @patch("student.views.submit_exam_session")
    def test_success_forwards_answers_records_submission_and_redirects(self, mock_submit, _me):
        mock_submit.return_value = (200, {"attemptId": "att_1", "status": "SUBMITTED"})
        self._login_session(attempt=self.ATTEMPT)
        r = self._post()
        mock_submit.assert_called_once_with("tok", "att_1", self.ANSWERS)
        self.assertEqual(r.json(), {"ok": True, "redirect": reverse("student:exam_submitted", args=["att_1"])})
        self.assertIn("att_1", self.client.session["submitted_attempts"])
        self.assertNotIn("attempt", self.client.session)

    @patch("student.views.submit_exam_session", return_value=(409, {"error": "This exam was already submitted"}))
    def test_already_submitted_counts_as_submitted(self, _s, _me):
        self._login_session(attempt=self.ATTEMPT)
        self.assertTrue(self._post().json()["ok"])
        self.assertIn("att_1", self.client.session["submitted_attempts"])

    @patch("student.views.submit_exam_session", return_value=(409, {"error": "Session is PAUSED"}))
    def test_paused_is_an_error_not_a_submission(self, _s, _me):
        self._login_session(attempt=self.ATTEMPT)
        data = self._post().json()
        self.assertFalse(data["ok"])
        self.assertIn("PAUSED", data["error"])
        self.assertNotIn("submitted_attempts", self.client.session)
        self.assertIn("attempt", self.client.session)

    @patch("student.views.submit_exam_session", return_value=(504, {"error": "Upstream service 'exam' timed out"}))
    def test_gateway_timeout_asks_to_retry_and_does_not_confirm(self, _s, _me):
        self._login_session(attempt=self.ATTEMPT)
        data = self._post().json()
        self.assertFalse(data["ok"])
        self.assertIn("press submit again", data["error"])
        self.assertNotIn("submitted_attempts", self.client.session)

    @patch("student.views.submit_exam_session", return_value=(200, {"status": "IN_PROGRESS"}))
    def test_200_without_submitted_status_is_not_trusted(self, _s, _me):
        self._login_session(attempt=self.ATTEMPT)
        self.assertFalse(self._post().json()["ok"])

    @patch("student.views.submit_exam_session", side_effect=GatewayError("gateway down"))
    def test_gateway_error_is_reported(self, _s, _me):
        self._login_session(attempt=self.ATTEMPT)
        data = self._post().json()
        self.assertEqual((data["ok"], data["error"]), (False, "gateway down"))

    @patch("student.views.submit_exam_session")
    def test_wrong_or_missing_attempt_never_calls_the_api(self, mock_submit, _me):
        self._login_session()
        self.assertEqual(self._post().status_code, 409)
        self._login_session(attempt={**self.ATTEMPT, "attempt_id": "att_other"})
        self.assertEqual(self._post().status_code, 409)
        mock_submit.assert_not_called()

    @patch("student.views.submit_exam_session")
    def test_malformed_answers_never_call_the_api(self, mock_submit, _me):
        self._login_session(attempt=self.ATTEMPT)
        self.assertEqual(self._post(answers="nope").status_code, 400)
        r = self.client.post(self.URL(), data="not json", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        mock_submit.assert_not_called()

    def test_get_not_allowed_and_login_required(self, _me):
        self._login_session(attempt=self.ATTEMPT)
        self.assertEqual(self.client.get(self.URL()).status_code, 405)
        self.client.cookies.clear()
        r = self.client.post(self.URL(), data="{}", content_type="application/json")
        self.assertRedirects(r, reverse("student:login_page"), fetch_redirect_response=False)


@patch("student.views.get_current_user", return_value=(200, STUDENT))
class SessionSubmitWiringTests(_LoggedIn, TestCase):
    ATTEMPT = SubmitExamTests.ATTEMPT

    @patch("student.views.get_exam_questions", return_value=(200, QUESTIONS_OBJ))
    def test_submit_is_enabled_when_questions_loaded(self, _q, _me):
        self._login_session(attempt=self.ATTEMPT)
        r = self.client.get(reverse("student:exam_session", args=["att_1"]))
        self.assertContains(r, 'data-submit-url="/sessions/att_1/submit/"')
        html = r.content.decode()
        self.assertNotIn('id="open-submit" disabled', html)
        self.assertNotIn('id="confirm-submit" disabled', html)

    @patch("student.views.get_exam_questions", return_value=(500, None))
    def test_submit_stays_disabled_when_questions_did_not_load(self, _q, _me):
        self._login_session(attempt=self.ATTEMPT)
        r = self.client.get(reverse("student:exam_session", args=["att_1"]))
        self.assertContains(r, 'id="open-submit" disabled')


class SubmitClientTests(TestCase):
    def _resp(self, status, body):
        from requests import Response
        r = Response(); r.status_code = status; r._content = _json.dumps(body).encode()
        return r

    @patch("student.gateway_client.requests.post")
    def test_posts_documented_body_to_the_documented_path(self, mock_post):
        from student.gateway_client import submit_exam_session
        mock_post.return_value = self._resp(200, {"attemptId": "att_1", "status": "SUBMITTED"})
        answers = [{"questionId": "q1", "selectedChoiceId": "c1"}]
        self.assertEqual(submit_exam_session("tok", "att_1", answers)[0], 200)
        args, kwargs = mock_post.call_args
        self.assertTrue(args[0].endswith("/api/v1/exams/sessions/att_1/submit"))
        self.assertEqual(kwargs["json"], {"answers": answers})
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok")

    @patch("student.gateway_client.requests.post")
    def test_failure_returns_the_service_error(self, mock_post):
        from student.gateway_client import submit_exam_session
        mock_post.return_value = self._resp(409, {"error": "This exam was already submitted"})
        self.assertEqual(submit_exam_session("tok", "att_1", []), (409, {"error": "This exam was already submitted"}))


class ChangePasswordClientTests(TestCase):
    def _resp(self, status, body):
        from requests import Response

        response = Response()
        response.status_code = status
        response._content = _json.dumps(body).encode()
        return response

    @patch("student.gateway_client.requests.post")
    def test_posts_documented_payload_with_bearer_token(self, mock_post):
        from student.gateway_client import change_student_password

        tokens = {"accessToken": "new-access", "refreshToken": "new-refresh"}
        mock_post.return_value = self._resp(200, tokens)

        self.assertEqual(
            change_student_password("old-access", "old-pass", "new-pass-123"),
            (200, tokens),
        )
        args, kwargs = mock_post.call_args
        self.assertTrue(args[0].endswith("/api/v1/auth/change-password"))
        self.assertEqual(
            kwargs["json"],
            {"currentPassword": "old-pass", "newPassword": "new-pass-123"},
        )
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer old-access")

    @patch("student.gateway_client.requests.post")
    def test_returns_auth_service_errors_for_view_handling(self, mock_post):
        from student.gateway_client import change_student_password

        mock_post.return_value = self._resp(
            403, {"error": "Current password is incorrect"}
        )
        self.assertEqual(
            change_student_password("tok", "wrong", "new-pass-123"),
            (403, {"error": "Current password is incorrect"}),
        )


@patch("student.views.get_current_user", return_value=(200, STUDENT))
class ChangePasswordViewTests(_LoggedIn, TestCase):
    URL = staticmethod(lambda: reverse("student:settings"))
    CHANGE_PASSWORD_URL = staticmethod(lambda: reverse("student:change_password"))

    def _form(self):
        return {
            "current_password": "current-pass",
            "new_password": "new-pass-123",
            "confirm_password": "new-pass-123",
        }

    def test_settings_page_offers_change_password_option(self, _me):
        self._login_session()
        response = self.client.get(self.URL())

        self.assertContains(response, ">Settings</a>")
        self.assertContains(response, ">Change Password</h2>")
        self.assertContains(response, reverse("student:change_password"))

    def test_change_password_option_opens_form_with_toggles(self, _me):
        self._login_session()
        response = self.client.get(self.CHANGE_PASSWORD_URL())

        self.assertContains(response, "Current Password")
        self.assertContains(response, "New Password")
        self.assertContains(response, "Confirm New Password")
        self.assertContains(response, "data-password-toggle")

    @patch(
        "student.views.change_student_password",
        return_value=(
            200,
            {"accessToken": "new-access", "refreshToken": "new-refresh"},
        ),
    )
    def test_success_updates_both_session_tokens(self, mock_change, _me):
        self._login_session()
        response = self.client.post(self.CHANGE_PASSWORD_URL(), self._form())

        self.assertContains(response, "Your password has been changed.")
        mock_change.assert_called_once_with("tok", "current-pass", "new-pass-123")
        self.assertEqual(self.client.session["access_token"], "new-access")
        self.assertEqual(self.client.session["refresh_token"], "new-refresh")

    @patch("student.views.change_student_password")
    def test_mismatch_is_rejected_without_calling_auth_service(self, mock_change, _me):
        self._login_session()
        response = self.client.post(
            self.CHANGE_PASSWORD_URL(),
            {**self._form(), "confirm_password": "different-pass"},
        )

        self.assertContains(response, "New password and confirmation do not match.")
        mock_change.assert_not_called()
        self.assertEqual(self.client.session["access_token"], "tok")

    @patch("student.views.change_student_password")
    def test_short_or_unchanged_password_is_rejected(self, mock_change, _me):
        self._login_session()
        short_password = self.client.post(
            self.CHANGE_PASSWORD_URL(),
            {
                **self._form(),
                "new_password": "short",
                "confirm_password": "short",
            },
        )
        self.assertContains(short_password, "at least 8 characters")

        unchanged_password = self.client.post(
            self.CHANGE_PASSWORD_URL(),
            {
                "current_password": "same-password",
                "new_password": "same-password",
                "confirm_password": "same-password",
            },
        )
        self.assertContains(unchanged_password, "must differ from your current password")
        mock_change.assert_not_called()

    @patch(
        "student.views.change_student_password",
        return_value=(403, {"error": "Current password is incorrect"}),
    )
    def test_invalid_current_password_is_reported_without_rotating_tokens(
        self, _change, _me
    ):
        self._login_session()
        response = self.client.post(self.CHANGE_PASSWORD_URL(), self._form())

        self.assertContains(response, "Current password is incorrect")
        self.assertEqual(self.client.session["access_token"], "tok")
        self.assertEqual(self.client.session["refresh_token"], "ref")

    @patch(
        "student.views.change_student_password",
        return_value=(503, {"error": "Authentication service unavailable"}),
    )
    def test_auth_service_error_is_shown(self, _change, _me):
        self._login_session()
        response = self.client.post(self.CHANGE_PASSWORD_URL(), self._form())

        self.assertContains(response, "Authentication service unavailable")

    @patch("student.views.change_student_password", return_value=(401, None))
    def test_unauthorized_token_clears_session_and_requires_login(self, _change, _me):
        self._login_session()
        response = self.client.post(self.CHANGE_PASSWORD_URL(), self._form())

        self.assertContains(response, "Your session expired. Please sign in again.")
        self.assertNotIn("access_token", self.client.session)
