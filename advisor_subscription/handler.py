"""AWS Lambda entrypoint for AdvisorSubscription (the only SMTP-sending entrypoint)."""

import logging
from datetime import UTC, datetime
from typing import Any

from advisor_subscription.advisors import build_default_registry
from advisor_subscription.core.config import get_settings
from advisor_subscription.core.email import GmailSMTPSender
from advisor_subscription.core.llm.factory import create_llm_provider
from advisor_subscription.core.plugin import RuntimeContext

logger = logging.getLogger(__name__)

_NO_LLM_JOBS = frozenset({'quarter_reminder'})


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Dispatch an advisor job from an EventBridge/Lambda event and optionally send email."""
    advisor = str(event.get('advisor', 'expense_report'))
    job = str(event.get('job', 'monthly_report'))
    dry_run = event.get('dry_run') is True

    settings = get_settings()
    registry = build_default_registry()
    llm = None if job in _NO_LLM_JOBS else create_llm_provider(settings)
    ctx = RuntimeContext(settings=settings, llm=llm, now_utc=datetime.now(UTC))

    payload_in: dict[str, Any] = {}
    if event.get('target_month'):
        payload_in['target_month'] = str(event['target_month'])

    result = registry.dispatch(advisor, job, payload_in, ctx)
    email_payloads = result if isinstance(result, list) else [result]

    sent = False
    sender = (
        GmailSMTPSender(
            app_password=settings.smtp_app_password.get_secret_value(),
            host=settings.smtp_host,
            port=settings.smtp_port,
        )
        if not dry_run
        else None
    )

    email_results: list[dict[str, Any]] = []
    total_attachments = 0
    for email_payload in email_payloads:
        message_id: str | None = None
        if sender is not None:
            message_id = sender.send(email_payload, settings.smtp_sender_email, settings.recipient_list)
            sent = True
        attachment_names = [attachment.filename for attachment in email_payload.attachments]
        total_attachments += len(attachment_names)
        email_results.append(
            {
                'sent': sender is not None,
                'message_id': message_id,
                'subject': email_payload.subject,
                'attachments': attachment_names,
            }
        )

    logger.info(
        'Advisor run complete advisor=%s job=%s dry_run=%s sent=%s email_count=%d attachment_count=%d',
        advisor,
        job,
        dry_run,
        sent,
        len(email_results),
        total_attachments,
    )

    first = email_results[0]
    body: dict[str, Any] = {
        'advisor': advisor,
        'job': job,
        'sent': sent,
        'message_id': first['message_id'],
        'subject': first['subject'],
        'attachments': first['attachments'],
    }
    if len(email_results) > 1:
        body['emails'] = email_results

    return {
        'statusCode': 200,
        'body': body,
    }
