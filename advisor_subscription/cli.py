"""Local preview CLI for AdvisorSubscription (writes HTML/CSV locally; never sends email)."""

import argparse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from advisor_subscription.advisors import build_default_registry
from advisor_subscription.core.config import get_settings
from advisor_subscription.core.llm.factory import create_llm_provider
from advisor_subscription.core.plugin import RuntimeContext

_NO_LLM_JOBS = frozenset({'quarter_reminder'})


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='advisor',
        description='Preview AdvisorSubscription reports locally without sending emails.',
    )
    subparsers = parser.add_subparsers(dest='command', required=True)

    preview = subparsers.add_parser(
        'preview',
        help='Render an advisor job to local HTML (and CSV attachments) without sending email.',
    )
    preview.add_argument('--advisor', default='expense_report', help='Registered advisor plugin name.')
    preview.add_argument('--job', default='monthly_report', help='Advisor job name to execute.')
    preview.add_argument('--target-month', default=None, help='Optional target month override (YYYY-MM).')
    preview.add_argument('--output', default=None, help='Output HTML file path (attachments are written alongside it).')
    return parser


def main(argv: list[str] | None = None) -> int:
    """Execute the advisor CLI and return a process exit code."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    settings = get_settings()
    registry = build_default_registry()
    llm = None if args.job in _NO_LLM_JOBS else create_llm_provider(settings)
    ctx = RuntimeContext(settings=settings, llm=llm, now_utc=datetime.now(UTC))

    payload_in: dict[str, Any] = {}
    if args.target_month:
        payload_in['target_month'] = args.target_month

    result = registry.dispatch(args.advisor, args.job, payload_in, ctx)
    email_payloads = result if isinstance(result, list) else [result]

    default_name = f'preview-{args.advisor}-{args.job}.html'
    base_path = Path(args.output) if args.output else Path(default_name)
    base_path.parent.mkdir(parents=True, exist_ok=True)

    for idx, email_payload in enumerate(email_payloads, start=1):
        out_path = base_path if idx == 1 else base_path.with_name(f'{base_path.stem}-{idx}{base_path.suffix}')
        out_path.write_text(email_payload.html_body, encoding='utf-8')

        saved_attachments: list[str] = []
        for attachment in email_payload.attachments:
            att_path = out_path.parent / Path(attachment.filename).name
            att_path.write_bytes(attachment.content)
            saved_attachments.append(str(att_path))

        print(f'Subject: {email_payload.subject}')
        print(f'HTML preview written to: {out_path}')
        for att_path in saved_attachments:
            print(f'Attachment written to: {att_path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
