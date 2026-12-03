
from configparser import ConfigParser
from pathlib import Path
from shlex import split

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]

SYSTEMD_DIR = PROJECT_ROOT / "deploy" / "systemd"

SERVICE_NAME = "leovit-portal-notifications.service"

TIMER_NAME = "leovit-portal-notifications.timer"

SERVICE_PATH = SYSTEMD_DIR / SERVICE_NAME

TIMER_PATH = SYSTEMD_DIR / TIMER_NAME

CLEANUP_SERVICE_PATH = (
    SYSTEMD_DIR / "leovit-portal-cleanup.service"
)


def read_unit(path):
    parser = ConfigParser(
        interpolation=None,
        strict=False,
    )

    parser.optionxform = str

    with path.open(
        encoding="utf-8",
    ) as file:
        parser.read_file(file)

    return parser


@pytest.fixture
def service():
    return read_unit(SERVICE_PATH)


@pytest.fixture
def timer():
    return read_unit(TIMER_PATH)


@pytest.fixture
def cleanup_service():
    return read_unit(CLEANUP_SERVICE_PATH)


def test_service_file_exists():
    assert SERVICE_PATH.is_file()


def test_timer_file_exists():
    assert TIMER_PATH.is_file()


def test_service_has_required_sections(service):
    assert service.has_section("Unit")
    assert service.has_section("Service")


def test_timer_has_required_sections(timer):
    assert timer.has_section("Unit")
    assert timer.has_section("Timer")
    assert timer.has_section("Install")


def test_service_is_oneshot(service):
    assert service["Service"]["Type"] == "oneshot"


def test_service_does_not_run_as_root(service):
    assert service["Service"]["User"] == "leovit-portal"

    assert service["Service"]["Group"] == "leovit-portal"


@pytest.mark.parametrize(
    "option",
    [
        "User",
        "Group",
        "WorkingDirectory",
    ],
)
def test_service_matches_existing_cleanup_environment(
    service,
    cleanup_service,
    option,
):
    assert (
        service["Service"][option]
        == cleanup_service["Service"][option]
    )


def test_service_uses_correct_working_directory(service):
    assert (
        service["Service"]["WorkingDirectory"]
        == "/var/www/corporate_portal"
    )


def test_service_uses_correct_python(service):
    command = split(
        service["Service"]["ExecStart"]
    )

    assert command[0] == (
        "/var/www/corporate_portal/.venv/bin/python"
    )


def test_service_uses_correct_manage_py(service):
    command = split(
        service["Service"]["ExecStart"]
    )

    assert command[1] == (
        "/var/www/corporate_portal/manage.py"
    )


def test_service_uses_notification_command(service):
    command = split(
        service["Service"]["ExecStart"]
    )

    assert command[2] == "process_notification_queue"


def test_service_uses_processing_limit(service):
    command = split(
        service["Service"]["ExecStart"]
    )

    index = command.index("--limit")

    assert command[index + 1] == "10"


def test_service_uses_recovery_limit(service):
    command = split(
        service["Service"]["ExecStart"]
    )

    index = command.index("--recovery-limit")

    assert command[index + 1] == "100"


def test_service_does_not_use_dry_run(service):
    command = split(
        service["Service"]["ExecStart"]
    )

    assert "--dry-run" not in command


def test_service_uses_production_settings():
    content = SERVICE_PATH.read_text(
        encoding="utf-8",
    )

    assert (
        "Environment=DJANGO_SETTINGS_MODULE="
        "config.settings.production"
        in content.splitlines()
    )


def test_service_uses_unbuffered_python():
    content = SERVICE_PATH.read_text(
        encoding="utf-8",
    )

    assert (
        "Environment=PYTHONUNBUFFERED=1"
        in content.splitlines()
    )


def test_service_waits_for_network(service):
    assert (
        "network-online.target"
        in service["Unit"]["Wants"].split()
    )

    assert (
        "network-online.target"
        in service["Unit"]["After"].split()
    )


def test_service_starts_after_postgresql(service):
    assert (
        "postgresql.service"
        in service["Unit"]["After"].split()
    )


def test_service_has_execution_timeout(service):
    assert (
        service["Service"]["TimeoutStartSec"]
        == "600"
    )


def test_service_has_stop_timeout(service):
    assert (
        service["Service"]["TimeoutStopSec"]
        == "15"
    )


@pytest.mark.parametrize(
    ("option", "expected"),
    [
        ("UMask", "0077"),
        ("NoNewPrivileges", "true"),
        ("PrivateTmp", "true"),
    ],
)
def test_service_security_options(
    service,
    option,
    expected,
):
    assert (
        service["Service"][option]
        == expected
    )


@pytest.mark.parametrize(
    "option",
    [
        "StandardOutput",
        "StandardError",
    ],
)
def test_service_uses_journal(service, option):
    assert service["Service"][option] == "journal"


def test_service_has_syslog_identifier(service):
    assert (
        service["Service"]["SyslogIdentifier"]
        == "leovit-portal-notifications"
    )


def test_service_has_no_automatic_restart(service):
    assert (
        service["Service"].get("Restart", "no")
        == "no"
    )


def test_service_does_not_remain_active(service):
    assert (
        service["Service"].get(
            "RemainAfterExit",
            "no",
        )
        == "no"
    )


def test_timer_starts_after_boot(timer):
    assert timer["Timer"]["OnBootSec"] == "60s"


def test_timer_waits_after_service_completion(timer):
    assert (
        timer["Timer"]["OnUnitInactiveSec"]
        == "30s"
    )


def test_timer_has_no_active_interval(timer):
    assert (
        "OnUnitActiveSec"
        not in timer["Timer"]
    )


def test_timer_has_no_calendar_schedule(timer):
    assert (
        "OnCalendar"
        not in timer["Timer"]
    )


def test_timer_accuracy(timer):
    assert timer["Timer"]["AccuracySec"] == "1s"


def test_timer_references_correct_service(timer):
    assert timer["Timer"]["Unit"] == SERVICE_NAME


def test_timer_is_enabled_at_boot(timer):
    assert (
        timer["Install"]["WantedBy"]
        == "timers.target"
    )
