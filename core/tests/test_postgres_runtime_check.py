import json
from io import StringIO
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.test import SimpleTestCase

from core.management.commands import check_postgres_runtime


class PostgresRuntimeCheckTests(SimpleTestCase):
    def test_refuses_sqlite_and_postgres_without_hostname_verification_before_connecting(self):
        for vendor, parameters in (("sqlite", {}), ("postgresql", {"sslmode": "require", "host": "db", "user": "app"}),
                                   ("postgresql", {"sslmode": "verify-full", "host": "/run/postgresql", "user": "app"})):
            with self.subTest(vendor=vendor, parameters=parameters):
                connection = Mock(vendor=vendor)
                connection.get_connection_params.return_value = parameters
                with patch.object(check_postgres_runtime.transaction, "atomic") as atomic:
                    self.assertEqual(check_postgres_runtime.check_connection(connection),
                                     ({"postgresql_verify_full": False}, {}))
                atomic.assert_not_called()

    def test_refuses_an_existing_transaction(self):
        connection = Mock(vendor="postgresql", in_atomic_block=True)
        connection.get_connection_params.return_value = {"sslmode": "verify-full", "host": "db", "user": "app"}
        with patch.object(check_postgres_runtime.transaction, "atomic") as atomic:
            result, _ = check_postgres_runtime.check_connection(connection)
        self.assertFalse(result["standalone_transaction"])
        atomic.assert_not_called()

    def test_database_driver_failure_is_reported_without_details(self):
        connection = Mock(vendor="postgresql", in_atomic_block=False, connection=None)
        connection.get_connection_params.return_value = {"sslmode": "verify-full", "host": "db", "user": "app"}
        output = StringIO()
        with (patch.object(check_postgres_runtime, "connections", {"default": connection}),
              patch.object(check_postgres_runtime.transaction, "atomic",
                           side_effect=DatabaseError("sensitive driver diagnostics")),
              self.assertRaises(CommandError) as error):
            call_command("check_postgres_runtime", stdout=output)
        self.assertNotIn("sensitive driver", str(error.exception) + output.getvalue())
        report = json.loads(output.getvalue())
        self.assertEqual((report["status"], report["failures"]), ("failed", ["database_query"]))
        self.assertFalse(report["production_ready"])
