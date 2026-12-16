#!/usr/bin/env python3
"""Inklur backend tests. backend folder me chalao: python test_run.py

Temporary database use hota hai. AI, Gmail aur browser calls fake hote hain,
isliye koi real email nahi jaata aur koi paid API call nahi hoti.
"""

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent
TEMP_DIR = tempfile.mkdtemp(prefix="inklur-test-")

# App import se pehle environment set karo
os.environ["INKLUR_DB_PATH"] = str(Path(TEMP_DIR) / "test_inklur.db")
os.environ["DOPILOT_DB_PATH"] = str(Path(TEMP_DIR) / "no_legacy.db")
os.environ["SECRET_KEY"] = "test-only-secret"
os.environ["GEMINI_API_KEY"] = ""
os.environ["OPENROUTER_API_KEY"] = ""

sys.path.insert(0, str(PROJECT_DIR))
import app as inklur  # noqa: E402
from automation_engine import (  # noqa: E402
    AutomationError,
    BrowserSession,
    BrowserSessionManager,
    BrowserSessionRuntime,
    _submitted_values_visible,
    classify_submission_evidence,
    discover_page_elements,
    resolve_semantic_locator,
    resolve_dom_locator_from_snapshot,
    validate_browser_actions,
)

PASSWORD = "safe-test-password-123"


class InklurApiTests(unittest.TestCase):
    def test_browser_session_manager_shutdown_clears_runtime(self):
        manager = BrowserSessionManager()
        runtime = mock.Mock()

        def execute_coroutine(coroutine, timeout=None):
            return asyncio.run(coroutine)

        runtime.run.side_effect = execute_coroutine
        manager._runtime = runtime

        session = BrowserSession("user-123")
        manager._sessions[session.session_id] = session

        manager.shutdown()

        runtime.run.assert_called_once()
        runtime.shutdown.assert_called_once()
        self.assertEqual(manager._sessions, {})
        self.assertIsNone(manager._runtime)
        self.assertFalse(session.started)
        self.assertIsNone(session.page)
        self.assertIsNone(session.context)
        self.assertIsNone(session.browser)
        self.assertIsNone(session.playwright)

    def test_browser_session_manager_starts_lazily(self):
        manager = BrowserSessionManager()
        self.assertIsNone(manager._runtime)
        self.assertEqual(manager._sessions, {})

    def test_browser_session_manager_rejects_invalid_limits(self):
        with self.assertRaises(AutomationError):
            BrowserSessionManager(max_sessions=0)
        with self.assertRaises(AutomationError):
            BrowserSessionManager(idle_timeout_seconds=0)

    def test_browser_session_manager_blocks_other_user(self):
        manager = BrowserSessionManager()
        session = BrowserSession("user-123")
        manager._sessions[session.session_id] = session

        operation_called = []

        with self.assertRaises(AutomationError):
            manager.run(
                session.session_id,
                "user-456",
                lambda current_session: operation_called.append(True),
            )

        self.assertEqual(operation_called, [])
        self.assertIsNone(manager._runtime)

    def test_browser_session_manager_enforces_session_capacity(self):
        manager = BrowserSessionManager(max_sessions=1)
        session = BrowserSession("user-123")
        manager._sessions[session.session_id] = session

        with self.assertRaises(AutomationError):
            manager.create_session("user-456")

        self.assertEqual(len(manager._sessions), 1)
        self.assertIsNone(manager._runtime)

    def test_browser_session_requires_owner(self):
        session = BrowserSession("user-123")
        self.assertTrue(session.assert_owner("user-123"))
        with self.assertRaises(AutomationError):
            session.assert_owner("user-456")

    def test_browser_session_rejects_empty_owner(self):
        with self.assertRaises(AutomationError):
            BrowserSession("")

    def test_browser_session_runtime_cancels_timed_out_operation(self):
        runtime = BrowserSessionRuntime()
        cancelled = __import__("threading").Event()

        async def long_operation():
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.set()

        try:
            with self.assertRaises(AutomationError):
                runtime.run(long_operation(), timeout=0.05)

            self.assertTrue(
                cancelled.wait(timeout=2),
                "Timed-out browser coroutine was not cancelled.",
            )
        finally:
            runtime.shutdown()

    def test_browser_session_runtime_reuses_its_event_loop(self):
        async def get_running_loop():
            return asyncio.get_running_loop()

        runtime = BrowserSessionRuntime()
        try:
            first_loop = runtime.run(get_running_loop())
            second_loop = runtime.run(get_running_loop())

            self.assertIs(first_loop, runtime._loop)
            self.assertIs(second_loop, first_loop)
        finally:
            runtime.shutdown()

        self.assertFalse(runtime._thread.is_alive())

    def test_submission_evidence_accepts_trusted_readback(self):
        evidence = {
            "readback_verified": True,
            "evidence_source": "official_api_readback",
        }
        self.assertEqual(classify_submission_evidence(evidence), "Verified")

    def test_submission_evidence_rejects_success_message_only(self):
        evidence = {
            "success_text_visible": True,
            "http_status": 200,
        }
        self.assertEqual(classify_submission_evidence(evidence), "Unverified")

    def test_submission_evidence_classifies_page_confirmation_separately(self):
        evidence = {
            "success_text_visible": True,
            "submitted_values_visible": True,
            "evidence_source": "page_success_text",
        }
        self.assertEqual(classify_submission_evidence(evidence), "PageConfirmed")
        self.assertNotEqual(classify_submission_evidence(evidence), "Verified")

    def test_submission_evidence_rejects_untrusted_readback_source(self):
        evidence = {
            "readback_verified": True,
            "evidence_source": "page_success_text",
        }
        self.assertEqual(classify_submission_evidence(evidence), "Unverified")

    def test_submission_evidence_detects_confirmed_failure(self):
        evidence = {"failure_confirmed": True}
        self.assertEqual(classify_submission_evidence(evidence), "Failed")

    def test_submission_evidence_defaults_to_unverified(self):
        self.assertEqual(classify_submission_evidence({}), "Unverified")
        self.assertEqual(classify_submission_evidence(None), "Unverified")

    def test_submission_verification_accepts_values_and_new_confirmation(self):
        before = "Form ready"
        after = "Inklur Test User inklur.test@example.com Mirzapur, Uttar Pradesh Thanks for submitting"
        self.assertTrue(_submitted_values_visible(
            before, after,
            ["Inklur Test User", "inklur.test@example.com", "Mirzapur, Uttar Pradesh"],
            "Thanks for submitting",
        ))

    def test_submission_verification_rejects_missing_value(self):
        before = "Form ready"
        after = "Inklur Test User inklur.test@example.com Thanks for submitting"
        self.assertFalse(_submitted_values_visible(
            before, after,
            ["Inklur Test User", "inklur.test@example.com", "Mirzapur, Uttar Pradesh"],
            "Thanks for submitting",
        ))

    def test_submission_verification_rejects_confirmation_already_visible(self):
        before = "Thanks for submitting"
        after = "Inklur Test User inklur.test@example.com Thanks for submitting"
        self.assertFalse(_submitted_values_visible(
            before, after, ["Inklur Test User", "inklur.test@example.com"],
            "Thanks for submitting",
        ))

    def test_submission_verification_allows_preexisting_field_values_if_confirmation_is_new(self):
        before = "Option Inklur Test User"
        after = "Option Inklur Test User Thanks for submitting"
        self.assertTrue(_submitted_values_visible(
            before, after, ["Inklur Test User"], "Thanks for submitting",
        ))

    def test_submission_verification_rejects_empty_values(self):
        self.assertFalse(_submitted_values_visible("Before", "After", [], "Thanks"))

    def _discover_with_fake_page(self, response, max_elements=40, error=None, mode=None):
        class FakePage:
            async def evaluate(self, script, config):
                self.config = config
                if error is not None:
                    raise error
                return response

        page = FakePage()
        with mock.patch("automation_engine.secrets.token_hex", return_value="testtoken"):
            if mode is None:
                result = asyncio.run(discover_page_elements(page, max_elements))
            else:
                result = asyncio.run(
                    discover_page_elements(page, max_elements, mode=mode)
                )
        return result, page

    def test_dom_discovery_accepts_valid_candidate_and_bounds_metadata(self):
        response = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="testtoken-E1"]',
            "role": "textbox",
            "tag": "input",
            "type": "text",
            "label": "Search Wikipedia",
            "placeholder": "Search",
            "name": "q",
            "html_id": "search-box",
            "text": "",
        }]
        result, page = self._discover_with_fake_page(response)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["candidate_id"], "E1")
        self.assertEqual(result[0]["selector"], response[0]["selector"])
        self.assertEqual(result[0]["label"], "Search Wikipedia")
        self.assertEqual(page.config, {"limit": 40, "token": "testtoken", "task": ""})

    def test_dom_discovery_passes_explicit_search_mode(self):
        _, page = self._discover_with_fake_page([], mode="search")
        self.assertEqual(
            page.config,
            {"limit": 40, "token": "testtoken", "task": "", "mode": "search"},
        )

    def test_dom_discovery_read_only_mode_still_discovers_elements(self):
        class FakePage:
            def __init__(self):
                self.config = None

            async def evaluate(self, script, config):
                self.config = config
                return []

        page = FakePage()
        with mock.patch("automation_engine.secrets.token_hex", return_value="testtoken"):
            result = asyncio.run(
                discover_page_elements(page, mode="read_only")
            )

        self.assertEqual(result, [])
        self.assertEqual(
            page.config,
            {
                "limit": 40,
                "token": "testtoken",
                "task": "",
                "mode": "all",
            },
        )

    def test_dom_discovery_invalid_mode_falls_back_to_all(self):
        _, page = self._discover_with_fake_page([], mode=["invalid"])
        self.assertEqual(
            page.config,
            {"limit": 40, "token": "testtoken", "task": "", "mode": "all"},
        )

    def test_dom_discovery_rejects_invalid_and_duplicate_candidate_metadata(self):
        response = [
            {"candidate_id": "bad", "selector": '[data-inklur-candidate="testtoken-bad"]'},
            {"candidate_id": "E2", "selector": "body"},
            {"candidate_id": "E1", "selector": '[data-inklur-candidate="testtoken-E1"]'},
            {"candidate_id": "E1", "selector": '[data-inklur-candidate="testtoken-E1"]'},
            "not-an-object",
        ]
        result, _ = self._discover_with_fake_page(response)
        self.assertEqual([item["candidate_id"] for item in result], ["E1"])

    def test_dom_discovery_clamps_element_limit(self):
        for requested, expected in ((0, 1), (1000, 80), ("invalid", 40)):
            with self.subTest(requested=requested):
                _, page = self._discover_with_fake_page([], requested)
                self.assertEqual(page.config["limit"], expected)

    def test_dom_discovery_rejects_non_list_page_response(self):
        with self.assertRaisesRegex(AutomationError, "invalid element snapshot"):
            self._discover_with_fake_page(None)

    def test_dom_discovery_hides_page_inspection_exception(self):
        with self.assertRaisesRegex(AutomationError, "could not be inspected safely"):
            self._discover_with_fake_page(
                [], error=RuntimeError("private page detail")
            )

    def test_dom_action_plan_resolves_candidate_to_semantic_target(self):
        from automation_engine import validate_dom_action_plan

        elements = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="testtoken-E1"]',
            "role": "searchbox",
            "tag": "input",
            "type": "search",
            "label": "Search",
            "placeholder": "Search Wikipedia",
        }]
        result = validate_dom_action_plan(
            [{"type": "fill", "candidate_id": "E1", "value": "Python"}],
            elements,
        )
        self.assertEqual(result[0]["target"]["role"], "searchbox")
        self.assertEqual(result[0]["value"], "Python")
        self.assertNotIn("selector", result[0]["target"])
        self.assertNotIn("candidate_id", result[0])

    def test_dom_action_plan_rejects_unknown_candidate(self):
        from automation_engine import validate_dom_action_plan

        with self.assertRaises(AutomationError):
            validate_dom_action_plan(
                [{"type": "click", "candidate_id": "E9"}],
                [{"candidate_id": "E1", "tag": "button", "text": "Search"}],
            )

    def test_dom_action_plan_rejects_arbitrary_css_selector(self):
        from automation_engine import validate_dom_action_plan

        with self.assertRaises(AutomationError):
            validate_dom_action_plan(
                [{"type": "click", "selector": "body > button"}],
                [{"candidate_id": "E1", "tag": "button", "text": "Search"}],
            )

    def test_dom_action_plan_rejects_duplicate_candidate_ids(self):
        from automation_engine import validate_dom_action_plan

        elements = [
            {"candidate_id": "E1", "tag": "button", "text": "Search"},
            {"candidate_id": "E1", "tag": "input", "type": "search"},
        ]
        with self.assertRaises(AutomationError):
            validate_dom_action_plan(
                [{"type": "click", "candidate_id": "E1"}],
                elements,
            )


    def test_dom_action_plan_returns_semantic_target_without_selector(self):
        from automation_engine import validate_dom_action_plan

        elements = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="testtoken-E1"]',
            "role": "searchbox",
            "tag": "input",
            "type": "search",
            "placeholder": "Search Wikipedia",
        }]

        result = validate_dom_action_plan(
            [{"type": "fill", "candidate_id": "E1", "value": "Python"}],
            elements,
        )

        self.assertEqual(result[0]["type"], "fill")
        self.assertEqual(result[0]["target"]["placeholder"], "Search Wikipedia")
        self.assertEqual(result[0]["value"], "Python")
        self.assertNotIn("selector", result[0])
        self.assertNotIn("candidate_id", result[0])


    def test_dom_target_resolves_unique_fresh_candidate(self):
        from automation_engine import resolve_dom_target

        target = {
            "role": "searchbox",
            "tag": "input",
            "type": "search",
            "label": "Search",
            "placeholder": "Search Wikipedia",
        }
        fresh = [{
            "candidate_id": "E2",
            "selector": '[data-inklur-candidate="newtoken-E2"]',
            "role": "searchbox",
            "tag": "input",
            "type": "search",
            "label": "Search",
            "placeholder": "Search Wikipedia",
        }]

        self.assertEqual(
            resolve_dom_target(target, fresh),
            '[data-inklur-candidate="newtoken-E2"]',
        )

    def test_dom_target_rejects_ambiguous_fresh_candidates(self):
        from automation_engine import resolve_dom_target

        target = {
            "role": "button",
            "tag": "button",
            "label": "Search",
        }
        fresh = [
            {
                "candidate_id": "E1",
                "selector": '[data-inklur-candidate="newtoken-E1"]',
                "role": "button",
                "tag": "button",
                "label": "Search",
            },
            {
                "candidate_id": "E2",
                "selector": '[data-inklur-candidate="newtoken-E2"]',
                "role": "button",
                "tag": "button",
                "label": "Search",
            },
        ]

        with self.assertRaises(AutomationError):
            resolve_dom_target(target, fresh)

    def test_dom_target_rejects_missing_fresh_candidate(self):
        from automation_engine import resolve_dom_target

        with self.assertRaises(AutomationError):
            resolve_dom_target(
                {
                    "tag": "input",
                    "placeholder": "Search Wikipedia",
                },
                [{
                    "candidate_id": "E1",
                    "selector": '[data-inklur-candidate="newtoken-E1"]',
                    "tag": "input",
                    "placeholder": "Search YouTube",
                }],
            )

    def test_dom_target_rejects_weak_identity_match(self):
        from automation_engine import resolve_dom_target

        with self.assertRaises(AutomationError):
            resolve_dom_target(
                {"role": "button", "tag": "button"},
                [{
                    "candidate_id": "E1",
                    "selector": '[data-inklur-candidate="newtoken-E1"]',
                    "role": "button",
                    "tag": "button",
                }],
            )

    def test_dom_target_rejects_invalid_fresh_selector(self):
        from automation_engine import resolve_dom_target

        with self.assertRaises(AutomationError):
            resolve_dom_target(
                {"tag": "input", "placeholder": "Search"},
                [{
                    "candidate_id": "E1",
                    "selector": "body",
                    "tag": "input",
                    "placeholder": "Search",
                }],
            )

    def test_resolve_semantic_locator_uses_fresh_unique_element(self):
        class FakeLocator:
            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def is_enabled(self):
                return True

        class FakePage:
            def __init__(self):
                self.locator_result = FakeLocator()
                self.used_selector = None

            def locator(self, selector):
                self.used_selector = selector
                return self.locator_result

        fresh_elements = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="fresh-E1"]',
            "tag": "input",
            "type": "search",
            "role": "searchbox",
            "placeholder": "Search Wikipedia",
        }]

        page = FakePage()
        target = {
            "tag": "input",
            "type": "search",
            "role": "searchbox",
            "placeholder": "Search Wikipedia",
        }

        async def run_test():
            with mock.patch(
                "automation_engine.discover_page_elements",
                new=mock.AsyncMock(return_value=fresh_elements),
            ):
                result = await resolve_semantic_locator(
                    page, target, mode="search"
                )
            self.assertIs(result, page.locator_result)
            self.assertEqual(
                page.used_selector,
                '[data-inklur-candidate="fresh-E1"]',
            )

        asyncio.run(run_test())


    def test_snapshot_locator_reuses_existing_dom_snapshot(self):
        class FakeLocator:
            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def is_enabled(self):
                return True

        class FakePage:
            def __init__(self):
                self.locator_result = FakeLocator()
                self.used_selector = None

            def locator(self, selector):
                self.used_selector = selector
                return self.locator_result

        fresh_elements = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="fresh-E1"]',
            "tag": "input",
            "type": "search",
            "role": "searchbox",
            "placeholder": "Search Wikipedia",
        }]
        target = {
            "tag": "input",
            "type": "search",
            "role": "searchbox",
            "placeholder": "Search Wikipedia",
        }
        page = FakePage()

        async def run_test():
            with mock.patch(
                "automation_engine.discover_page_elements",
                side_effect=AssertionError("Unexpected second DOM discovery"),
            ):
                result = await resolve_dom_locator_from_snapshot(
                    page, target, fresh_elements
                )

            self.assertIs(result, page.locator_result)
            self.assertEqual(
                page.used_selector,
                '[data-inklur-candidate="fresh-E1"]',
            )

        asyncio.run(run_test())


    def test_snapshot_locator_rejects_ambiguous_target(self):
        class FakePage:
            def locator(self, selector):
                raise AssertionError("Ambiguous target must not reach locator")

        element_template = {
            "tag": "input",
            "type": "search",
            "role": "searchbox",
            "placeholder": "Search Wikipedia",
        }
        fresh_elements = [
            {
                **element_template,
                "candidate_id": candidate_id,
                "selector": f'[data-inklur-candidate="fresh-{candidate_id}"]',
            }
            for candidate_id in ("E1", "E2")
        ]
        target = dict(element_template)

        with self.assertRaises(AutomationError):
            asyncio.run(
                resolve_dom_locator_from_snapshot(
                    FakePage(), target, fresh_elements
                )
            )

    def test_snapshot_locator_rejects_hidden_or_disabled_element(self):
        class FakeLocator:
            def __init__(self, visible, enabled):
                self.visible = visible
                self.enabled = enabled

            async def count(self):
                return 1

            async def is_visible(self):
                return self.visible

            async def is_enabled(self):
                return self.enabled

        class FakePage:
            def __init__(self, locator):
                self.locator_result = locator

            def locator(self, selector):
                return self.locator_result

        fresh_elements = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="fresh-E1"]',
            "tag": "input",
            "type": "search",
            "role": "searchbox",
            "placeholder": "Search Wikipedia",
        }]
        target = {
            "tag": "input",
            "type": "search",
            "role": "searchbox",
            "placeholder": "Search Wikipedia",
        }

        async def run_test():
            for visible, enabled in ((False, True), (True, False)):
                with self.subTest(visible=visible, enabled=enabled):
                    page = FakePage(FakeLocator(visible, enabled))
                    with self.assertRaises(AutomationError):
                        await resolve_dom_locator_from_snapshot(
                            page, target, fresh_elements
                        )

        asyncio.run(run_test())


    def test_persistent_navigation_reuses_existing_page(self):
        from automation_engine import navigate_browser_session

        elements = [{"candidate_id": "E1", "tag": "input"}]

        class FakePage:
            url = "https://example.com/"

            def __init__(self):
                self.goto_calls = []
                self.closed = False

            def is_closed(self):
                return self.closed

            async def goto(self, url, **kwargs):
                self.goto_calls.append((url, kwargs))
                self.url = url

            async def title(self):
                return "Example"

        page = FakePage()
        session = mock.Mock(page=page)

        async def run_test():
            with mock.patch(
                "automation_engine.discover_page_elements",
                new=mock.AsyncMock(return_value=elements),
            ) as discovery:
                result = await navigate_browser_session(
                    session, "https://example.com", mode="search"
                )

            self.assertEqual(len(page.goto_calls), 1)
            self.assertEqual(page.goto_calls[0][1]["wait_until"], "domcontentloaded")
            self.assertEqual(result["target_url"], "https://example.com")
            self.assertEqual(result["page_title"], "Example")
            self.assertEqual(result["discovered_elements"], elements)
            discovery.assert_awaited_once_with(
                page, max_elements=40, mode="search", task_prompt=""
            )
            self.assertIs(session.page, page)

        asyncio.run(run_test())


    def test_persistent_navigation_rejects_private_redirect(self):
        from automation_engine import navigate_browser_session

        class FakePage:
            url = "https://example.com"

            def is_closed(self):
                return False

            async def goto(self, url, **kwargs):
                self.url = "http://127.0.0.1/"

            async def title(self):
                return "Private"

        page = FakePage()

        async def run_test():
            with mock.patch(
                "automation_engine.discover_page_elements",
                new=mock.AsyncMock(return_value=[]),
            ) as discovery:
                with self.assertRaises(AutomationError):
                    await navigate_browser_session(
                        mock.Mock(page=page), "https://example.com"
                    )

                discovery.assert_not_awaited()

        asyncio.run(run_test())


    def test_persistent_navigation_rejects_closed_page(self):
        from automation_engine import navigate_browser_session

        class FakePage:
            def is_closed(self):
                return True

        async def run_test():
            with self.assertRaises(AutomationError):
                await navigate_browser_session(
                    mock.Mock(page=FakePage()), "https://example.com"
                )

        asyncio.run(run_test())


    def test_dom_stage_executor_reuses_one_snapshot_for_batch(self):
        from automation_engine import execute_dom_stage_actions

        class FakeLocator:
            def __init__(self):
                self.value = ""

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def is_enabled(self):
                return True

            async def evaluate(self, script):
                return "input"

            async def get_attribute(self, name):
                return "search" if name == "type" else None

            async def fill(self, value, timeout=None):
                self.value = value

            async def input_value(self, timeout=None):
                return self.value

        class FakePage:
            url = "https://example.com"

            def __init__(self):
                self.locator_result = FakeLocator()
                self.locator_calls = 0

            def locator(self, selector):
                self.locator_calls += 1
                return self.locator_result

        page = FakePage()
        elements = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="fresh-E1"]',
            "tag": "input",
            "type": "search",
            "role": "searchbox",
            "placeholder": "Search",
        }]
        target = {
            "tag": "input",
            "type": "search",
            "role": "searchbox",
            "placeholder": "Search",
        }
        actions = [
            {"type": "fill", "target": target, "value": "Python"},
            {"type": "fill", "target": target, "value": "Wikipedia"},
        ]

        async def run_test():
            with mock.patch(
                "automation_engine.discover_page_elements",
                side_effect=AssertionError("Unexpected DOM rediscovery"),
            ):
                result = await execute_dom_stage_actions(
                    page, actions, elements
                )

            self.assertEqual(page.locator_calls, 2)
            self.assertEqual(page.locator_result.value, "Wikipedia")
            self.assertFalse(result["clicked"])
            self.assertEqual(len(result["form_preview"]), 2)

        asyncio.run(run_test())


    def test_dom_stage_executor_stops_after_click(self):
        from automation_engine import execute_dom_stage_actions

        class FakeLocator:
            def __init__(self):
                self.clicked = False

            async def count(self):
                return 1

            async def is_visible(self):
                return True

            async def is_enabled(self):
                return True

            async def evaluate(self, script):
                return "button"

            async def get_attribute(self, name):
                return None

            async def click(self, timeout=None, no_wait_after=None):
                self.clicked = True

        class FakePage:
            url = "https://example.com"

            def __init__(self):
                self.locator_result = FakeLocator()
                self.locator_calls = 0

            def locator(self, selector):
                self.locator_calls += 1
                return self.locator_result

            async def wait_for_function(self, *args, **kwargs):
                return None

            async def wait_for_load_state(self, *args, **kwargs):
                return None

        page = FakePage()
        elements = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="fresh-E1"]',
            "tag": "button",
            "type": "",
            "role": "button",
            "label": "Search",
        }]
        target = {
            "tag": "button",
            "role": "button",
            "label": "Search",
        }

        result = asyncio.run(
            execute_dom_stage_actions(
                page,
                [{"type": "click", "target": target}],
                elements,
            )
        )

        self.assertTrue(result["clicked"])
        self.assertTrue(page.locator_result.clicked)
        self.assertEqual(page.locator_calls, 1)


    def test_dom_stage_prompt_uses_bounded_semantic_metadata(self):
        from automation_engine import build_dom_stage_prompt

        prompt = build_dom_stage_prompt(
            "Search Wikipedia for Python",
            "https://www.google.com",
            "Google",
            1,
            ["Opened Google"],
            [{
                "candidate_id": "E1",
                "selector": "body > input",
                "role": "searchbox",
                "tag": "input",
                "placeholder": "Search",
            }],
        )

        self.assertIn("Search Wikipedia for Python", prompt)
        self.assertIn('"candidate_id": "E1"', prompt)
        self.assertIn('"placeholder": "Search"', prompt)
        self.assertNotIn("body > input", prompt)

    def test_dom_stage_planner_adapter_returns_valid_plan(self):
        from automation_engine import request_dom_stage_plan

        expected_plan = {
            "mode": "search",
            "actions": [],
            "stage_complete": False,
            "requires_user_approval": False,
            "approval_action": None,
            "reason": "Inspect search controls",
        }
        received_prompts = []

        def planner(prompt):
            received_prompts.append(prompt)
            return expected_plan, None

        result = asyncio.run(
            request_dom_stage_plan(planner, "Find Python")
        )

        self.assertEqual(result, expected_plan)
        self.assertEqual(received_prompts, ["Find Python"])

    def test_dom_stage_planner_adapter_handles_planner_exception(self):
        from automation_engine import request_dom_stage_plan

        def planner(prompt):
            raise RuntimeError("private internal detail")

        with self.assertRaisesRegex(
            AutomationError, "could not be planned safely"
        ):
            asyncio.run(
                request_dom_stage_plan(planner, "Find Python")
            )

    def test_dom_stage_planner_adapter_rejects_invalid_response_format(self):
        from automation_engine import request_dom_stage_plan

        with self.assertRaisesRegex(
            AutomationError, "invalid response"
        ):
            asyncio.run(
                request_dom_stage_plan(
                    lambda prompt: {"mode": "search"},
                    "Find Python",
                )
            )

    def test_dom_stage_planner_adapter_rejects_planner_error(self):
        from automation_engine import request_dom_stage_plan

        with self.assertRaisesRegex(
            AutomationError, "planner unavailable"
        ):
            asyncio.run(
                request_dom_stage_plan(
                    lambda prompt: (None, "planner unavailable"),
                    "Find Python",
                )
            )

    def test_dom_stage_plan_accepts_valid_candidate_actions(self):
        from automation_engine import validate_dom_stage_plan

        elements = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="test-E1"]',
            "role": "searchbox",
            "tag": "input",
            "type": "search",
            "placeholder": "Search",
        }]
        plan = {
            "mode": "search",
            "actions": [
                {"type": "fill", "candidate_id": "E1", "value": "Python"}
            ],
            "stage_complete": False,
            "requires_user_approval": False,
            "approval_action": None,
            "reason": "Search for Python",
        }

        result = validate_dom_stage_plan(plan, elements)
        self.assertEqual(result["mode"], "search")
        self.assertEqual(result["actions"][0]["type"], "fill")
        self.assertEqual(result["actions"][0]["value"], "Python")
        self.assertNotIn("candidate_id", result["actions"][0])
        self.assertNotIn("selector", result["actions"][0])

    def test_consequential_click_detection_handles_missing_metadata(self):
        from automation_engine import _is_consequential_dom_click

        self.assertFalse(
            _is_consequential_dom_click({
                "label": None,
                "text": None,
                "name": None,
                "html_id": None,
            })
        )

        self.assertTrue(
            _is_consequential_dom_click({
                "label": None,
                "text": None,
                "name": "place_order",
                "html_id": None,
            })
        )

    def test_dom_stage_plan_auto_requires_approval_for_consequential_clicks(self):
        from automation_engine import validate_dom_stage_plan

        consequential_labels = [
            "Place order",
            "Pay now",
            "Send",
            "Submit",
        ]

        for label in consequential_labels:
            with self.subTest(label=label):
                elements = [{
                    "candidate_id": "E1",
                    "selector": '[data-inklur-candidate="test-E1"]',
                    "tag": "button",
                    "role": "button",
                    "label": label,
                    "text": label,
                }]
                plan = {
                    "mode": "form",
                    "actions": [{"type": "click", "candidate_id": "E1"}],
                    "stage_complete": False,
                    "requires_user_approval": False,
                    "approval_action": None,
                    "reason": "Continue task",
                }

                result = validate_dom_stage_plan(plan, elements)

                self.assertTrue(result["requires_user_approval"])
                self.assertEqual(result["actions"], [])
                self.assertEqual(result["approval_action"]["type"], "click")
                self.assertEqual(
                    result["approval_action"]["target"]["label"],
                    label,
                )

    def test_dom_stage_plan_keeps_routine_navigation_clicks_automatic(self):
        from automation_engine import validate_dom_stage_plan

        for label in ["Search", "Next", "Continue"]:
            with self.subTest(label=label):
                elements = [{
                    "candidate_id": "E1",
                    "selector": '[data-inklur-candidate="test-E1"]',
                    "tag": "button",
                    "role": "button",
                    "label": label,
                    "text": label,
                }]
                plan = {
                    "mode": "navigation",
                    "actions": [{"type": "click", "candidate_id": "E1"}],
                    "stage_complete": False,
                    "requires_user_approval": False,
                    "approval_action": None,
                    "reason": "Continue navigation",
                }

                result = validate_dom_stage_plan(plan, elements)

                self.assertFalse(result["requires_user_approval"])
                self.assertEqual(result["actions"][0]["type"], "click")
                self.assertIsNone(result["approval_action"])

    def test_dom_stage_plan_rejects_unexpected_plan_fields(self):
        from automation_engine import validate_dom_stage_plan

        plan = {
            "mode": "search",
            "actions": [],
            "stage_complete": False,
            "requires_user_approval": False,
            "approval_action": None,
            "reason": "",
            "selector": "body",
        }

        with self.assertRaises(AutomationError):
            validate_dom_stage_plan(plan, [])

    def test_dom_stage_plan_rejects_click_before_final_action(self):
        from automation_engine import validate_dom_stage_plan

        elements = [
            {
                "candidate_id": "E1",
                "selector": '[data-inklur-candidate="test-E1"]',
                "tag": "button",
                "role": "button",
                "text": "Search",
            },
            {
                "candidate_id": "E2",
                "selector": '[data-inklur-candidate="test-E2"]',
                "tag": "input",
                "role": "textbox",
                "type": "text",
                "placeholder": "Search",
            },
        ]
        plan = {
            "mode": "search",
            "actions": [
                {"type": "click", "candidate_id": "E1"},
                {"type": "fill", "candidate_id": "E2", "value": "Python"},
            ],
            "stage_complete": False,
            "requires_user_approval": False,
            "approval_action": None,
            "reason": "",
        }

        with self.assertRaisesRegex(AutomationError, "final action"):
            validate_dom_stage_plan(plan, elements)

    def test_dom_stage_plan_rejects_multiple_clicks(self):
        from automation_engine import validate_dom_stage_plan

        elements = [
            {
                "candidate_id": "E1",
                "selector": '[data-inklur-candidate="test-E1"]',
                "tag": "button",
                "role": "button",
                "text": "Search",
            },
            {
                "candidate_id": "E2",
                "selector": '[data-inklur-candidate="test-E2"]',
                "tag": "button",
                "role": "button",
                "text": "Next",
            },
        ]
        plan = {
            "mode": "navigation",
            "actions": [
                {"type": "click", "candidate_id": "E1"},
                {"type": "click", "candidate_id": "E2"},
            ],
            "stage_complete": False,
            "requires_user_approval": False,
            "approval_action": None,
            "reason": "",
        }

        with self.assertRaisesRegex(AutomationError, "Only one click"):
            validate_dom_stage_plan(plan, elements)

    def test_dom_stage_plan_requires_empty_actions_for_user_approval(self):
        from automation_engine import validate_dom_stage_plan

        plan = {
            "mode": "form",
            "actions": [{"type": "read_page"}],
            "stage_complete": False,
            "requires_user_approval": True,
            "approval_action": None,
            "reason": "Confirm before ordering",
        }

        with self.assertRaisesRegex(AutomationError, "must stop"):
            validate_dom_stage_plan(plan, [])


    def test_dom_stage_plan_accepts_valid_approval_button(self):
        from automation_engine import validate_dom_stage_plan

        elements = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="test-E1"]',
            "tag": "button",
            "role": "button",
            "text": "Place order",
        }]
        plan = {
            "mode": "form",
            "actions": [],
            "stage_complete": False,
            "requires_user_approval": True,
            "approval_action": {"type": "click", "candidate_id": "E1"},
            "reason": "Confirm order",
        }

        result = validate_dom_stage_plan(plan, elements)
        self.assertEqual(result["approval_action"]["type"], "click")
        self.assertEqual(
            result["approval_action"]["target"]["text"],
            "Place order",
        )
        self.assertNotIn("candidate_id", result["approval_action"])
        self.assertNotIn("selector", result["approval_action"])

    def test_dom_stage_plan_rejects_missing_approval_action(self):
        from automation_engine import validate_dom_stage_plan

        plan = {
            "mode": "form",
            "actions": [],
            "stage_complete": False,
            "requires_user_approval": True,
            "approval_action": None,
            "reason": "Confirm order",
        }

        with self.assertRaisesRegex(AutomationError, "requires one exact click"):
            validate_dom_stage_plan(plan, [])

    def test_dom_stage_plan_rejects_input_as_approval_target(self):
        from automation_engine import validate_dom_stage_plan

        elements = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="test-E1"]',
            "tag": "input",
            "type": "search",
            "role": "searchbox",
            "placeholder": "Search",
        }]
        plan = {
            "mode": "form",
            "actions": [],
            "stage_complete": False,
            "requires_user_approval": True,
            "approval_action": {"type": "click", "candidate_id": "E1"},
            "reason": "Confirm order",
        }

        with self.assertRaisesRegex(AutomationError, "not a supported clickable"):
            validate_dom_stage_plan(plan, elements)

    def test_check_action_accepts_checkbox_and_radio_boolean_values(self):
        self.assertEqual(validate_browser_actions([
            {"type": "check", "selector": "#agree", "value": True},
            {"type": "check", "selector": "#newsletter", "value": False},
        ]), [
            {"type": "check", "selector": "#agree", "value": True},
            {"type": "check", "selector": "#newsletter", "value": False},
        ])

    def test_check_action_rejects_non_boolean_values(self):
        with self.assertRaises(AutomationError):
            validate_browser_actions([
                {"type": "check", "selector": "#agree", "value": "true"},
            ])

    def test_check_action_requires_selector(self):
        with self.assertRaises(AutomationError):
            validate_browser_actions([
                {"type": "check", "value": True},
            ])

    def test_click_is_not_allowed_as_form_field_action(self):
        actions = validate_browser_actions([
            {"type": "click", "selector": "#gender-male"},
        ])
        self.assertEqual(actions[0]["type"], "click")
        self.assertNotIn(actions[0]["type"], {"fill", "select", "check"})



    def setUp(self):
        inklur.app.config.update(TESTING=True)
        self.client = inklur.app.test_client()
        self.email = "tester_%s@example.com" % os.urandom(4).hex()

    def signup_and_login(self):
        signup = self.client.post("/api/signup", json={
            "name": "Tester", "email": self.email, "password": PASSWORD,
        })
        self.assertEqual(signup.status_code, 200)
        login = self.client.post("/api/login", json={
            "email": self.email, "password": PASSWORD,
        })
        self.assertEqual(login.status_code, 200)
        return login

    def _insert_pending_approval_for_test(self, approval_id, action, user_id=None):
        with inklur.connect_db() as connection:
            if user_id is None:
                user = connection.execute(
                    "SELECT id FROM users WHERE email = ?",
                    (self.email,),
                ).fetchone()
                self.assertIsNotNone(user)
                user_id = user["id"]

            connection.execute(
                """
                INSERT INTO pending_approvals
                    (approval_id, user_id, action_json, created_at, expires_at, status)
                VALUES (?, ?, ?, ?, ?, 'pending')
                """,
                (approval_id, user_id, json.dumps(action), 1000, 9999999999),
            )

        return user_id

    def test_cancel_action_marks_pending_approval_cancelled(self):
        self.signup_and_login()
        approval_id = "cancel-test-success"

        self._insert_pending_approval_for_test(
            approval_id, {"stage": "test"}
        )

        response = self.client.post(
            "/api/cancel-action", json={"approval_id": approval_id}
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])

        with inklur.connect_db() as connection:
            row = connection.execute(
                "SELECT status FROM pending_approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()

        self.assertEqual(row["status"], "cancelled")

        repeated = self.client.post(
            "/api/cancel-action", json={"approval_id": approval_id}
        )
        self.assertEqual(repeated.status_code, 409)

    def test_cancel_action_cannot_cancel_another_users_approval(self):
        self.signup_and_login()
        other_client = inklur.app.test_client()
        other_email = "other_%s@example.com" % os.urandom(4).hex()

        signup = other_client.post("/api/signup", json={
            "name": "Other Tester",
            "email": other_email,
            "password": PASSWORD,
        })
        self.assertEqual(signup.status_code, 200)

        with inklur.connect_db() as connection:
            other_user = connection.execute(
                "SELECT id FROM users WHERE email = ?",
                (other_email,),
            ).fetchone()
        self.assertIsNotNone(other_user)

        approval_id = "cancel-test-other-user"
        self._insert_pending_approval_for_test(
            approval_id,
            {"stage": "test"},
            user_id=other_user["id"],
        )

        response = self.client.post(
            "/api/cancel-action", json={"approval_id": approval_id}
        )
        self.assertEqual(response.status_code, 409)

        with inklur.connect_db() as connection:
            row = connection.execute(
                "SELECT status FROM pending_approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()

        self.assertEqual(row["status"], "pending")

    def test_cancel_dom_approval_closes_its_browser_session(self):
        self.signup_and_login()
        approval_id = "cancel-test-dom-session"

        user_id = self._insert_pending_approval_for_test(
            approval_id,
            {"stage": "dom_commit", "session_id": "test-session-id"},
        )

        with mock.patch.object(
            inklur.browser_session_manager,
            "close_session",
            return_value=True,
        ) as close_session:
            response = self.client.post(
                "/api/cancel-action", json={"approval_id": approval_id}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["session_cleanup"], "closed")
        close_session.assert_called_once_with("test-session-id", user_id)

    def test_cancel_dom_approval_handles_unavailable_session(self):
        self.signup_and_login()
        approval_id = "cancel-test-dom-missing-session"

        self._insert_pending_approval_for_test(
            approval_id,
            {"stage": "dom_commit", "session_id": "expired-session-id"},
        )

        with mock.patch.object(
            inklur.browser_session_manager,
            "close_session",
            side_effect=AutomationError("Session unavailable"),
        ):
            response = self.client.post(
                "/api/cancel-action", json={"approval_id": approval_id}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["session_cleanup"], "unavailable")

        with inklur.connect_db() as connection:
            row = connection.execute(
                "SELECT status FROM pending_approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()

        self.assertEqual(row["status"], "cancelled")

    def test_health(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])

    def test_login_sets_httponly_cookie_and_session_persists(self):
        login = self.signup_and_login()
        cookie_header = login.headers.get("Set-Cookie", "")
        self.assertIn(inklur.SESSION_COOKIE_NAME, cookie_header)
        self.assertIn("HttpOnly", cookie_header)
        self.assertNotIn("token", login.get_json()["user"])

        me = self.client.get("/api/me")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.get_json()["user"]["email"], self.email)

    def test_logout_ends_session(self):
        self.signup_and_login()
        self.assertEqual(self.client.post("/api/logout").status_code, 200)
        self.assertEqual(self.client.get("/api/me").status_code, 401)

    def test_wrong_password_rejected(self):
        self.client.post("/api/signup", json={
            "name": "Tester", "email": self.email, "password": PASSWORD,
        })
        response = self.client.post("/api/login", json={
            "email": self.email, "password": "wrong-password",
        })
        self.assertEqual(response.status_code, 401)

    def test_chat_prompt_returns_no_approval_card(self):
        self.signup_and_login()
        with mock.patch.object(inklur, "call_llm_json", return_value=(
            {"action_required": False, "result": "Hello!"}, None,
        )):
            response = self.client.post("/api/execute", json={"prompt": "hi, kaise ho?"})
        data = response.get_json()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(data["action_required"])
        self.assertEqual(data["result"], "Hello!")

    def test_web_prompt_returns_approval_card(self):
        self.signup_and_login()
        plan = {
            "action_required": True,
            "tool_name": "web_automation",
            "action_title": "Search public web",
            "message": "Review",
            "parameters": [{"label": "Query", "value": "AI tools"}],
        }
        candidate = {
            "title": "Example Domain",
            "url": "https://example.com/",
            "description": "Deterministic test website",
        }
        with mock.patch.object(inklur, "call_llm_json", return_value=(plan, None)), \
             mock.patch.object(inklur, "discover_websites", return_value=[candidate]), \
             mock.patch.object(inklur, "select_discovery_candidate", return_value=candidate):
            response = self.client.post("/api/execute", json={"prompt": "web se AI tools dhoondo"})
        data = response.get_json()
        self.assertTrue(data["action_required"])
        self.assertEqual(data["tool_name"], "web_automation")
        labels = [p["label"] for p in data["parsed_action"]["parameters"]]
        self.assertIn("URL", labels)

    def test_email_prompt_requires_login(self):
        response = self.client.post("/api/execute", json={"prompt": "Alice se email dikhao"})
        self.assertEqual(response.status_code, 401)

    def test_email_word_alone_is_not_gmail_search(self):
        self.signup_and_login()
        with mock.patch.object(inklur, "call_llm_json", return_value=(
            {"action_required": False, "result": "Email is electronic mail."}, None,
        )), mock.patch.object(inklur.gmail_engine, "process_user_email_command") as gmail:
            response = self.client.post("/api/execute", json={"prompt": "email kya hota hai?"})
        self.assertEqual(response.get_json()["tool_name"], "chat")
        gmail.assert_not_called()

    def test_email_search_routes_to_gmail_engine(self):
        self.signup_and_login()
        fake_result = {"status": "read_success", "sender_email": "alice@example.com"}
        with mock.patch.object(
            inklur.gmail_engine, "search_and_read_email", return_value=fake_result
        ) as gmail:
            response = self.client.post(
                "/api/execute",
                json={
                    "prompt": "Find email from Alice",
                    "automation_mode": "email",
                },
            )
        self.assertEqual(response.get_json()["tool_name"], "gmail_automation")
        self.assertEqual(response.get_json()["result"]["status"], "read_success")
        gmail.assert_called_once()

    def test_new_email_requires_confirmation_for_unsaved_gmail_sender(self):
        gmail_service = mock.MagicMock()
        gmail_service.users.return_value.messages.return_value.list.return_value.execute.return_value = {
            "messages": [{"id": "old-message"}]
        }
        gmail_service.users.return_value.messages.return_value.get.return_value.execute.return_value = {
            "payload": {
                "headers": [
                    {"name": "From", "value": "Old Sender <test@gmail.com>"},
                    {"name": "Subject", "value": "Previous message"},
                ]
            },
            "threadId": "old-thread",
            "snippet": "An old message",
        }

        people_service = mock.MagicMock()
        people_service.people.return_value.connections.return_value.list.return_value.execute.return_value = {
            "connections": []
        }

        with mock.patch.object(
            inklur.gmail_engine, "get_gmail_service", return_value=gmail_service
        ), mock.patch.object(
            inklur.gmail_engine, "get_people_service", return_value=people_service
        ), mock.patch.object(
            inklur.gmail_engine, "generate_new_email_draft_with_gemini"
        ) as draft:
            result = inklur.gmail_engine.process_user_email_command(
                target_name="test@gmail.com",
                user_email="tester@example.com",
                is_new_message=True,
                allow_unlisted_recipient=False,
                draft_instruction="Write a professional email",
            )

        self.assertEqual(result["status"], "recipient_confirmation_required")
        self.assertEqual(result["target_email"], "test@gmail.com")
        draft.assert_not_called()

    def test_confirmed_unsaved_recipient_gets_gemini_draft_only(self):
        gmail_service = mock.MagicMock()
        gmail_service.users.return_value.messages.return_value.list.return_value.execute.return_value = {
            "messages": []
        }

        people_service = mock.MagicMock()
        people_service.people.return_value.connections.return_value.list.return_value.execute.return_value = {
            "connections": []
        }

        fake_draft = {
            "subject": "Professional introduction",
            "body": "Hello, I would like to introduce myself.",
        }

        with mock.patch.object(
            inklur.gmail_engine, "get_gmail_service", return_value=gmail_service
        ), mock.patch.object(
            inklur.gmail_engine, "get_people_service", return_value=people_service
        ), mock.patch.object(
            inklur.gmail_engine,
            "generate_new_email_draft_with_gemini",
            return_value=fake_draft,
        ) as draft, mock.patch.object(
            inklur.gmail_engine, "send_email_direct"
        ) as sender:
            result = inklur.gmail_engine.process_user_email_command(
                target_name="test@gmail.com",
                user_email="tester@example.com",
                is_new_message=True,
                allow_unlisted_recipient=True,
                draft_instruction="Write a professional email",
            )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["target_email"], "test@gmail.com")
        self.assertEqual(result["subject"], fake_draft["subject"])
        self.assertEqual(result["proposed_reply"], fake_draft["body"])
        draft.assert_called_once()
        sender.assert_not_called()

    def test_manual_recipient_email_is_passed_to_gmail_engine(self):
        self.signup_and_login()
        fake_result = {"status": "recipient_confirmation_required"}

        with mock.patch.object(
            inklur.gmail_engine,
            "process_user_email_command",
            return_value=fake_result,
        ) as gmail:
            response = self.client.post(
                "/api/execute",
                json={
                    "prompt": "Rahul ko email bhejo",
                    "automation_mode": "email",
                    "manual_recipient_email": "manual@example.com",
                },
            )

        self.assertEqual(response.status_code, 200)
        kwargs = gmail.call_args.kwargs
        self.assertEqual(kwargs["target_name"], "manual@example.com")
        self.assertTrue(kwargs["is_new_message"])
        self.assertFalse(kwargs["allow_unlisted_recipient"])

    def test_invalid_manual_recipient_email_is_rejected(self):
        self.signup_and_login()

        with mock.patch.object(
            inklur.gmail_engine, "process_user_email_command"
        ) as gmail:
            response = self.client.post(
                "/api/execute",
                json={
                    "prompt": "Rahul ko email bhejo",
                    "automation_mode": "email",
                    "manual_recipient_email": "not-an-email",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["result"]["status"], "error"
        )
        gmail.assert_not_called()

    def test_manual_email_still_works_when_contacts_api_fails(self):
        gmail_service = mock.MagicMock()
        gmail_service.users.return_value.messages.return_value.list.return_value.execute.return_value = {
            "messages": []
        }

        fake_draft = {
            "subject": "A test subject",
            "body": "A test message",
        }

        with mock.patch.object(
            inklur.gmail_engine, "get_gmail_service", return_value=gmail_service
        ), mock.patch.object(
            inklur.gmail_engine,
            "get_people_service",
            side_effect=RuntimeError("Contacts unavailable"),
        ), mock.patch.object(
            inklur.gmail_engine,
            "generate_new_email_draft_with_gemini",
            return_value=fake_draft,
        ) as draft, mock.patch.object(
            inklur.gmail_engine, "send_email_direct"
        ) as sender:
            result = inklur.gmail_engine.process_user_email_command(
                target_name="manual@example.com",
                user_email="tester@example.com",
                is_new_message=True,
                allow_unlisted_recipient=False,
                draft_instruction="Write a professional email",
            )

        self.assertEqual(
            result["status"], "recipient_confirmation_required"
        )
        self.assertEqual(result["target_email"], "manual@example.com")
        draft.assert_not_called()
        sender.assert_not_called()

    def test_name_without_saved_contact_requests_manual_email(self):
        gmail_service = mock.MagicMock()
        gmail_service.users.return_value.messages.return_value.list.return_value.execute.return_value = {
            "messages": []
        }

        people_service = mock.MagicMock()
        people_service.people.return_value.connections.return_value.list.return_value.execute.return_value = {
            "connections": []
        }

        with mock.patch.object(
            inklur.gmail_engine, "get_gmail_service", return_value=gmail_service
        ), mock.patch.object(
            inklur.gmail_engine, "get_people_service", return_value=people_service
        ):
            result = inklur.gmail_engine.process_user_email_command(
                target_name="Rahul",
                user_email="tester@example.com",
                is_new_message=True,
                draft_instruction="Write a professional email",
            )

        self.assertEqual(result["status"], "manual_recipient_required")

    def test_browser_task_requires_login(self):
        response = self.client.post("/api/execute-task", json={"parameters": []})
        self.assertEqual(response.status_code, 401)

    def test_browser_task_runs_for_logged_in_user(self):
        self.signup_and_login()

        plan = {
            "action_required": True,
            "tool_name": "web_automation",
            "action_title": "Search public web",
            "message": "Review",
            "parameters": [{"label": "Query", "value": "test"}],
        }

        candidate = {
            "title": "Example Domain",
            "url": "https://example.com/",
            "description": "Deterministic test website",
        }
        with mock.patch.object(
            inklur, "call_llm_json", return_value=(plan, None)
        ), mock.patch.object(
            inklur, "discover_websites", return_value=[candidate]
        ), mock.patch.object(
            inklur, "select_discovery_candidate", return_value=candidate
        ):
            approval_response = self.client.post(
                "/api/execute",
                json={"prompt": "web par test search karo"},
            )

        self.assertEqual(approval_response.status_code, 200)
        approval_data = approval_response.get_json()
        approval_id = approval_data["approval_id"]
        self.assertTrue(approval_id)

        class FakeLocator:
            async def inner_text(self, timeout=None):
                return "Example Domain test page content"

        class FakePage:
            url = "https://example.com/"

            def is_closed(self):
                return False

            def locator(self, selector):
                if selector != "body":
                    raise AssertionError("Unexpected page selector.")
                return FakeLocator()

            async def title(self):
                return "Example Domain"

            async def screenshot(self, **kwargs):
                return b"FAKE-JPEG"

        fake_session = mock.Mock(page=FakePage())

        def run_fake_session(session_id, owner_id, operation, timeout=30):
            async def execute_operation():
                result = operation(fake_session)
                if hasattr(result, "__await__"):
                    return await result
                return result

            return asyncio.run(execute_operation())

        completed_plan = {
            "mode": "read_only",
            "actions": [],
            "stage_complete": True,
            "requires_user_approval": False,
            "approval_action": None,
            "reason": "The requested page has been inspected.",
        }

        with mock.patch.object(
            inklur.browser_session_manager,
            "create_session",
            return_value="fake-session-id",
        ) as create_session, mock.patch.object(
            inklur.browser_session_manager,
            "run",
            side_effect=run_fake_session,
        ) as session_run, mock.patch.object(
            inklur.browser_session_manager,
            "close_session",
            return_value=True,
        ) as close_session, mock.patch.object(
            inklur,
            "navigate_browser_session",
            new=mock.AsyncMock(return_value={
                "target_url": "https://example.com/",
                "page_title": "Example Domain",
                "discovered_elements": [],
            }),
        ) as navigate, mock.patch.object(
            inklur,
            "request_dom_stage_plan",
            new=mock.AsyncMock(return_value=completed_plan),
        ) as planner, mock.patch.object(
            inklur,
            "call_llm_json",
            return_value=({
                "action_required": False,
                "result": "Example Domain page successfully inspected.",
            }, None),
        ):
            response = self.client.post(
                "/api/execute-task",
                json={"approval_id": approval_id},
            )

        data = response.get_json()
        self.assertEqual(response.status_code, 200, data)
        self.assertTrue(data["success"])
        self.assertEqual(
            data["screenshot"],
            "RkFLRS1KUEVH",
        )
        self.assertNotIn("screenshot", data["data"])
        self.assertEqual(data["data"]["page_title"], "Example Domain")
        self.assertEqual(
            data["data"]["page_text"],
            "Example Domain test page content",
        )
        self.assertEqual(
            data["data"]["answer"],
            "Example Domain page successfully inspected.",
        )

        create_session.assert_called_once()
        navigate.assert_awaited_once()
        planner.assert_awaited_once()
        self.assertEqual(session_run.call_count, 3)
        close_session.assert_called_once_with(
            "fake-session-id",
            mock.ANY,
        )

    def test_browser_task_runs_multiple_dom_stages_in_same_session(self):
        self.signup_and_login()

        approval_plan = {
            "action_required": True,
            "tool_name": "web_automation",
            "action_title": "Search public web",
            "message": "Review",
            "parameters": [{"label": "Query", "value": "test"}],
        }
        candidate = {
            "title": "Example Domain",
            "url": "https://example.com/",
            "description": "Deterministic test website",
        }

        with mock.patch.object(
            inklur, "call_llm_json", return_value=(approval_plan, None)
        ), mock.patch.object(
            inklur, "discover_websites", return_value=[candidate]
        ), mock.patch.object(
            inklur, "select_discovery_candidate", return_value=candidate
        ):
            approval_response = self.client.post(
                "/api/execute",
                json={"prompt": "web par test search karo"},
            )

        self.assertEqual(approval_response.status_code, 200)
        approval_id = approval_response.get_json()["approval_id"]

        class FakeLocator:
            async def inner_text(self, timeout=None):
                return "Python search results"

        class FakePage:
            url = "https://example.com/"

            def is_closed(self):
                return False

            def locator(self, selector):
                if selector != "body":
                    raise AssertionError("Unexpected page selector: " + selector)
                return FakeLocator()

            async def title(self):
                return "Python Results"

            async def screenshot(self, **kwargs):
                return b"FAKE-JPEG"

        fake_page = FakePage()
        fake_session = mock.Mock(page=fake_page)
        session_ids_seen = []

        def run_fake_session(session_id, owner_id, operation, timeout=30):
            session_ids_seen.append(session_id)

            async def execute_operation():
                result = operation(fake_session)
                if hasattr(result, "__await__"):
                    return await result
                return result

            return asyncio.run(execute_operation())

        search_input = {
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="stage-E1"]',
            "role": "searchbox",
            "tag": "input",
            "type": "search",
            "label": "Search",
            "placeholder": "Search",
            "name": "q",
            "html_id": "search",
            "text": "",
        }
        search_button = {
            "candidate_id": "E2",
            "selector": '[data-inklur-candidate="stage-E2"]',
            "role": "button",
            "tag": "button",
            "type": "",
            "label": "Search",
            "placeholder": "",
            "name": "",
            "html_id": "search-button",
            "text": "Search",
        }
        initial_elements = [search_input, search_button]

        stage_plans = [
            {
                "mode": "search",
                "actions": [
                    {"type": "fill", "candidate_id": "E1", "value": "Python"}
                ],
                "stage_complete": False,
                "requires_user_approval": False,
                "approval_action": None,
                "reason": "Enter the search query",
            },
            {
                "mode": "navigation",
                "actions": [
                    {"type": "click", "candidate_id": "E2"}
                ],
                "stage_complete": False,
                "requires_user_approval": False,
                "approval_action": None,
                "reason": "Open the search results",
            },
            {
                "mode": "read_only",
                "actions": [],
                "stage_complete": True,
                "requires_user_approval": False,
                "approval_action": None,
                "reason": "The results page has been inspected",
            },
        ]

        execution_records = []

        async def fake_execute_stage(page, actions, discovered):
            execution_records.append({
                "page": page,
                "actions": actions,
                "discovered": discovered,
            })
            clicked = any(
                action.get("type") == "click" for action in actions
            )
            if clicked:
                page.url = "https://example.com/search?q=Python"
            return {"form_preview": [], "clicked": clicked}

        updated_elements = [search_input, search_button]

        with mock.patch.object(
            inklur.browser_session_manager,
            "create_session",
            return_value="multi-stage-session",
        ) as create_session, mock.patch.object(
            inklur.browser_session_manager,
            "run",
            side_effect=run_fake_session,
        ) as session_run, mock.patch.object(
            inklur.browser_session_manager,
            "close_session",
            return_value=True,
        ) as close_session, mock.patch.object(
            inklur,
            "navigate_browser_session",
            new=mock.AsyncMock(return_value={
                "target_url": "https://example.com/",
                "page_title": "Example Domain",
                "discovered_elements": initial_elements,
            }),
        ) as navigate, mock.patch.object(
            inklur,
            "request_dom_stage_plan",
            new=mock.AsyncMock(side_effect=stage_plans),
        ) as planner, mock.patch.object(
            inklur,
            "discover_page_elements",
            new=mock.AsyncMock(
                side_effect=[updated_elements, updated_elements]
            ),
        ) as rediscover, mock.patch.object(
            inklur,
            "execute_dom_stage_actions",
            new=mock.AsyncMock(side_effect=fake_execute_stage),
        ) as execute_stage, mock.patch.object(
            inklur,
            "call_llm_json",
            return_value=({
                "action_required": False,
                "result": "Python search results were inspected.",
            }, None),
        ):
            response = self.client.post(
                "/api/execute-task",
                json={"approval_id": approval_id},
            )

        data = response.get_json()
        self.assertEqual(response.status_code, 200, data)
        self.assertTrue(data["success"])
        self.assertEqual(
            data["data"]["target_url"],
            "https://example.com/search?q=Python",
        )
        self.assertEqual(data["data"]["page_title"], "Python Results")
        self.assertEqual(
            data["data"]["page_text"],
            "Python search results",
        )
        self.assertEqual(data["screenshot"], "RkFLRS1KUEVH")

        create_session.assert_called_once()
        navigate.assert_awaited_once()
        self.assertEqual(planner.await_count, 3)
        self.assertEqual(rediscover.await_count, 2)
        self.assertEqual(execute_stage.await_count, 2)
        self.assertEqual(len(execution_records), 2)
        self.assertEqual(
            [record["actions"][0]["type"] for record in execution_records],
            ["fill", "click"],
        )
        self.assertIs(execution_records[0]["page"], fake_page)
        self.assertIs(execution_records[1]["page"], fake_page)
        self.assertEqual(
            session_ids_seen,
            ["multi-stage-session"] * len(session_ids_seen),
        )
        self.assertEqual(session_run.call_count, 9)
        close_session.assert_called_once_with(
            "multi-stage-session",
            mock.ANY,
        )

    def test_browser_task_stops_on_repeated_form_action(self):
        self.signup_and_login()

        approval_plan = {
            "action_required": True,
            "tool_name": "web_automation",
            "action_title": "Search public web",
            "message": "Review",
            "parameters": [{"label": "Query", "value": "test"}],
        }
        candidate = {
            "title": "Example Domain",
            "url": "https://example.com/",
            "description": "Deterministic test website",
        }

        with mock.patch.object(
            inklur, "call_llm_json", return_value=(approval_plan, None)
        ), mock.patch.object(
            inklur, "discover_websites", return_value=[candidate]
        ), mock.patch.object(
            inklur, "select_discovery_candidate", return_value=candidate
        ):
            approval_response = self.client.post(
                "/api/execute",
                json={"prompt": "web par test search karo"},
            )

        self.assertEqual(approval_response.status_code, 200)
        approval_id = approval_response.get_json()["approval_id"]

        class FakeLocator:
            async def inner_text(self, timeout=None):
                return "Python search results"

        class FakePage:
            url = "https://example.com/"

            def is_closed(self):
                return False

            def locator(self, selector):
                if selector != "body":
                    raise AssertionError("Unexpected page selector: " + selector)
                return FakeLocator()

            async def title(self):
                return "Python Results"

            async def screenshot(self, **kwargs):
                return b"FAKE-JPEG"

        fake_page = FakePage()
        fake_session = mock.Mock(page=fake_page)
        session_ids_seen = []

        def run_fake_session(session_id, owner_id, operation, timeout=30):
            session_ids_seen.append(session_id)

            async def execute_operation():
                result = operation(fake_session)
                if hasattr(result, "__await__"):
                    return await result
                return result

            return asyncio.run(execute_operation())

        search_input = {
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="stage-E1"]',
            "role": "searchbox",
            "tag": "input",
            "type": "search",
            "label": "Search",
            "placeholder": "Search",
            "name": "q",
            "html_id": "search",
            "text": "",
        }
        search_button = {
            "candidate_id": "E2",
            "selector": '[data-inklur-candidate="stage-E2"]',
            "role": "button",
            "tag": "button",
            "type": "",
            "label": "Search",
            "placeholder": "",
            "name": "",
            "html_id": "search-button",
            "text": "Search",
        }
        initial_elements = [search_input, search_button]

        stage_plans = [
            {
                "mode": "search",
                "actions": [
                    {"type": "fill", "candidate_id": "E1", "value": "Python"}
                ],
                "stage_complete": False,
                "requires_user_approval": False,
                "approval_action": None,
                "reason": "Enter the search query",
            },
            {
                "mode": "search",
                "actions": [
                    {"type": "fill", "candidate_id": "E1", "value": "Python"}
                ],
                "stage_complete": False,
                "requires_user_approval": False,
                "approval_action": None,
                "reason": "Repeat the search query",
            },
            {
                "mode": "read_only",
                "actions": [],
                "stage_complete": True,
                "requires_user_approval": False,
                "approval_action": None,
                "reason": "The task is complete",
            },
        ]

        execution_records = []

        async def fake_execute_stage(page, actions, discovered):
            execution_records.append({
                "page": page,
                "actions": actions,
                "discovered": discovered,
            })
            clicked = any(
                action.get("type") == "click" for action in actions
            )
            if clicked:
                page.url = "https://example.com/search?q=Python"
            return {"form_preview": [], "clicked": clicked}

        updated_elements = [search_input, search_button]

        with mock.patch.object(
            inklur.browser_session_manager,
            "create_session",
            return_value="multi-stage-session",
        ) as create_session, mock.patch.object(
            inklur.browser_session_manager,
            "run",
            side_effect=run_fake_session,
        ) as session_run, mock.patch.object(
            inklur.browser_session_manager,
            "close_session",
            return_value=True,
        ) as close_session, mock.patch.object(
            inklur,
            "navigate_browser_session",
            new=mock.AsyncMock(return_value={
                "target_url": "https://example.com/",
                "page_title": "Example Domain",
                "discovered_elements": initial_elements,
            }),
        ) as navigate, mock.patch.object(
            inklur,
            "request_dom_stage_plan",
            new=mock.AsyncMock(side_effect=stage_plans),
        ) as planner, mock.patch.object(
            inklur,
            "discover_page_elements",
            new=mock.AsyncMock(
                side_effect=[updated_elements, updated_elements]
            ),
        ) as rediscover, mock.patch.object(
            inklur,
            "execute_dom_stage_actions",
            new=mock.AsyncMock(side_effect=fake_execute_stage),
        ) as execute_stage, mock.patch.object(
            inklur,
            "call_llm_json",
            return_value=({
                "action_required": False,
                "result": "Python search results were inspected.",
            }, None),
        ):
            response = self.client.post(
                "/api/execute-task",
                json={"approval_id": approval_id},
            )

        data = response.get_json()
        self.assertEqual(response.status_code, 422, data)
        self.assertFalse(data["success"])
        self.assertIn("repeated the same form action", data["message"])

        create_session.assert_called_once()
        navigate.assert_awaited_once()
        self.assertEqual(planner.await_count, 2)
        self.assertEqual(rediscover.await_count, 1)
        self.assertEqual(execute_stage.await_count, 1)
        self.assertEqual(len(execution_records), 1)
        self.assertEqual(
            session_ids_seen,
            ["multi-stage-session"] * len(session_ids_seen),
        )
        close_session.assert_called_once_with(
            "multi-stage-session",
            mock.ANY,
        )

    def test_browser_task_stops_when_planner_returns_no_actions(self):
        self.signup_and_login()

        approval_plan = {
            "action_required": True,
            "tool_name": "web_automation",
            "action_title": "Search public web",
            "message": "Review",
            "parameters": [{"label": "Query", "value": "test"}],
        }
        candidate = {
            "title": "Example Domain",
            "url": "https://example.com/",
            "description": "Deterministic test website",
        }

        with mock.patch.object(
            inklur, "call_llm_json", return_value=(approval_plan, None)
        ), mock.patch.object(
            inklur, "discover_websites", return_value=[candidate]
        ), mock.patch.object(
            inklur, "select_discovery_candidate", return_value=candidate
        ):
            approval_response = self.client.post(
                "/api/execute",
                json={"prompt": "web par test search karo"},
            )

        self.assertEqual(approval_response.status_code, 200)
        approval_id = approval_response.get_json()["approval_id"]

        class FakePage:
            url = "https://example.com/"

            def is_closed(self):
                return False

            async def title(self):
                return "Example Domain"

        fake_page = FakePage()
        fake_session = mock.Mock(page=fake_page)
        session_ids_seen = []

        def run_fake_session(session_id, owner_id, operation, timeout=30):
            session_ids_seen.append(session_id)

            async def execute_operation():
                result = operation(fake_session)
                if hasattr(result, "__await__"):
                    return await result
                return result

            return asyncio.run(execute_operation())

        discovered_element = {
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="testtoken-E1"]',
            "role": "textbox",
            "tag": "input",
            "type": "text",
            "label": "Search",
            "placeholder": "Search",
            "name": "q",
            "html_id": "search",
            "text": "",
        }

        incomplete_plan = {
            "mode": "read_only",
            "actions": [],
            "stage_complete": False,
            "requires_user_approval": False,
            "approval_action": None,
            "reason": "No safe next action was identified",
        }

        with mock.patch.object(
            inklur.browser_session_manager,
            "create_session",
            return_value="empty-actions-session",
        ) as create_session, mock.patch.object(
            inklur.browser_session_manager,
            "run",
            side_effect=run_fake_session,
        ) as session_run, mock.patch.object(
            inklur.browser_session_manager,
            "close_session",
            return_value=True,
        ) as close_session, mock.patch.object(
            inklur,
            "navigate_browser_session",
            new=mock.AsyncMock(return_value={
                "target_url": "https://example.com/",
                "page_title": "Example Domain",
                "discovered_elements": [discovered_element],
            }),
        ) as navigate, mock.patch.object(
            inklur,
            "request_dom_stage_plan",
            new=mock.AsyncMock(return_value=incomplete_plan),
        ) as planner, mock.patch.object(
            inklur,
            "discover_page_elements",
            new=mock.AsyncMock(return_value=[discovered_element]),
        ) as rediscover, mock.patch.object(
            inklur,
            "execute_dom_stage_actions",
            new=mock.AsyncMock(),
        ) as execute_stage:
            response = self.client.post(
                "/api/execute-task",
                json={"approval_id": approval_id},
            )

        data = response.get_json()
        self.assertEqual(response.status_code, 422, data)
        self.assertFalse(data["success"])
        self.assertEqual(data["data"]["stages_completed"], 1)
        self.assertIn("No final consequential action", data["message"])

        create_session.assert_called_once()
        navigate.assert_awaited_once()
        planner.assert_awaited_once()
        rediscover.assert_awaited_once()
        execute_stage.assert_not_awaited()
        self.assertEqual(
            session_ids_seen,
            ["empty-actions-session"] * 3,
        )
        self.assertEqual(session_run.call_count, 3)
        close_session.assert_called_once_with(
            "empty-actions-session",
            mock.ANY,
        )

    def test_browser_task_stops_at_eight_stage_limit(self):
        self.signup_and_login()

        approval_plan = {
            "action_required": True,
            "tool_name": "web_automation",
            "action_title": "Search public web",
            "message": "Review",
            "parameters": [{"label": "Query", "value": "test"}],
        }
        candidate = {
            "title": "Example Domain",
            "url": "https://example.com/",
            "description": "Deterministic test website",
        }

        with mock.patch.object(
            inklur, "call_llm_json", return_value=(approval_plan, None)
        ), mock.patch.object(
            inklur, "discover_websites", return_value=[candidate]
        ), mock.patch.object(
            inklur, "select_discovery_candidate", return_value=candidate
        ):
            approval_response = self.client.post(
                "/api/execute",
                json={"prompt": "web par test search karo"},
            )

        self.assertEqual(approval_response.status_code, 200)
        approval_id = approval_response.get_json()["approval_id"]

        class FakePage:
            url = "https://example.com/"

            def is_closed(self):
                return False

            async def title(self):
                return "Example Domain"

        fake_session = mock.Mock(page=FakePage())
        session_ids_seen = []

        def make_candidate(number):
            return {
                "candidate_id": f"E{number}",
                "selector": (
                    f'[data-inklur-candidate="testtoken-E{number}"]'
                ),
                "role": "textbox",
                "tag": "input",
                "type": "text",
                "label": f"Search field {number}",
                "placeholder": f"Search {number}",
                "name": f"q{number}",
                "html_id": f"search-{number}",
                "text": "",
            }

        stage_candidates = [
            [make_candidate(number)]
            for number in range(1, 10)
        ]

        def run_fake_session(session_id, owner_id, operation, timeout=30):
            session_ids_seen.append(session_id)

            async def execute_operation():
                result = operation(fake_session)
                if hasattr(result, "__await__"):
                    return await result
                return result

            return asyncio.run(execute_operation())

        incomplete_plan = {
            "mode": "read_only",
            "actions": [{"type": "read_page"}],
            "stage_complete": False,
            "requires_user_approval": False,
            "approval_action": None,
            "reason": "Inspect current page",
        }

        with mock.patch.object(
            inklur.browser_session_manager,
            "create_session",
            return_value="eight-stage-session",
        ) as create_session, mock.patch.object(
            inklur.browser_session_manager,
            "run",
            side_effect=run_fake_session,
        ) as session_run, mock.patch.object(
            inklur.browser_session_manager,
            "close_session",
            return_value=True,
        ) as close_session, mock.patch.object(
            inklur,
            "navigate_browser_session",
            new=mock.AsyncMock(return_value={
                "target_url": "https://example.com/",
                "page_title": "Example Domain",
                "discovered_elements": stage_candidates[0],
            }),
        ) as navigate, mock.patch.object(
            inklur,
            "request_dom_stage_plan",
            new=mock.AsyncMock(return_value=incomplete_plan),
        ) as planner, mock.patch.object(
            inklur,
            "discover_page_elements",
            new=mock.AsyncMock(side_effect=stage_candidates[1:]),
        ) as rediscover, mock.patch.object(
            inklur,
            "execute_dom_stage_actions",
            new=mock.AsyncMock(return_value={
                "form_preview": [],
                "clicked": False,
            }),
        ) as execute_stage:
            response = self.client.post(
                "/api/execute-task",
                json={"approval_id": approval_id},
            )

        data = response.get_json()
        self.assertEqual(response.status_code, 422, data)
        self.assertFalse(data["success"])
        self.assertIn("safe stage limit", data["message"])
        self.assertIn("No final consequential action", data["message"])
        self.assertEqual(data["data"]["stages_completed"], 8)

        create_session.assert_called_once()
        navigate.assert_awaited_once()
        planner.assert_awaited()
        self.assertEqual(planner.await_count, 8)
        self.assertEqual(rediscover.await_count, 8)
        self.assertEqual(execute_stage.await_count, 8)

        self.assertEqual(
            session_ids_seen,
            ["eight-stage-session"] * 25,
        )
        self.assertEqual(session_run.call_count, 25)
        close_session.assert_called_once_with(
            "eight-stage-session",
            mock.ANY,
        )

    def test_dom_stage_repeat_signature_uses_stable_semantic_identity(self):
        signature_builder = inklur._dom_stage_repeat_signature

        first_dom = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="token-one-E1"]',
            "role": "textbox",
            "tag": "input",
            "type": "text",
            "label": "Search",
            "placeholder": "Search here",
            "name": "q",
            "html_id": "search",
            "text": "",
        }]
        rediscovered_dom = [{
            "candidate_id": "E1",
            "selector": '[data-inklur-candidate="token-two-E1"]',
            "role": "textbox",
            "tag": "input",
            "type": "text",
            "label": "Search",
            "placeholder": "Search here",
            "name": "q",
            "html_id": "search",
            "text": "",
        }]
        actions = [{
            "type": "fill",
            "target": {
                "role": "textbox",
                "tag": "input",
                "type": "text",
                "label": "Search",
                "name": "q",
                "html_id": "search",
            },
            "value": "Python",
        }]

        first = signature_builder(
            "https://example.com/",
            actions,
            first_dom,
        )
        repeated = signature_builder(
            "https://example.com/",
            actions,
            rediscovered_dom,
        )

        self.assertIsNotNone(first)
        self.assertEqual(first, repeated)

        changed_value = [dict(actions[0], value="JavaScript")]
        changed_target = [{
            "type": "fill",
            "target": dict(actions[0]["target"], html_id="other-search"),
            "value": "Python",
        }]
        changed_dom = [dict(first_dom[0], label="Different page")]

        self.assertNotEqual(
            first,
            signature_builder("https://example.com/", changed_value, first_dom),
        )
        self.assertNotEqual(
            first,
            signature_builder("https://example.com/", changed_target, first_dom),
        )
        self.assertNotEqual(
            first,
            signature_builder("https://example.com/", actions, changed_dom),
        )
        self.assertNotEqual(
            first,
            signature_builder("https://example.com/other", actions, first_dom),
        )

        for excluded_action in ("scroll", "read_page"):
            self.assertIsNone(signature_builder(
                "https://example.com/",
                [{"type": excluded_action, "target": actions[0]["target"]}],
                first_dom,
            ))

        click_actions = [{
            "type": "click",
            "target": {
                "role": "button",
                "tag": "button",
                "text": "Continue",
                "html_id": "continue",
            },
        }]

        first_click = signature_builder(
            "https://example.com/",
            click_actions,
            first_dom,
        )
        repeated_click = signature_builder(
            "https://example.com/",
            click_actions,
            rediscovered_dom,
        )

        self.assertIsNotNone(first_click)
        self.assertEqual(first_click, repeated_click)
        self.assertNotEqual(
            first_click,
            signature_builder(
                "https://example.com/next",
                click_actions,
                rediscovered_dom,
            ),
        )

    def test_check_email_requires_login(self):
        response = self.client.post("/api/check-email-notifications", json={})
        self.assertEqual(response.status_code, 401)

    def test_check_email_returns_items_for_logged_in_user(self):
        self.signup_and_login()

        with mock.patch.object(
            inklur.gmail_engine,
            "check_new_incoming_emails",
            return_value={
                "success": True,
                "has_new": False,
                "has_notification": False,
                "data": None,
            },
        ), mock.patch.object(
            inklur.inbox_queue,
            "poll_new_emails",
            return_value=[
                {
                    "email_id": "abc123def456",
                    "sender_name": "Bob",
                    "sender_email": "bob@example.com",
                    "subject": "Hi",
                    "snippet": "Hello",
                    "is_automated": False,
                },
            ],
        ):
            response = self.client.post(
                "/api/check-email-notifications", json={}
            )

        data = response.get_json()
        self.assertTrue(data["has_notification"])
        self.assertEqual(data["items"][0]["email_id"], "abc123def456")
        self.assertNotIn("sender_email", data["items"][0])

    def test_dismiss_and_prepare_reject_bad_email_id(self):
        self.signup_and_login()
        bad = self.client.post("/api/dismiss-email-notification", json={"email_id": "../../x"})
        self.assertEqual(bad.status_code, 400)
        bad = self.client.post("/api/prepare-email-reply", json={"email_id": "x y"})
        self.assertEqual(bad.status_code, 400)

    def test_send_email_requires_login(self):
        response = self.client.post("/api/send-email", json={
            "to_email": "bob@example.com", "subject": "Hi", "body": "Hello",
        })
        self.assertEqual(response.status_code, 401)

    def test_send_email_without_approval_is_blocked(self):
        self.signup_and_login()
        with mock.patch.object(inklur.gmail_engine, "send_email_direct") as sender:
            response = self.client.post("/api/send-email", json={
                "to_email": "bob@example.com",
                "subject": "Hi",
                "body": "Hello",
            })
        self.assertEqual(response.status_code, 403)
        sender.assert_not_called()

    def test_email_approval_rejects_changed_content(self):
        self.signup_and_login()
        content = {
            "to_email": "bob@example.com",
            "subject": "Approved subject",
            "body": "Approved body",
            "email_id": None,
        }
        approval = self.client.post("/api/approve-email-send", json=content)
        self.assertEqual(approval.status_code, 200)
        approval_id = approval.get_json()["approval_id"]

        changed = dict(content)
        changed["body"] = "Changed after approval"
        with mock.patch.object(inklur.gmail_engine, "send_email_direct") as sender:
            response = self.client.post("/api/send-email", json={
                **changed, "approval_id": approval_id,
            })
        self.assertEqual(response.status_code, 403)
        sender.assert_not_called()

    def test_email_approval_can_only_be_used_once(self):
        self.signup_and_login()
        content = {
            "to_email": "bob@example.com",
            "subject": "One-time test",
            "body": "Test body",
            "email_id": None,
        }
        approval = self.client.post("/api/approve-email-send", json=content)
        self.assertEqual(approval.status_code, 200)
        approval_id = approval.get_json()["approval_id"]

        with mock.patch.object(
            inklur.gmail_engine,
            "send_email_direct",
            return_value={"status": "success"},
        ) as sender:
            first = self.client.post("/api/send-email", json={
                **content, "approval_id": approval_id,
            })
            second = self.client.post("/api/send-email", json={
                **content, "approval_id": approval_id,
            })

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 409)
        self.assertEqual(sender.call_count, 1)


    def test_execute_saves_workflow_plan_privately(self):
        self.signup_and_login()

        prompt = (
            "Open https://example.com and read the page title."
        )

        expected_plan = [
            {
                "goal": "Open the requested website",
                "action": "navigate",
                "expected_page": "Example website",
                "target_description": "User-requested URL",
                "success_condition": "Website is loaded",
                "user_input_type": "none",
                "requires_user_input": False,
            }
        ]

        fake_ai_response = {
            "action_required": True,
            "action_title": "Review browser task",
            "parameters": [],
            "actions": [],
            "workflow_plan": expected_plan,
        }

        with mock.patch.object(
            inklur,
            "call_llm_json",
            return_value=(fake_ai_response, None),
        ) as ai_call:
            response = self.client.post(
                "/api/execute",
                json={"prompt": prompt, "automation_mode": "browser"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        self.assertTrue(response.get_json()["action_required"])
        ai_call.assert_called_once()

        response_data = response.get_json()
        self.assertNotIn("workflow_plan", response_data)
        self.assertNotIn(
            "workflow_plan",
            response_data["parsed_action"],
        )

        approval_id = response_data["approval_id"]
        self.assertTrue(approval_id)

        with inklur.connect_db() as connection:
            row = connection.execute(
                """
                SELECT action_json, status
                FROM pending_approvals
                WHERE approval_id = ?
                """,
                (approval_id,),
            ).fetchone()

        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "pending")

        saved_action = json.loads(row["action_json"])
        self.assertNotIn("workflow_plan", saved_action)

        execution_context = saved_action.get("_execution_context", {})
        self.assertEqual(
            execution_context.get("workflow_plan"),
            expected_plan,
        )
        self.assertEqual(
            execution_context.get("task_prompt"),
            prompt,
        )

    def test_unknown_endpoint_returns_json(self):
        response = self.client.get("/api/does-not-exist")
        self.assertEqual(response.status_code, 404)
        self.assertFalse(response.get_json()["success"])


if __name__ == "__main__":
    unittest.main(verbosity=2)