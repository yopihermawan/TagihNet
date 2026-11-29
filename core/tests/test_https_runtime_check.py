import json
import ssl
from http.client import HTTPMessage
from unittest.mock import patch

from django.test import SimpleTestCase

from scripts import check_https_runtime as runtime


def headers(values):
    result = HTTPMessage()
    for name, value in values.items():
        result[name] = value
    return result


LOGIN = {
    "Content-Type": "text/html; charset=utf-8",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; object-src 'none'; "
                               "frame-ancestors 'none'; form-action 'self'",
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Set-Cookie": "csrftoken=fixture-only; Path=/; SameSite=Lax; Secure",
}
FORM = b'<input type="hidden" name="csrfmiddlewaretoken" value="fixture">'


class HTTPSRuntimeCheckTests(SimpleTestCase):
    def test_checks_live_paths_in_production_order_without_echoing_values(self):
        health = headers({"Content-Type": "application/json"})
        body = b'{"status":"ok","mode":"integrations-disabled"}'
        with patch.object(runtime, "fetch", side_effect=[
            (200, health, body, "TLSv1.3"), (200, headers(LOGIN), FORM, "TLSv1.3"),
        ]) as request:
            result = runtime.check_https("billing.example.test")
        self.assertEqual(result["status"], "passed")
        self.assertFalse(result["production_ready"])
        self.assertEqual([call.args[3] for call in request.call_args_list], ["/health/", "/login/"])
        context = request.call_args.args[0]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertNotIn("fixture-only", json.dumps(result))
        self.assertNotIn("billing.example.test", json.dumps(result))

    def test_rejects_wrong_health_mode_oversize_body_and_redirect(self):
        health = headers({"Content-Type": "application/json"})
        body = b'{"status":"ok","mode":"simulation"}'
        self.assertTrue(runtime.health_is_ready(200, health, body, "simulation"))
        self.assertFalse(runtime.health_is_ready(200, health, body, "integrations-disabled"))
        self.assertFalse(runtime.health_is_ready(302, health, body, "simulation"))
        self.assertFalse(runtime.health_is_ready(200, health, body + b" " * runtime.HEALTH_LIMIT, "simulation"))
        self.assertFalse(runtime.login_checks(302, headers(LOGIN), FORM, "production")["login_form"])

    def test_profile_headers_and_secure_cookie_fail_closed(self):
        staging = headers({**LOGIN, "Strict-Transport-Security": "max-age=3600"})
        self.assertTrue(all(runtime.login_checks(200, staging, FORM, "staging").values()))
        self.assertFalse(runtime.login_checks(200, staging, FORM, "production")["hsts"])
        self.assertFalse(runtime.login_checks(200, headers(LOGIN), FORM, "staging")["hsts"])
        altered = headers({
            **LOGIN, "Content-Security-Policy": LOGIN["Content-Security-Policy"] + "; script-src *",
            "Set-Cookie": "csrftoken=fixture-only; SameSite=Lax",
        })
        altered.add_header("Strict-Transport-Security", "max-age=0")
        report = runtime.login_checks(200, altered, FORM, "production")
        self.assertFalse(report["login_csrf_cookie"])
        self.assertFalse(report["hsts"])
        self.assertFalse(report["content_security_policy"])

    def test_certificate_failure_is_sanitized_and_stops_requests(self):
        with patch.object(runtime, "fetch", side_effect=ssl.SSLCertVerificationError("private certificate error")) as request:
            report = runtime.check_https("billing.example.test")
        self.assertEqual(report["failures"], ["tls_certificate"])
        self.assertNotIn("private certificate error", json.dumps(report))
        request.assert_called_once()

    def test_invalid_target_refuses_before_fetch(self):
        with patch.object(runtime, "fetch") as request:
            with self.assertRaises(ValueError):
                runtime.check_https("https://billing.example.test")
            with self.assertRaises(ValueError):
                runtime.check_https("billing.example.test", 65536)
        request.assert_not_called()
