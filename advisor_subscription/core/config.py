"""Application configuration and lazy AWS SSM SecureString loader."""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_SSM_SECRET_FIELDS = ('mongo_ro_uri', 'llm_api_key', 'smtp_app_password')
_OPTIONAL_SSM_SECRET_FIELDS = ('tavily_api_key',)


class AdvisorSettings(BaseSettings):
    """Runtime settings loaded from environment variables or optional .env file."""

    model_config = SettingsConfigDict(env_file='.env', env_file_encoding='utf-8', extra='ignore')

    llm_provider: str = 'gemini'
    llm_model: str = 'gemini-4-neon'
    llm_api_key: SecretStr = SecretStr('')
    llm_http_timeout_seconds: float = 120.0

    tavily_api_key: SecretStr = SecretStr('')
    tavily_http_timeout_seconds: float = 30.0

    mongo_ro_uri: SecretStr = SecretStr('')
    mongo_database: str = 'homeapp'

    smtp_sender_email: str = ''
    smtp_app_password: SecretStr = SecretStr('')
    smtp_host: str = 'smtp.gmail.com'
    smtp_port: int = 465
    recipient_emails: str = ''

    annual_savings_goal_cad: float = 50000.0
    expected_min_monthly_paychecks: int = 4
    timezone: str = 'America/Toronto'

    aws_region: str = 'ca-central-1'
    use_ssm: bool = False
    ssm_prefix: str = '/advisor-subscription'

    @property
    def recipient_list(self) -> list[str]:
        """Return stripped non-empty recipient email addresses."""
        return [email.strip() for email in self.recipient_emails.split(',') if email.strip()]


def _load_ssm_secrets(aws_region: str, ssm_prefix: str) -> dict[str, SecretStr]:
    """Lazily import boto3 and fetch required SecureString secrets from AWS SSM."""
    import boto3

    prefix = ssm_prefix.rstrip('/')
    name_to_field = {f'{prefix}/{field}': field for field in (*_SSM_SECRET_FIELDS, *_OPTIONAL_SSM_SECRET_FIELDS)}
    client = boto3.client('ssm', region_name=aws_region)
    response = client.get_parameters(Names=list(name_to_field), WithDecryption=True)

    loaded = {name_to_field[param['Name']]: SecretStr(param['Value']) for param in response.get('Parameters', [])}
    required_names = {f'{prefix}/{field}': field for field in _SSM_SECRET_FIELDS}
    missing = [name for name, field in required_names.items() if field not in loaded]
    if missing:
        raise RuntimeError(f'Missing required SSM parameters: {", ".join(missing)}')

    return loaded


@lru_cache
def get_settings() -> AdvisorSettings:
    """Return cached AdvisorSettings, overlaying SSM secrets only when use_ssm is True."""
    settings = AdvisorSettings()
    if settings.use_ssm:
        secrets = _load_ssm_secrets(settings.aws_region, settings.ssm_prefix)
        settings = settings.model_copy(update=secrets)
    return settings
