"""Email protocol, responsive inline-CSS Markdown renderer, and Gmail SMTP sender."""

import html
import logging
import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Protocol
from xml.etree.ElementTree import Element

import markdown
from markdown.extensions import Extension
from markdown.treeprocessors import Treeprocessor

from advisor_subscription.core.plugin import EmailAttachment, EmailPayload

logger = logging.getLogger(__name__)

_INLINE_STYLES: dict[str, str] = {
    'h1': 'color:#0f172a;font-size:20px;line-height:1.3;margin:20px 0 10px 0;font-weight:700;',
    'h2': 'color:#1e293b;font-size:17px;line-height:1.35;margin:18px 0 8px 0;padding-bottom:4px;border-bottom:1px solid #e2e8f0;font-weight:600;',
    'h3': 'color:#334155;font-size:15px;line-height:1.4;margin:14px 0 6px 0;font-weight:600;',
    'p': 'color:#334155;font-size:14px;line-height:1.6;margin:0 0 12px 0;',
    'ul': 'color:#334155;font-size:14px;line-height:1.6;margin:0 0 12px 0;padding-left:20px;',
    'ol': 'color:#334155;font-size:14px;line-height:1.6;margin:0 0 12px 0;padding-left:20px;',
    'li': 'margin:0 0 4px 0;',
    'table': 'width:100%;border-collapse:collapse;margin:12px 0 16px 0;font-size:13px;',
    'th': 'background-color:#f1f5f9;color:#0f172a;text-align:left;padding:8px 10px;border:1px solid #cbd5e1;font-weight:600;',
    'td': 'color:#334155;padding:8px 10px;border:1px solid #e2e8f0;vertical-align:top;',
    'blockquote': (
        'background-color:#fffbeb;border-left:4px solid #f59e0b;color:#78350f;'
        'padding:10px 14px;margin:12px 0;border-radius:4px;font-size:13px;line-height:1.5;'
    ),
    'code': 'background-color:#f1f5f9;color:#0f172a;padding:2px 4px;border-radius:3px;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;',
    'pre': 'background-color:#f8fafc;border:1px solid #e2e8f0;padding:10px;border-radius:6px;overflow-x:auto;font-size:12px;',
    'hr': 'border:none;border-top:1px solid #e2e8f0;margin:18px 0;',
    'a': 'color:#2563eb;text-decoration:underline;',
}


class _InlineStyleTreeprocessor(Treeprocessor):
    """Apply email-safe inline CSS styles to rendered Markdown HTML elements."""

    def run(self, root: Element) -> None:
        for elem in root.iter():
            style = _INLINE_STYLES.get(elem.tag)
            if style and 'style' not in elem.attrib:
                elem.set('style', style)


class _InlineStyleExtension(Extension):
    """Markdown extension registering _InlineStyleTreeprocessor."""

    def extendMarkdown(self, md: markdown.Markdown) -> None:
        md.treeprocessors.register(_InlineStyleTreeprocessor(md), 'inline_email_styles', 5)


class EmailSender(Protocol):
    """Protocol implemented by email delivery backends."""

    def send(self, payload: EmailPayload, sender: str, recipients: list[str]) -> str:
        """Send an email payload and return the provider/RFC Message-ID."""
        ...


def render_markdown_email(
    subject: str,
    title: str,
    markdown_body: str,
    attachments: tuple[EmailAttachment, ...] = (),
) -> EmailPayload:
    """Render Markdown content into a responsive inline-CSS HTML EmailPayload."""
    body_html = markdown.markdown(
        markdown_body,
        extensions=['tables', 'fenced_code', 'sane_lists', _InlineStyleExtension()],
    )
    escaped_title = html.escape(title)
    escaped_subject = html.escape(subject)

    html_doc = (
        '<!DOCTYPE html>\n'
        '<html lang="en">\n'
        '<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f'<title>{escaped_subject}</title>\n'
        '</head>\n'
        '<body style="margin:0;padding:0;background-color:#f4f6f8;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;\">\n"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="background-color:#f4f6f8;padding:20px 12px;">\n'
        '<tr><td align="center">\n'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="max-width:680px;width:100%;background-color:#ffffff;border:1px solid #e2e8f0;'
        'border-radius:8px;overflow:hidden;">\n'
        '<tr><td style="background-color:#0f172a;color:#ffffff;padding:20px 24px;">\n'
        f'<h1 style="margin:0;font-size:20px;line-height:1.3;font-weight:700;color:#ffffff;">{escaped_title}</h1>\n'
        '</td></tr>\n'
        '<tr><td style="padding:20px 24px;">\n'
        f'{body_html}\n'
        '</td></tr>\n'
        '<tr><td style="background-color:#f8fafc;border-top:1px solid #e2e8f0;padding:12px 24px;'
        'color:#64748b;font-size:12px;line-height:1.5;">\n'
        'Generated automatically by AdvisorSubscription (CAD only &bull; America/Toronto).\n'
        '</td></tr>\n'
        '</table>\n'
        '</td></tr>\n'
        '</table>\n'
        '</body>\n'
        '</html>'
    )

    return EmailPayload(
        subject=subject,
        html_body=html_doc,
        text_body=markdown_body,
        attachments=attachments,
    )


class GmailSMTPSender:
    """Dedicated Gmail SMTP-over-SSL sender using a Google App Password."""

    def __init__(
        self,
        app_password: str,
        host: str = 'smtp.gmail.com',
        port: int = 465,
        timeout: float = 30.0,
    ) -> None:
        if not app_password or not app_password.strip():
            raise ValueError('app_password must be configured')
        self._app_password = app_password
        self._host = host
        self._port = port
        self._timeout = timeout

    def send(self, payload: EmailPayload, sender: str, recipients: list[str]) -> str:
        """Build a multipart MIME EmailMessage and send it via SMTP_SSL."""
        sender_addr = sender.strip()
        if not sender_addr:
            raise ValueError('sender email must be configured')
        clean_recipients = [addr.strip() for addr in recipients if addr and addr.strip()]
        if not clean_recipients:
            raise ValueError('recipients list must contain at least one email address')

        domain = sender_addr.rsplit('@', maxsplit=1)[1] if '@' in sender_addr else None
        msg_id = make_msgid(domain=domain)

        msg = EmailMessage()
        msg['Subject'] = payload.subject
        msg['From'] = sender_addr
        msg['To'] = ', '.join(clean_recipients)
        msg['Date'] = formatdate(localtime=True)
        msg['Message-ID'] = msg_id
        msg.set_content(payload.text_body, subtype='plain', charset='utf-8')
        msg.add_alternative(payload.html_body, subtype='html', charset='utf-8')

        for attachment in payload.attachments:
            maintype, sep, subtype = attachment.mime_type.partition('/')
            if not sep or not maintype or not subtype:
                maintype, subtype = 'application', 'octet-stream'
            msg.add_attachment(
                attachment.content,
                maintype=maintype,
                subtype=subtype,
                filename=attachment.filename,
            )

        with smtplib.SMTP_SSL(self._host, self._port, timeout=self._timeout) as server:
            server.login(sender_addr, self._app_password)
            server.send_message(msg, from_addr=sender_addr, to_addrs=clean_recipients)

        logger.info(
            'Sent email message_id=%s recipient_count=%d attachment_count=%d',
            msg_id,
            len(clean_recipients),
            len(payload.attachments),
        )
        return msg_id
