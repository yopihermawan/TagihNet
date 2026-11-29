"""Read-only PostgreSQL release checks using the application's configured role."""
import json

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connections, transaction
from django.db.migrations.exceptions import InconsistentMigrationHistory
from django.db.migrations.executor import MigrationExecutor

from config.deployment import valid_network_host


ROLE_CHECK = """
SELECT current_setting('transaction_read_only') = 'on',
       EXISTS (SELECT 1 FROM pg_stat_ssl WHERE pid = pg_backend_pid() AND ssl),
       current_user = %s AND session_user = %s,
       NOT EXISTS (
           SELECT 1 FROM pg_roles AS role
           WHERE pg_has_role(role.oid, 'MEMBER')
             AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
                  OR rolname IN ('pg_read_all_data', 'pg_write_all_data', 'pg_read_server_files',
                                 'pg_write_server_files', 'pg_execute_server_program'))
       ),
       current_schema() IS NOT NULL
           AND NOT has_database_privilege(current_database(), 'CREATE')
           AND NOT has_schema_privilege(current_schema(), 'CREATE')
           AND NOT EXISTS (
               SELECT 1 FROM pg_database
               WHERE datname = current_database() AND pg_has_role(datdba, 'MEMBER')
           )
"""

TABLE_CHECK = """
SELECT count(*),
       bool_and(has_table_privilege(oid, 'SELECT')),
       bool_and(NOT pg_has_role(relowner, 'MEMBER'))
FROM pg_class
WHERE relkind IN ('r', 'p') AND pg_table_is_visible(oid) AND relname = ANY(%s)
"""


def managed_tables():
    return sorted({model._meta.db_table for model in apps.get_models(include_auto_created=True)
                   if model._meta.managed and not model._meta.proxy and not model._meta.swapped})


def check_connection(connection):
    checks = {"postgresql_verify_full": False}
    if connection.vendor != "postgresql":
        return checks, {}
    try:
        parameters = connection.get_connection_params()
    except (ImproperlyConfigured, ValueError):
        return checks, {}
    host = parameters.get("host", "")
    user = parameters.get("user", "")
    if parameters.get("sslmode") != "verify-full" or not valid_network_host(host) or not user:
        return checks, {}
    checks["postgresql_verify_full"] = True
    if connection.in_atomic_block or (connection.connection is not None and not connection.autocommit):
        checks["standalone_transaction"] = False
        return checks, {}

    migrations = {}
    names = ("transaction_read_only", "tls_active", "runtime_identity", "restricted_role", "schema_ddl_denied")
    try:
        with transaction.atomic(using=connection.alias):
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                cursor.execute("SET LOCAL statement_timeout = '5s'")
                cursor.execute("SET LOCAL lock_timeout = '5s'")
                cursor.execute(ROLE_CHECK, (user, user))
                checks.update(zip(names, (value is True for value in cursor.fetchone()), strict=True))
                tables = managed_tables()
                cursor.execute(TABLE_CHECK, (tables,))
                count, readable, separated_owner = cursor.fetchone()
            checks["tables_readable"] = count == len(tables) and readable is True
            checks["table_ownership_separated"] = count == len(tables) and separated_owner is True

            executor = MigrationExecutor(connection)
            loader = executor.loader
            try:
                loader.check_consistent_history(connection)
            except InconsistentMigrationHistory:
                checks["migration_history_consistent"] = False
            else:
                checks["migration_history_consistent"] = True
            pending = executor.migration_plan(loader.graph.leaf_nodes())
            applied = set(loader.applied_migrations)
            unknown = applied - loader.disk_migrations.keys()
            migrations = {"applied": len(applied), "pending": len(pending), "unknown": len(unknown)}
            checks["migrations_current"] = not (pending or unknown)
    except DatabaseError:
        checks["database_query"] = False
    return checks, migrations


class Command(BaseCommand):
    help = "Periksa TLS, role runtime, dan migrasi PostgreSQL dalam transaksi baca-saja."
    requires_system_checks = []

    def handle(self, *args, **options):
        checks, migrations = check_connection(connections["default"])
        failures = [name for name, passed in checks.items() if not passed]
        report = {
            "version": 1, "scope": "postgresql_runtime", "production_ready": False,
            "status": "failed" if failures else "passed", "checks": checks,
            "failures": failures, "migrations": migrations,
        }
        self.stdout.write(json.dumps(report, sort_keys=True))
        if failures:
            raise CommandError("Pemeriksaan PostgreSQL gagal. Lihat kode dalam laporan JSON.")
