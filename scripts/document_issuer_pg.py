"""Hash-only reconciliation for additive PostgreSQL migrations."""
import inspect
import json
from scripts.document_issuer_migration_check import MODELS


def snapshot_connection(connection):
    import hashlib
    from psycopg import sql

    result = {'tables': {}, 'sequences': {}}
    with connection.cursor() as cursor:
        cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        tables = [row[0] for row in cursor.fetchall()]
        for table in tables:
            cursor.execute("""SELECT a.attname FROM pg_index i
                            JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=ANY(i.indkey)
                            WHERE i.indrelid=%s::regclass AND i.indisprimary""", [table])
            primary_key = cursor.fetchone()[0]
            cursor.execute(sql.SQL('SELECT * FROM {} LIMIT 0').format(sql.Identifier(table)))
            columns = [definition.name for definition in cursor.description]
            cursor.execute(sql.SQL('SELECT {},row_to_json(t)::text FROM {} t ORDER BY {}')
                           .format(sql.Identifier(primary_key), sql.Identifier(table), sql.Identifier(primary_key)))
            rows = {str(pk): hashlib.sha256(data.encode()).hexdigest() for pk, data in cursor.fetchall()}
            result['tables'][table] = {'columns': columns, 'rows': rows}
        cursor.execute("SELECT sequencename FROM pg_sequences WHERE schemaname='public' ORDER BY sequencename")
        for name, in cursor.fetchall():
            cursor.execute(sql.SQL('SELECT last_value,is_called FROM {}').format(sql.Identifier(name)))
            result['sequences'][name] = list(cursor.fetchone())
    return result


def snapshot(directory):
    from scripts.verify_staging_backup import shell
    code = inspect.getsource(snapshot_connection) + '''
import json
from django.db import connection
print('RAW:'+json.dumps(snapshot_connection(connection),sort_keys=True))
'''
    return json.loads(next(line.removeprefix('RAW:') for line in shell(directory,code).splitlines() if line.startswith('RAW:')))


def compare_snapshots(old, current, models):
    new_tables={'core_'+name for name in models}
    assert set(current['tables'])==set(old['tables'])|new_tables
    assert all(not current['tables'][name]['rows'] for name in new_tables)
    changes={}
    for table,before in old['tables'].items():
        after=current['tables'][table]
        assert before['columns']==after['columns'],'Old columns changed'
        assert all(after['rows'].get(pk)==value for pk,value in before['rows'].items()),'Old PostgreSQL row changed: '+table
        additions=set(after['rows'])-set(before['rows'])
        expected={'django_migrations':1,'django_content_type':len(models),'auth_permission':4*len(models)}.get(table,0)
        assert len(additions)==expected,'Unexpected PostgreSQL rows: '+table
        changes[table]=len(additions)
    for sequence,before in old['sequences'].items():
        extra=changes.get(sequence.removesuffix('_id_seq'),0)
        assert current['sequences'][sequence]==([before[0]+extra,True] if extra else before),'Old sequence changed: '+sequence
    new_sequences=set(current['sequences'])-set(old['sequences'])
    assert new_sequences=={table+'_id_seq' for table in new_tables}
    assert all(current['sequences'][name]==[1,False] for name in new_sequences)
    metadata_tables = ('django_migrations', 'django_content_type', 'auth_permission')
    return {table: sorted(set(current['tables'][table]['rows']) - set(old['tables'][table]['rows']))
            for table in metadata_tables}


def check_metadata(connection, ids, models, migration):
    with connection.cursor() as cursor:
        cursor.execute('SELECT app,name FROM django_migrations WHERE id=ANY(%s)', [[int(v) for v in ids['django_migrations']]])
        assert cursor.fetchall() == [('core', migration)]
        cursor.execute('SELECT app_label,model FROM django_content_type WHERE id=ANY(%s)',
                       [[int(v) for v in ids['django_content_type']]])
        assert set(cursor.fetchall()) == {('core', name) for name in models}
        cursor.execute('''SELECT c.app_label,c.model,p.codename FROM auth_permission p
                         JOIN django_content_type c ON c.id=p.content_type_id WHERE p.id=ANY(%s)''',
                       [[int(v) for v in ids['auth_permission']]])
        assert set(cursor.fetchall()) == {('core', name, verb+'_'+name)
                                         for name in models for verb in ('add', 'change', 'delete', 'view')}


def reconcile(directory,old,*,models=MODELS,migration='0015_document_issuers'):
    from scripts.verify_staging_backup import shell
    ids = compare_snapshots(old, snapshot(directory), models)
    code = inspect.getsource(check_metadata) + f'''
from django.db import connection
check_metadata(connection, {ids!r}, {sorted(models)!r}, {migration!r})
print('PASS: exact new metadata identities')
'''
    assert 'PASS:' in shell(directory,code)
    table_key='new_issuer_tables_empty' if migration=='0015_document_issuers' else 'new_tables_empty'
    return {'status':'passed','old_rows_and_columns_unchanged':True,table_key:len(models),
        'expected_django_metadata_additions':True,'old_sequences_preserved_except_expected_metadata':True,'production_ready':False}
