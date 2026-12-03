
import uuid

from unittest.mock import patch

import pytest

from django.db import transaction

from apps.notifications.delivery import (
    NotificationDeliveryError,
    build_notification_message,
    get_notification_message_id,
    send_notification,
)
from apps.notifications.models import EmailNotification
from apps.notifications.queue import (
    claim_next_notification,
)


pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def notification():
    return EmailNotification.objects.create(
        ticket_number=1,
        event=EmailNotification.Event.TICKET_CREATED,
        recipient="it@example.com",
        subject="Leovit — новая заявка №1",
        body="Тестовое уведомление о создании заявки.",
        deduplication_key=(
            f"test:delivery:{uuid.uuid4()}"
        ),
    )


@pytest.fixture
def claimed_notification(notification):
    claimed = claim_next_notification()

    assert claimed.pk == notification.pk

    return claimed


def test_message_contains_recipient(notification):
    message = build_notification_message(
        notification
    )

    assert message.to == [
        notification.recipient
    ]


def test_message_contains_subject(notification):
    message = build_notification_message(
        notification
    )

    assert message.subject == notification.subject


def test_message_contains_body(notification):
    message = build_notification_message(
        notification
    )

    assert message.body == notification.body


def test_message_uses_default_sender(
    notification,
    settings,
):
    settings.DEFAULT_FROM_EMAIL = (
        "Leovit Portal <portal@example.com>"
    )

    message = build_notification_message(
        notification
    )

    assert message.from_email == (
        settings.DEFAULT_FROM_EMAIL
    )


def test_message_contains_message_id(notification):
    message = build_notification_message(
        notification
    )

    message_id = (
        message.extra_headers["Message-ID"]
    )

    assert message_id.startswith(
        "<notification-"
    )

    assert message_id.endswith(
        "@cp.leovit.ru>"
    )


def test_message_id_is_stable(notification):
    first = get_notification_message_id(
        notification
    )

    notification.attempts = 2
    notification.processing_token = uuid.uuid4()

    second = get_notification_message_id(
        notification
    )

    assert first == second


def test_different_notifications_have_different_message_ids(
    notification,
):
    another = EmailNotification.objects.create(
        ticket_number=2,
        event=EmailNotification.Event.TICKET_CREATED,
        recipient="it@example.com",
        subject="Другое уведомление",
        body="Другой текст.",
        deduplication_key=(
            f"test:delivery:{uuid.uuid4()}"
        ),
    )

    assert (
        get_notification_message_id(notification)
        != get_notification_message_id(another)
    )


def test_claimed_notification_can_be_sent(
    claimed_notification,
    mailoutbox,
):
    result = send_notification(
        claimed_notification
    )

    assert result == 1
    assert len(mailoutbox) == 1


def test_sent_email_contains_expected_data(
    claimed_notification,
    mailoutbox,
):
    send_notification(
        claimed_notification
    )

    message = mailoutbox[0]

    assert message.to == [
        claimed_notification.recipient
    ]

    assert (
        message.subject
        == claimed_notification.subject
    )

    assert (
        message.body
        == claimed_notification.body
    )


def test_mime_message_contains_stable_message_id(
    claimed_notification,
    mailoutbox,
):
    send_notification(
        claimed_notification
    )

    mime_message = mailoutbox[0].message()

    assert mime_message["Message-ID"] == (
        get_notification_message_id(
            claimed_notification
        )
    )


def test_send_does_not_change_queue_status(
    claimed_notification,
):
    send_notification(
        claimed_notification
    )

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.status
        == EmailNotification.Status.PROCESSING
    )

    assert claimed_notification.attempts == 1
    assert claimed_notification.sent_at is None


def test_pending_notification_cannot_be_sent(
    notification,
    mailoutbox,
):
    with pytest.raises(
        NotificationDeliveryError,
        match="PROCESSING",
    ):
        send_notification(notification)

    assert len(mailoutbox) == 0


def test_notification_without_token_cannot_be_sent(
    claimed_notification,
    mailoutbox,
):
    claimed_notification.processing_token = None

    with pytest.raises(
        NotificationDeliveryError,
        match="идентификатор обработки",
    ):
        send_notification(
            claimed_notification
        )

    assert len(mailoutbox) == 0


def test_notification_without_recipient_cannot_be_sent(
    claimed_notification,
    mailoutbox,
):
    claimed_notification.recipient = ""

    with pytest.raises(
        NotificationDeliveryError,
        match="получатель",
    ):
        send_notification(
            claimed_notification
        )

    assert len(mailoutbox) == 0


def test_stale_processing_token_prevents_sending(
    claimed_notification,
    mailoutbox,
):
    EmailNotification.objects.filter(
        pk=claimed_notification.pk,
    ).update(
        processing_token=uuid.uuid4(),
    )

    with pytest.raises(
        NotificationDeliveryError,
        match="не принадлежит",
    ):
        send_notification(
            claimed_notification
        )

    assert len(mailoutbox) == 0


def test_backend_zero_result_is_error(
    claimed_notification,
):
    with patch(
        "apps.notifications.delivery.EmailMessage.send",
        return_value=0,
    ) as mocked_send:
        with pytest.raises(
            NotificationDeliveryError,
            match="не подтвердил",
        ):
            send_notification(
                claimed_notification
            )

    mocked_send.assert_called_once_with(
        fail_silently=False,
    )


def test_backend_exception_is_propagated(
    claimed_notification,
):
    with patch(
        "apps.notifications.delivery.EmailMessage.send",
        side_effect=OSError(
            "Exchange unavailable"
        ),
    ):
        with pytest.raises(
            OSError,
            match="Exchange unavailable",
        ):
            send_notification(
                claimed_notification
            )

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.status
        == EmailNotification.Status.PROCESSING
    )

    assert claimed_notification.attempts == 1


def test_sending_inside_transaction_is_forbidden(
    claimed_notification,
    mailoutbox,
):
    with transaction.atomic():
        with pytest.raises(
            NotificationDeliveryError,
            match="внутри транзакции",
        ):
            send_notification(
                claimed_notification
            )

    assert len(mailoutbox) == 0
