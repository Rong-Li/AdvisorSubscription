import sys

import boto3
import pytest
from moto import mock_aws

from advisor_subscription.core.config import AdvisorSettings, get_settings


def test_settings_from_env_parses_recipients_and_defaults(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv('MONGO_RO_URI', 'mongodb+srv://ro:secret@cluster.mongodb.net/homeapp')
    monkeypatch.setenv('LLM_API_KEY', 'test-gemini-key')
    monkeypatch.setenv('SMTP_SENDER_EMAIL', 'bot.advisor@gmail.com')
    monkeypatch.setenv('SMTP_APP_PASSWORD', 'abcd efgh ijkl mnop')
    monkeypatch.setenv('RECIPIENT_EMAILS', 'husband@gmail.com, wife@gmail.com ')
    monkeypatch.setenv('USE_SSM', 'false')
    monkeypatch.delenv('LLM_PROVIDER', raising=False)
    monkeypatch.delenv('LLM_MODEL', raising=False)

    settings = AdvisorSettings(_env_file=None)
    assert settings.llm_provider == 'gemini'
    assert settings.llm_model == 'gemini-4-neon'
    assert settings.llm_http_timeout_seconds == 120.0
    assert settings.annual_savings_goal_cad == 50000.0
    assert settings.expected_min_monthly_paychecks == 4
    assert settings.timezone == 'America/Toronto'
    assert settings.aws_region == 'ca-central-1'
    assert settings.smtp_host == 'smtp.gmail.com'
    assert settings.smtp_port == 465
    assert settings.recipient_list == ['husband@gmail.com', 'wife@gmail.com']
    assert settings.mongo_ro_uri.get_secret_value().startswith('mongodb+srv://ro:')
    assert settings.smtp_app_password.get_secret_value() == 'abcd efgh ijkl mnop'


@mock_aws
def test_settings_loads_three_secrets_from_ssm_when_enabled(monkeypatch):
    get_settings.cache_clear()
    ssm = boto3.client('ssm', region_name='ca-central-1')
    ssm.put_parameter(Name='/advisor-subscription/mongo_ro_uri', Value='mongodb+srv://ssm_ro:pw@host/homeapp', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/llm_api_key', Value='ssm-gemini-key', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/smtp_app_password', Value='ssm-app-pw', Type='SecureString')

    monkeypatch.setenv('USE_SSM', 'true')
    monkeypatch.setenv('SSM_PREFIX', '/advisor-subscription')
    monkeypatch.setenv('SMTP_SENDER_EMAIL', 'bot.advisor@gmail.com')
    monkeypatch.setenv('RECIPIENT_EMAILS', 'a@gmail.com,b@gmail.com')
    for var in ('MONGO_RO_URI', 'LLM_API_KEY', 'SMTP_APP_PASSWORD'):
        monkeypatch.delenv(var, raising=False)

    settings = get_settings()
    assert settings.mongo_ro_uri.get_secret_value() == 'mongodb+srv://ssm_ro:pw@host/homeapp'
    assert settings.llm_api_key.get_secret_value() == 'ssm-gemini-key'
    assert settings.smtp_app_password.get_secret_value() == 'ssm-app-pw'


def test_settings_does_not_import_boto3_when_ssm_disabled(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setitem(sys.modules, 'boto3', None)
    monkeypatch.setenv('USE_SSM', 'false')

    settings = get_settings()
    assert settings.use_ssm is False


@mock_aws
def test_settings_raises_when_required_ssm_parameter_is_missing(monkeypatch):
    get_settings.cache_clear()
    ssm = boto3.client('ssm', region_name='ca-central-1')
    ssm.put_parameter(Name='/advisor-subscription/mongo_ro_uri', Value='mongodb+srv://ssm_ro:pw@host/homeapp', Type='SecureString')

    monkeypatch.setenv('USE_SSM', 'true')
    monkeypatch.setenv('SSM_PREFIX', '/advisor-subscription/')

    with pytest.raises(RuntimeError, match='Missing required SSM parameters'):
        get_settings()


def test_settings_loads_tavily_api_key_from_env(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv('TAVILY_API_KEY', 'tvly-test-key')
    monkeypatch.setenv('USE_SSM', 'false')

    settings = AdvisorSettings(_env_file=None)
    assert settings.tavily_api_key.get_secret_value() == 'tvly-test-key'
    assert settings.tavily_http_timeout_seconds == 30.0


@mock_aws
def test_settings_loads_optional_tavily_key_from_ssm_when_present(monkeypatch):
    get_settings.cache_clear()
    ssm = boto3.client('ssm', region_name='ca-central-1')
    ssm.put_parameter(Name='/advisor-subscription/mongo_ro_uri', Value='mongodb+srv://ro:pw@host/db', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/llm_api_key', Value='ssm-llm-key', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/smtp_app_password', Value='ssm-pw', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/tavily_api_key', Value='tvly-ssm-key', Type='SecureString')
    monkeypatch.setenv('USE_SSM', 'true')
    monkeypatch.setenv('SSM_PREFIX', '/advisor-subscription')
    monkeypatch.delenv('TAVILY_API_KEY', raising=False)

    settings = get_settings()
    assert settings.tavily_api_key.get_secret_value() == 'tvly-ssm-key'


@mock_aws
def test_settings_ssm_succeeds_when_optional_tavily_key_is_absent(monkeypatch, tmp_path):
    get_settings.cache_clear()
    monkeypatch.chdir(tmp_path)
    ssm = boto3.client('ssm', region_name='ca-central-1')
    ssm.put_parameter(Name='/advisor-subscription/mongo_ro_uri', Value='mongodb+srv://ro:pw@host/db', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/llm_api_key', Value='ssm-llm-key', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/smtp_app_password', Value='ssm-pw', Type='SecureString')
    monkeypatch.setenv('USE_SSM', 'true')
    monkeypatch.setenv('SSM_PREFIX', '/advisor-subscription')
    monkeypatch.delenv('TAVILY_API_KEY', raising=False)

    settings = get_settings()
    assert settings.tavily_api_key.get_secret_value() == ''
