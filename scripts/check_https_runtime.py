"""Verify the HTTPS health and anonymous login surfaces of a TagihNet deployment."""
import argparse
import json
import ssl
import sys
from contextlib import closing
from http.client import HTTPException, HTTPSConnection
from http.cookies import CookieError, SimpleCookie
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.deployment import valid_network_host

PROFILES = {"staging": ("simulation", 3600), "production": ("integrations-disabled", 31_536_000)}
LOGIN_LIMIT = 128 * 1024
HEALTH_LIMIT = 4096


def fetch(context, hostname, port, path, limit):
    with closing(HTTPSConnection(hostname, port, context=context, timeout=5)) as connection:
        connection.connect()
        version = connection.sock.version()
        connection.request("GET", path, headers={"Connection": "close"})
        with connection.getresponse() as response:
            return response.status, response.headers, response.read(limit + 1), version


def health_is_ready(status, headers, body, mode):
    if status != 200 or headers.get_content_type() != "application/json" or len(body) > HEALTH_LIMIT:
        return False
    try:
        return json.loads(body) == {"status": "ok", "mode": mode}
    except (ValueError, UnicodeError, RecursionError):
        return False


def hsts_matches(headers, min_age, *, subdomains):
    values = headers.get_all("Strict-Transport-Security", [])
    if len(values) != 1:
        return False
    directives = [item.strip().lower() for item in values[0].split(";")]
    ages = [value.strip() for key, _, value in (item.partition("=") for item in directives)
            if key.strip() == "max-age"]
    return (len(ages) == 1 and ages[0].isascii() and ages[0].isdecimal() and len(ages[0]) <= 10
            and int(ages[0]) >= min_age and directives.count("includesubdomains") == int(subdomains))


def csp_matches(headers):
    values = headers.get_all("Content-Security-Policy", [])
    if len(values) != 1:
        return False
    required = {"default-src": "'self'", "script-src": "'self'", "object-src": "'none'",
                "frame-ancestors": "'none'", "form-action": "'self'"}
    directives = [item.split() for item in values[0].split(";")]
    return all([words[1:] for words in directives if words and words[0].lower() == name] == [[value]]
               for name, value in required.items())


def secure_csrf_cookie(headers):
    csrf_cookies = []
    for value in headers.get_all("Set-Cookie", []):
        cookie = SimpleCookie()
        try:
            cookie.load(value)
        except CookieError:
            return False
        if "csrftoken" in cookie:
            csrf_cookies.append(cookie["csrftoken"])
    if len(csrf_cookies) != 1:
        return False
    csrf = csrf_cookies[0]
    return bool(csrf.value and csrf["secure"] and csrf["samesite"].lower() in ("lax", "strict"))


def login_checks(status, headers, body, profile):
    _, min_age = PROFILES[profile]
    cache_directives = {item.strip().lower() for value in headers.get_all("Cache-Control", []) for item in value.split(",")}
    return {
        "login_form": status == 200 and headers.get_content_type() == "text/html"
        and len(body) <= LOGIN_LIMIT and b'name="csrfmiddlewaretoken"' in body,
        "hsts": hsts_matches(headers, min_age, subdomains=profile == "production"),
        "content_security_policy": csp_matches(headers),
        "content_type_options": headers.get_all("X-Content-Type-Options", []) == ["nosniff"],
        "frame_options": headers.get_all("X-Frame-Options", []) == ["DENY"],
        "referrer_policy": headers.get_all("Referrer-Policy", []) == ["same-origin"],
        "login_no_store": "no-store" in cache_directives,
        "login_csrf_cookie": secure_csrf_cookie(headers),
    }


def check_https(hostname, port=443, *, profile="production", ca_file=None):
    if not valid_network_host(hostname) or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Gunakan hostname atau alamat IP dan port 1–65535.")
    if profile not in PROFILES:
        raise ValueError("Profil harus staging atau production.")

    checks = {}
    version = None
    try:
        if ca_file is not None and not Path(ca_file).is_file():
            raise ValueError("CA file unavailable")
        context = ssl.create_default_context(cafile=ca_file)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
    except (OSError, ValueError):
        checks["trust_store"] = False
    else:
        try:
            status, headers, body, version = fetch(context, hostname, port, "/health/", HEALTH_LIMIT)
            checks["tls_certificate"] = True
            checks["health"] = health_is_ready(status, headers, body, PROFILES[profile][0])
            status, headers, body, _ = fetch(context, hostname, port, "/login/", LOGIN_LIMIT)
            checks.update(login_checks(status, headers, body, profile))
        except ssl.SSLCertVerificationError:
            checks["tls_certificate"] = False
        except (OSError, HTTPException):
            checks["https_transport"] = False

    failures = [name for name, passed in checks.items() if not passed]
    return {
        "version": 1, "scope": "https_runtime", "profile": profile, "production_ready": False,
        "status": "failed" if failures else "passed", "checks": checks, "failures": failures, "tls_version": version,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--port", type=int, default=443)
    parser.add_argument("--profile", choices=PROFILES, default="production")
    parser.add_argument("--ca-file", type=Path)
    args = parser.parse_args()
    try:
        report = check_https(args.hostname, args.port, profile=args.profile, ca_file=args.ca_file)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(report, sort_keys=True))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
