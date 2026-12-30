"""Unit tests for AWS Lambda handler and local preview CLI."""

from pathlib import Path
from unittest.mock import MagicMock, patch

from advisor_subscription import cli, handler
from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.plugin import EmailAttachment, EmailPayload


def _settings() -> AdvisorSettings:
    return AdvisorSettings(
        llm_api_key='k',
        mongo_ro_uri='mongodb://ro',
        smtp_sender_email='bot@gmail.com',
        smtp_app_password='pw',
        recipient_emails='a@gmail.com,b@gmail.com',
        use_ssm=False,
    )


def test_lambda_handler_sends_email_and_skips_llm_for_quarter_reminder():
    payload = EmailPayload('Q1 Reminder', '<p>Log balance</p>', 'Log balance')
    registry = MagicMock()
    registry.dispatch.return_value = payload

    with (
        patch('advisor_subscription.handler.get_settings', return_value=_settings()),
        patch('advisor_subscription.handler.build_default_registry', return_value=registry),
        patch('advisor_subscription.handler.create_llm_provider') as mock_llm_factory,
        patch('advisor_subscription.handler.GmailSMTPSender') as mock_smtp_cls,
    ):
        mock_smtp_cls.return_value.send.return_value = '<msg-1@gmail.com>'
        res = handler.handler({'advisor': 'expense_report', 'job': 'quarter_reminder'}, None)

    mock_llm_factory.assert_not_called()
    mock_smtp_cls.return_value.send.assert_called_once()
    assert res['statusCode'] == 200
    assert res['body']['advisor'] == 'expense_report'
    assert res['body']['job'] == 'quarter_reminder'
    assert res['body']['sent'] is True
    assert res['body']['message_id'] == '<msg-1@gmail.com>'
    assert res['body']['subject'] == 'Q1 Reminder'
    assert res['body']['attachments'] == []
    assert 'html_body' not in res['body']
    assert 'text_body' not in res['body']


def test_lambda_handler_monthly_report_creates_llm_and_sends():
    att = EmailAttachment('expenses-2026-H1.csv', b'date_et,amount_cad\n2026-06-01,10.00\n')
    payload = EmailPayload('H1 Report', '<h1>H1</h1>', 'H1', attachments=(att,))
    registry = MagicMock()
    registry.dispatch.return_value = payload
    llm_mock = MagicMock()

    with (
        patch('advisor_subscription.handler.get_settings', return_value=_settings()),
        patch('advisor_subscription.handler.build_default_registry', return_value=registry),
        patch('advisor_subscription.handler.create_llm_provider', return_value=llm_mock) as mock_llm_factory,
        patch('advisor_subscription.handler.GmailSMTPSender') as mock_smtp_cls,
    ):
        mock_smtp_cls.return_value.send.return_value = '<msg-2@gmail.com>'
        res = handler.handler(
            {'advisor': 'expense_report', 'job': 'monthly_report', 'target_month': '2026-06'},
            None,
        )

    mock_llm_factory.assert_called_once()
    dispatch_args = registry.dispatch.call_args.args
    assert dispatch_args[0] == 'expense_report'
    assert dispatch_args[1] == 'monthly_report'
    assert dispatch_args[2]['target_month'] == '2026-06'
    assert dispatch_args[3].llm is llm_mock
    assert res['statusCode'] == 200
    assert res['body']['sent'] is True
    assert res['body']['attachments'] == ['expenses-2026-H1.csv']
    assert 'html_body' not in res['body']
    assert 'text_body' not in res['body']


def test_lambda_handler_dry_run_skips_smtp_send():
    payload = EmailPayload('Monthly Report', '<p>Body</p>', 'Body')
    registry = MagicMock()
    registry.dispatch.return_value = payload

    with (
        patch('advisor_subscription.handler.get_settings', return_value=_settings()),
        patch('advisor_subscription.handler.build_default_registry', return_value=registry),
        patch('advisor_subscription.handler.create_llm_provider', return_value=MagicMock()),
        patch('advisor_subscription.handler.GmailSMTPSender') as mock_smtp_cls,
    ):
        res = handler.handler(
            {'advisor': 'expense_report', 'job': 'monthly_report', 'dry_run': True},
            None,
        )

    mock_smtp_cls.assert_not_called()
    assert res['statusCode'] == 200
    assert res['body']['sent'] is False
    assert res['body']['message_id'] is None
    assert 'html_body' not in res['body']


def test_cli_preview_writes_html_and_csv_without_sending_email(tmp_path: Path):
    out_html = tmp_path / 'preview.html'
    att = EmailAttachment('expenses-2026-H1.csv', b'date_et,amount_cad\n2026-06-01,10.00\n')
    payload = EmailPayload('H1 Report', '<h1>H1</h1>', 'H1', attachments=(att,))
    registry = MagicMock()
    registry.dispatch.return_value = payload

    with (
        patch('advisor_subscription.cli.get_settings', return_value=_settings()),
        patch('advisor_subscription.cli.build_default_registry', return_value=registry),
        patch('advisor_subscription.cli.create_llm_provider', return_value=MagicMock()),
        patch('advisor_subscription.core.email.smtplib.SMTP_SSL') as mock_smtp,
    ):
        code = cli.main(
            [
                'preview',
                '--advisor',
                'expense_report',
                '--job',
                'monthly_report',
                '--target-month',
                '2026-06',
                '--output',
                str(out_html),
            ]
        )

    assert code == 0
    assert out_html.read_text(encoding='utf-8') == '<h1>H1</h1>'
    assert (tmp_path / 'expenses-2026-H1.csv').read_bytes() == att.content
    mock_smtp.assert_not_called()


def test_cli_preview_skips_llm_for_quarter_reminder(tmp_path: Path):
    out_html = tmp_path / 'reminder.html'
    payload = EmailPayload('Q1 Reminder', '<p>Log balance</p>', 'Log balance')
    registry = MagicMock()
    registry.dispatch.return_value = payload

    with (
        patch('advisor_subscription.cli.get_settings', return_value=_settings()),
        patch('advisor_subscription.cli.build_default_registry', return_value=registry),
        patch('advisor_subscription.cli.create_llm_provider') as mock_llm_factory,
        patch('advisor_subscription.core.email.smtplib.SMTP_SSL') as mock_smtp,
    ):
        code = cli.main(
            [
                'preview',
                '--advisor',
                'expense_report',
                '--job',
                'quarter_reminder',
                '--output',
                str(out_html),
            ]
        )

    assert code == 0
    assert out_html.read_text(encoding='utf-8') == '<p>Log balance</p>'
    mock_llm_factory.assert_not_called()
    mock_smtp.assert_not_called()


def test_lambda_handler_sends_multiple_emails_for_period_review(tmp_path: Path):
    att = EmailAttachment('expenses-2026-H1.csv', b'date_et,amount_cad\n2026-06-01,10.00\n')
    monthly = EmailPayload('HomeApp Financial Briefing — June 2026 • Q2 Reconciliation', '<h1>Monthly</h1>', 'Monthly')
    review = EmailPayload('HomeApp Half-Year Review — 2026 H1', '<h1>H1</h1>', 'H1', attachments=(att,))
    registry = MagicMock()
    registry.dispatch.return_value = [monthly, review]

    with (
        patch('advisor_subscription.handler.get_settings', return_value=_settings()),
        patch('advisor_subscription.handler.build_default_registry', return_value=registry),
        patch('advisor_subscription.handler.create_llm_provider', return_value=MagicMock()),
        patch('advisor_subscription.handler.GmailSMTPSender') as mock_smtp_cls,
    ):
        mock_smtp_cls.return_value.send.side_effect = ['<msg-1@gmail.com>', '<msg-2@gmail.com>']
        res = handler.handler({'advisor': 'expense_report', 'job': 'monthly_report', 'target_month': '2026-06'}, None)

    assert mock_smtp_cls.return_value.send.call_count == 2
    assert res['statusCode'] == 200
    assert res['body']['sent'] is True
    assert len(res['body']['emails']) == 2
    assert res['body']['emails'][1]['attachments'] == ['expenses-2026-H1.csv']

    out_html = tmp_path / 'h1.html'
    with (
        patch('advisor_subscription.cli.get_settings', return_value=_settings()),
        patch('advisor_subscription.cli.build_default_registry', return_value=registry),
        patch('advisor_subscription.cli.create_llm_provider', return_value=MagicMock()),
        patch('advisor_subscription.core.email.smtplib.SMTP_SSL') as mock_smtp,
    ):
        code = cli.main(['preview', '--advisor', 'expense_report', '--job', 'monthly_report', '--target-month', '2026-06', '--output', str(out_html)])

    assert code == 0
    assert out_html.read_text(encoding='utf-8') == '<h1>Monthly</h1>'
    assert (tmp_path / 'h1-2.html').read_text(encoding='utf-8') == '<h1>H1</h1>'
    assert (tmp_path / 'expenses-2026-H1.csv').read_bytes() == att.content
    mock_smtp.assert_not_called()
