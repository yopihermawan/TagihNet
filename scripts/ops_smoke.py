"""Operations fault injection only on disposable stacks owned by the recovery verifier."""
import json
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

from core.backup_archive import generate_key, read_key, verify_archive
from scripts import staging_lab as lab, staging_ops as ops
from scripts.staging_lab import compose, docker, manifest, resume_workers


def wait_ok(directory,timeout=20):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        report=ops.tick(directory)
        if report['status']=='ok':return report
        time.sleep(.5)
    raise AssertionError('Operations did not recover: '+json.dumps(report['issues']))


def verify_source(directory):
    wait_ok(directory)
    # Stop the actual worker loop, not the container: Docker still reports Running.
    def signal_worker(name):
        compose(directory,'exec','-T','billing-worker','python','-c',
            "import json,os,signal; from pathlib import Path; "
            "pid=json.loads(Path('/tmp/tagihnet-heartbeats/billing.json').read_text())['pid']; "
            "assert Path('/proc/'+str(pid)+'/cmdline').read_bytes().split(bytes([0]))[1:3]==[b'manage.py',b'run_billing_worker']; "
            f"os.kill(pid,signal.{name})",capture=True,timeout=10)
    ops.configure(directory,heartbeat_max_age=15)
    signal_worker('SIGSTOP')
    try:
        time.sleep(16)
        report=ops.tick(directory)
        assert report['checks']['billing-worker']['status']=='running'
        assert {'code':'heartbeat_stale','severity':'critical','component':'billing-worker'} in report['issues']
        again=ops.tick(directory)
        assert again['status']=='critical'
    finally:signal_worker('SIGCONT')
    wait_ok(directory)
    events=[json.loads(line) for line in (directory/'ops/events.jsonl').read_text().splitlines()]
    assert [e['event'] for e in events if e['component']=='billing-worker' and e['code']=='heartbeat_stale']==['raised','resolved']
    print('PASS: running but stalled worker detected by loop heartbeat; resume clears alert without duplicate events.',flush=True)

    keyfile=directory/'secrets/ops-test-key.json';generate_key(keyfile)
    ops.configure(directory,backup_enabled=True,backup_key_file=str(keyfile),check_interval=5)
    report=ops.tick(directory)
    assert report['status']=='ok'
    archive=Path(report['backup']['last_archive']);verify_archive(archive,read_key(keyfile))
    prior=list(archive.parent.glob('*.tnbk'))
    assert ops.tick(directory)['status']=='ok' and list(archive.parent.glob('*.tnbk'))==prior
    # Missing newest archive is an actionable failure, not an implicit new snapshot/reset.
    archive.rename(archive.with_suffix('.retained'))
    try:assert any(i['code']=='backup_missing' for i in ops.tick(directory)['issues'])
    finally:archive.with_suffix('.retained').rename(archive)
    wait_ok(directory)
    previous=ops.read_json(directory/'ops/status.json')['checked_at']
    first=ops.start(directory)
    try:
        assert ops.start(directory)['pid']==first['pid'] and ops.watcher(directory)
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            current = ops.monitor(directory)
            if current['status'] == 'ok' and current['checked_at'] > previous:
                break
            time.sleep(.2)
        else:raise AssertionError('Watcher produced no report')
    finally:
        assert ops.stop(directory)
        deadline=time.monotonic()+20
        while ops.watcher(directory) and time.monotonic()<deadline:time.sleep(.1)
        assert not ops.watcher(directory)
    cached = ops.status(directory)
    stopped = ops.monitor(directory)
    assert cached['report_fresh'] and cached['status'] == 'ok'
    assert not stopped['report_fresh'] and stopped['status'] == 'critical' and stopped['issues'] == ['watcher_stopped']
    # Pause a real service; no automatic restart or unpause is performed by the monitor.
    container=compose(directory,'ps','--quiet','reminder-worker',capture=True).stdout.strip()
    docker('pause',container,capture=True)
    try:assert any(i['code']=='service_paused' and i['component']=='reminder-worker' for i in ops.tick(directory)['issues'])
    finally:docker('unpause',container,capture=True)
    wait_ok(directory)
    # Reports and local event logs must never contain fixture credentials or encryption keys.
    public = b''.join((directory / 'ops' / name).read_bytes() for name in ('status.json', 'watcher-status.json', 'events.jsonl'))
    for path in (directory/'secrets').iterdir():
        if path.is_file():assert path.read_bytes().strip() not in public
    print('PASS: periodic encrypted archive authenticated, no early duplicate, missing archive/paused service detected, private events and watcher start/idempotence/stop.',flush=True)
    print('PASS: watcher monitor requires a verified running process and its own recent report.', flush=True)


def verify_recovery(directory):
    report=wait_ok(directory)
    assert report['status']=='ok' and report['workers_held'] and not report['backup']['enabled']
    assert report['metrics']['billing_due']==1 and report['metrics']['billing_age']==0
    assert all(report['checks'][name]['status']=='held' for name in ops.WORKERS)
    assert not (directory/'ops/backup.json').exists()
    print('PASS: recovered stack reports held workers without starting them, querying only aggregate counters; backups remain opt-in.',flush=True)


RESUME_STATE = '''
import json
from django.conf import settings
from django.db import connection, transaction
from core.billing_scheduler import next_month
from core.models import AuditEvent, BillingScheduleRun, Invoice, NetworkJob, PaymentReversal, Reminder

assert settings.SIMULATION
with transaction.atomic():
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
    invoice = Invoice.objects.filter(customer__username='restore-1').earliest('period')
    run = BillingScheduleRun.objects.get(schedule__tenant_id=invoice.tenant_id, period=next_month(invoice.period))
    batch = run.batch
    item = batch.items.get(customer=invoice.customer)
    reminder = Reminder.objects.get(kind='sla', ticket__customer=invoice.customer)
    audits = AuditEvent.objects.filter(tenant_id=invoice.tenant_id)
    result = {
        'billing': [batch.status, item.status, Invoice.objects.filter(customer=invoice.customer, period=batch.period).count(),
                    audits.filter(action='invoice.issued', target=str(item.invoice_id), correlation_id=batch.correlation_id).count(),
                    audits.filter(action='billing.completed', target=str(batch.pk)).count()],
        'network': list(NetworkJob.objects.filter(customer=invoice.customer).order_by('pk').values_list('pk', 'status', 'attempts')),
        'network_audits': audits.filter(action='network.confirmed', target=str(invoice.customer_id)).count(),
        'reminder': [reminder.status, reminder.attempts, audits.filter(action='reminder.simulated', target=str(reminder.pk)).count()],
        'ledger': [invoice.balance, list(invoice.payments.order_by('pk').values_list('pk', 'amount')),
                   list(PaymentReversal.objects.filter(payment__invoice=invoice).order_by('pk').values_list('pk', 'payment_id'))],
    }
print('RESUME_STATE:'+json.dumps(result))
'''


def resume_state(directory, shell):
    return json.loads(next(line.removeprefix('RESUME_STATE:') for line in shell(directory, RESUME_STATE).splitlines()
                           if line.startswith('RESUME_STATE:')))


def wait_for_resumed_workers(directory, since):
    deadline = time.monotonic() + 45
    issues = []
    while time.monotonic() < deadline:
        report = ops.check(directory)
        issues = report['issues']
        checks = report['checks']
        beats = [checks.get(name, {}).get('heartbeat_at') for name in ops.WORKERS]
        if (report['status'] == 'ok' and not report['workers_held']
                and all(beat is not None and beat > since for beat in beats)
                and not any(report['metrics'][role + '_due'] for role in ops.WORKERS.values())):
            return
        time.sleep(0.5)
    raise AssertionError('Resumed worker queues did not settle: ' + json.dumps(issues))


def verify_partial_resume(directory):
    start = ('up', '--detach', '--no-build')
    worker = lab.WORKER_SERVICES[0]

    def start_one_worker(target, *arguments, **options):
        if target == directory and arguments == (*start, *lab.WORKER_SERVICES):
            compose(target, *start, worker, **options)
            assert lab.running_workers(target) == {worker}
            raise subprocess.CalledProcessError(37, 'fixture worker startup')
        return compose(target, *arguments, **options)

    with patch.object(lab, 'compose', side_effect=start_one_worker):
        try:
            resume_workers(directory, capture=True)
        except subprocess.CalledProcessError as error:
            assert error.returncode == 37
        else:
            raise AssertionError('Partial worker startup unexpectedly succeeded')
    report = wait_ok(directory)
    assert report['workers_held'] and not lab.running_workers(directory)
    assert report['checks']['https']['status'] == 'ok'
    print('PASS: a partial worker startup returned the disposable project to hold while HTTPS stayed healthy.', flush=True)


def verify_resume(directory, shell):
    assert manifest(directory)['recovery_pending'] is True
    before = resume_state(directory, shell)
    assert before['billing'] == ['queued', 'pending', 0, 0, 0]
    assert before['reminder'] == ['pending', 0, 0] and before['network_audits'] == 0
    assert len(before['network']) == 3 and all(job[1:] == ['pending', 0] for job in before['network'])

    verify_partial_resume(directory)
    since = time.time()
    resume_workers(directory, capture=True)
    wait_for_resumed_workers(directory, since)
    after = resume_state(directory, shell)
    assert after['billing'] == ['completed', 'created', 1, 1, 1]
    assert after['reminder'] == ['simulated', 1, 1]
    assert after['network'] == [[job[0], 'confirmed', 1] for job in before['network']]
    assert after['network_audits'] == 3 and after['ledger'] == before['ledger']

    resume_workers(directory, capture=True)
    wait_for_resumed_workers(directory, time.time())
    assert resume_state(directory, shell) == after
    print('PASS: explicit resume drained recovered fixture work and repeating it preserved outcomes and the original invoice ledger.', flush=True)
    return {'invoices': after['billing'][2], 'sla_reminders': after['reminder'][1],
            'network_jobs': len(after['network']), 'partial_start_reheld': True, 'repeat_unchanged': True}
