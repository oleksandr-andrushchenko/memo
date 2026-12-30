#!/usr/bin/env python3
"""Production-only configuration bootstrap. Never imported by Lambda applications."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys


# Provider-managed Google JSON stays with Cognito. Scalar credentials use SSM.
SECRET_KEYS = frozenset({
    'TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID', 'IP_BLACKLIST',
})
RUNTIME_KEYS = ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID', 'TELEGRAM_LOG_LEVEL', 'IP_BLACKLIST')
CONFIG_KEYS = frozenset({
    'TELEGRAM_LOG_LEVEL',
    'AWS_OWNER', 'APP_STAGE', 'APP_ENV', 'DOMAIN_NAME', 'HOSTED_ZONE_ID',
    'GOOGLE_CREDENTIALS_SECRET_ARN', 'SES_SOURCE_ARN', 'SES_FROM_EMAIL',
})
LOCAL_KEYS = frozenset({
    'AWS_STACK', 'AWS_PROJECT', 'AWS_PROFILE', 'AWS_REGION', 'PROD_CONFIG_PREFIX', 'PROD_SECRETS_PREFIX', 'PROD_SECRET_STORE',
    'API_LAMBDA_CODE_TIMESTAMP', 'WEB_LAMBDA_CODE_TIMESTAMP',
})
PLACEHOLDER = 'REPLACE_ME'
DEFAULTS = {'APP_ENV': 'dev'}


class ConfigurationError(ValueError):
    pass


class StoreError(ConfigurationError):
    def __init__(self, service, operation, code='Unknown'):
        self.code = code
        super().__init__(f'AWS {service} {operation} failed ({code}); check login and permissions')


def read_env(path):
    values = {}
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, separator, value = line.partition('=')
        if not separator or not re.fullmatch('[A-Z][A-Z0-9_]*', key):
            raise ConfigurationError(f'Invalid environment entry on line {number}')
        if key in values:
            raise ConfigurationError(f'Duplicate environment key: {key}')
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        values[key] = value
    return values


def run_aws_cli(command, payload=None, *, payload_option='--cli-input-json'):
    if payload is None:
        return subprocess.run(command, capture_output=True, text=True, check=False)
    # The CLI can read a parameter file more than once. A pipe such as /dev/stdin
    # is not seekable; memfd provides a seekable file backed only by memory.
    with os.fdopen(os.memfd_create('aws-configuration'), 'w+') as source:
        json.dump(payload, source)
        source.flush()
        source.seek(0)
        command = [*command, payload_option, 'file:///proc/self/fd/' + str(source.fileno())]
        return subprocess.run(command, pass_fds=(source.fileno(),),
                              capture_output=True, text=True, check=False)


def aws_json(bootstrap, *arguments, payload=None):
    """Use the existing CLI/login cache without requiring host Python dependencies.

    Values for writes travel through a memory-only descriptor, never argv. Do not relay provider output/errors,
    which could contain submitted values. The caller reports only the operation name.
    """
    import shutil
    if not shutil.which('aws'):
        import boto3
        from botocore.exceptions import BotoCoreError, ClientError
        service, operation, *options = arguments
        kwargs = dict(payload or {})
        if options:
            if len(options) != 2 or options[0] != '--name':
                raise ConfigurationError('Unsupported configuration request')
            kwargs['Name'] = options[1]
        try:
            session = boto3.Session(profile_name=bootstrap.get('AWS_PROFILE') or bootstrap['AWS_PROJECT'], region_name=bootstrap['AWS_REGION'])
            return getattr(session.client(service), operation.replace('-', '_'))(**kwargs)
        except ClientError as error:
            code = error.response.get('Error', {}).get('Code', 'Unknown')
            raise StoreError(service, operation, code) from None
        except BotoCoreError:
            raise StoreError(service, operation) from None
    command = ['aws', '--profile', bootstrap.get('AWS_PROFILE') or bootstrap['AWS_PROJECT'], '--region', bootstrap['AWS_REGION'],
               '--no-cli-pager', '--output', 'json', *arguments]
    result = run_aws_cli(command, payload)
    if result.returncode:
        match = re.search(
            r'\((ParameterNotFound|ResourceNotFoundException|ResourceExistsException|ParameterAlreadyExists)\)',
            result.stderr,
        )
        raise StoreError(arguments[0], arguments[1], match[1] if match else 'Unknown')
    try:
        return json.loads(result.stdout or '{}')
    except ValueError:
        raise ConfigurationError('AWS returned invalid configuration JSON') from None


def bootstrap_values(path):
    values = read_env(path)
    for key in ('AWS_PROJECT', 'AWS_REGION', 'AWS_STACK'):
        if not values.get(key):
            raise ConfigurationError(f'Missing bootstrap setting: {key}')
    if values.get('PROD_SECRET_STORE', 'ssm') != 'ssm':
        raise ConfigurationError('Only SSM Parameter Store is supported')
    if 'PROD_CONFIG_PREFIX' in values or 'PROD_SECRETS_PREFIX' in values:
        validate_prefix(values.get('PROD_CONFIG_PREFIX', ''))
    return values


def validate_prefix(prefix):
    if any(part.lower() in ('local', '.', '..') for part in prefix.split('/')):
        raise ConfigurationError('Use a production parameter path without local or relative components')
    if not re.fullmatch(r'/(?:[A-Za-z0-9_.-]+/)+', prefix):
        raise ConfigurationError('Use an absolute parameter prefix ending in /')


def parameter_values(bootstrap, reader=aws_json, *, versions=None):
    validate_prefix(bootstrap['PROD_CONFIG_PREFIX'])
    config, credentials = {}, {}
    names = {bootstrap['PROD_CONFIG_PREFIX'] + key: key for key in sorted(CONFIG_KEYS | SECRET_KEYS)}
    ordered = list(names)
    for offset in range(0, len(ordered), 10):
        requested = ordered[offset:offset + 10]
        response = reader(bootstrap, 'ssm', 'get-parameters', payload={
            'Names': requested, 'WithDecryption': True,
        })
        seen = set()
        for parameter in response.get('Parameters', []):
            name, value = parameter['Name'], parameter['Value']
            if (name not in requested or name in seen or parameter.get('Type') != parameter_type(name)
                    or not isinstance(value, str) or not value or '\x00' in value):
                raise ConfigurationError('Invalid production parameter response')
            seen.add(name)
            target = credentials if names[name] in SECRET_KEYS else config
            target[names[name]] = value
            if versions is not None and names[name] in RUNTIME_KEYS:
                version = parameter.get('Version')
                if type(version) is not int or version < 1:
                    raise ConfigurationError('Invalid runtime parameter version')
                versions[names[name]] = version
        missing = response.get('InvalidParameters', [])
        if len(missing) != len(set(missing)) or set(missing) != set(requested) - seen:
            raise ConfigurationError('Incomplete production parameter response')
    return config, credentials


def cloud_values(bootstrap, reader=aws_json, *, versions=None):
    config, credentials = parameter_values(bootstrap, reader, versions=versions)
    config = {key: value for key, value in config.items() if value != PLACEHOLDER}
    credentials = {key: value for key, value in credentials.items() if value != PLACEHOLDER}
    validate_settings(config, credentials)
    return config, credentials


def validate_settings(config, credentials):
    for key in ('AWS_OWNER', 'APP_STAGE', 'DOMAIN_NAME', 'HOSTED_ZONE_ID'):
        if not config.get(key) or config[key] == PLACEHOLDER:
            raise ConfigurationError(f'Missing production setting: {key}')
    if config['APP_STAGE'] not in ('dev', 'test', 'prod'):
        raise ConfigurationError('APP_STAGE must be dev, test, or prod')
    if config.get('APP_ENV', 'dev') not in ('dev', 'prod'):
        raise ConfigurationError('Invalid APP_ENV')
    if config['APP_STAGE'] == 'prod' and config.get('APP_ENV') != 'prod':
        raise ConfigurationError('Set APP_ENV=prod for production')
    if bool(config.get('SES_SOURCE_ARN')) != bool(config.get('SES_FROM_EMAIL')):
        raise ConfigurationError('Configure both SES settings or neither')
    if bool(credentials.get('TELEGRAM_BOT_TOKEN')) != bool(credentials.get('TELEGRAM_CHAT_ID')):
        raise ConfigurationError('Configure both Telegram credentials or neither')


def script_environment(bootstrap, inherited, reader=aws_json):
    if not bootstrap.get('PROD_CONFIG_PREFIX') or set(bootstrap) - LOCAL_KEYS:
        raise ConfigurationError('Production scripts require an SSM bootstrap')
    settings, _ = cloud_values(bootstrap, reader)
    environment = {k: v for k, v in inherited.items() if k not in CONFIG_KEYS | SECRET_KEYS}
    environment.update({**DEFAULTS, **settings,
                        **{k: v for k, v in bootstrap.items() if k in LOCAL_KEYS},
                        'AWS_PROFILE': bootstrap.get('AWS_PROFILE') or bootstrap['AWS_PROJECT'], 'AWS_DEFAULT_REGION': bootstrap['AWS_REGION'],
                        'AWS_REGION': bootstrap['AWS_REGION']})
    # Production jobs use stack-owned resources, never inherited local SQLite or DynamoDB.
    response = reader(bootstrap, 'cloudformation', 'describe-stacks', payload={'StackName': bootstrap['AWS_STACK']})
    stacks = response.get('Stacks', [])
    if len(stacks) != 1:
        raise ConfigurationError('Missing production stack outputs')
    outputs = {item['OutputKey']: item['OutputValue'] for item in stacks[0].get('Outputs', [])}
    required = {'DynamoDBTableName', 'CognitoUserPoolId', 'CognitoClientId'}
    if any(not outputs.get(key) for key in required):
        raise ConfigurationError('Missing production persistence or identity outputs')
    environment.update(STORAGE_BACKEND='dynamodb', AUTH_PROVIDER='cognito',
                       DYNAMODB_TABLE=outputs['DynamoDBTableName'],
                       SECURITY_TABLE=outputs.get('SecurityTableName', ''), AUDIT_TABLE=outputs.get('AuditTableName', ''),
                       COGNITO_USER_POOL_ID=outputs['CognitoUserPoolId'], COGNITO_CLIENT_ID=outputs['CognitoClientId'])
    for key in ('DYNAMODB_ENDPOINT', 'MEMO_DB', 'EDGE_SECRET', 'AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_SESSION_TOKEN'):
        environment.pop(key, None)
    return environment


def migrate(path, parameter_prefix, secret_prefix=None, apply=False, reader=aws_json, *, fill_missing=False, profile=None):
    original = Path(path).read_bytes()
    values = bootstrap_values(path)
    if values.get('PROD_CONFIG_PREFIX'):
        raise ConfigurationError('Configuration is already in cloud mode')
    unknown = set(values) - LOCAL_KEYS - CONFIG_KEYS - SECRET_KEYS
    if unknown:
        raise ConfigurationError('Classify these keys before migration: ' + ', '.join(sorted(unknown)))
    validate_prefix(parameter_prefix)
    if profile:
        values['AWS_PROFILE'] = profile
    if fill_missing:
        for key in CONFIG_KEYS | SECRET_KEYS:
            if not values.get(key):
                values[key] = PLACEHOLDER
    config = {k: v for k, v in values.items() if k in CONFIG_KEYS and v}
    credentials = {k: v for k, v in values.items() if k in SECRET_KEYS and v}
    if not fill_missing:
        validate_settings(config, credentials)
    for key, value in {**config, **credentials}.items():
        if len(value.encode()) > 4096:
            raise ConfigurationError(f'{key} exceeds its AWS record size limit')
    bootstrap = {k: v for k, v in values.items() if k in LOCAL_KEYS}
    bootstrap.update(PROD_CONFIG_PREFIX=parameter_prefix, PROD_SECRET_STORE='ssm')
    if apply:
        existing_config, existing_secrets = parameter_values(bootstrap, reader)
        for key, value in {**existing_config, **existing_secrets}.items():
            if values.get(key) != value:
                raise ConfigurationError(f'Existing parameter differs: {key}')
    for key in sorted(set(values) & (CONFIG_KEYS | SECRET_KEYS)):
        service = 'ssm'
        name = parameter_prefix + key
        action = 'ensure record' if values[key] else 'skip empty'
        if values[key] == PLACEHOLDER:
            action = 'ensure placeholder'
        if apply and values[key]:
            ensure_record(values, service, name, values[key], reader)
        print(json.dumps({'input': {'file': str(path), 'key': key}, 'output': {
            'action': action, 'service': service, 'name': name, 'type': parameter_type(name), 'apply': apply,
        }}))
    if not apply:
        return
    # Verify raw records, including placeholders, before replacing the local file.
    actual_config, actual_credentials = parameter_values(bootstrap, reader)
    if actual_config != config or actual_credentials != credentials:
        raise ConfigurationError('Readback differs; local production file has been preserved')
    if Path(path).read_bytes() != original:
        raise ConfigurationError('Local file changed during migration')
    write_bootstrap(path, bootstrap)


def write_bootstrap(path, bootstrap):
    import tempfile
    target = Path(path).resolve()
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix='.prod-bootstrap-')
    try:
        with os.fdopen(descriptor, 'w') as output:
            output.write(''.join(f'{k}={v}\n' for k, v in bootstrap.items()))
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def relocate(path, parameter_prefix, secret_prefix=None, apply=False, reader=aws_json):
    """Copy cloud records without overwriting values, then switch the bootstrap."""
    original = Path(path).read_bytes()
    bootstrap = bootstrap_values(path)
    if not bootstrap.get('PROD_CONFIG_PREFIX') or set(bootstrap) - LOCAL_KEYS:
        raise ConfigurationError('Relocation requires a bootstrap-only cloud configuration')
    validate_prefix(parameter_prefix)
    config, credentials = parameter_values(bootstrap, reader)
    target = {**bootstrap, 'PROD_CONFIG_PREFIX': parameter_prefix, 'PROD_SECRET_STORE': 'ssm'}
    for key, value in sorted({**config, **credentials}.items()):
        service = 'ssm'
        source_name, name = bootstrap['PROD_CONFIG_PREFIX'] + key, parameter_prefix + key
        if apply and source_name != name:
            ensure_record(bootstrap, service, name, value, reader)
        print(json.dumps({'input': {'service': service, 'name': source_name}, 'output': {
            'action': 'keep record' if source_name == name else 'ensure record',
            'name': name, 'type': parameter_type(name), 'apply': apply,
        }}))
    if not apply:
        return
    actual_config, actual_credentials = parameter_values(target, reader)
    if actual_config != config or actual_credentials != credentials:
        raise ConfigurationError('Readback differs; original bootstrap has been preserved')
    if Path(path).read_bytes() != original:
        raise ConfigurationError('Bootstrap changed during relocation; original file has been preserved')
    write_bootstrap(path, target)


def parameter_type(name):
    return 'SecureString' if name.rsplit('/', 1)[-1] in SECRET_KEYS else 'String'


def ensure_record(bootstrap, service, name, value, reader):
    kind = parameter_type(name)
    try:
        reader(bootstrap, service, 'put-parameter', payload={
            'Name': name, 'Type': kind, 'Value': value, 'Overwrite': False, 'Tier': 'Standard',
        })
    except StoreError as error:
        if error.code != 'ParameterAlreadyExists':
            raise
        if kind == 'SecureString':
            response = reader(bootstrap, service, 'get-parameter', payload={'Name': name, 'WithDecryption': True})
        else:
            response = reader(bootstrap, service, 'get-parameter', '--name', name)
        record = response['Parameter']
        if record['Value'] != value or record.get('Type') != kind:
            raise ConfigurationError('Existing parameter differs; local file preserved') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', default=os.environ.get('PROD_ENV_FILE', '/production/.env.prod'))
    subparsers = parser.add_subparsers(dest='mode', required=True)
    run = subparsers.add_parser('run', help='Resolve credentials into process memory, then run a production script')
    run.add_argument('command', nargs=argparse.REMAINDER)
    migration = subparsers.add_parser('migrate', help='Review a local-to-AWS migration (read-only by default)')
    migration.add_argument('--parameter-prefix', required=True)
    migration.add_argument('--secret-prefix', help=argparse.SUPPRESS)
    migration.add_argument('--fill-missing', action='store_true', help='Create REPLACE_ME records for missing settings')
    migration.add_argument('--profile', help='Use this AWS CLI profile and retain it in the verified bootstrap')
    migration.add_argument('--apply', action='store_true')
    relocation = subparsers.add_parser('relocate', help='Copy cloud records to new prefixes (read-only by default)')
    relocation.add_argument('--parameter-prefix', required=True)
    relocation.add_argument('--secret-prefix', help=argparse.SUPPRESS)
    relocation.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.mode in ('migrate', 'relocate'):
            from production_lock import production_lock
            with production_lock(args.env_file):
                if args.mode == 'migrate':
                    migrate(args.env_file, args.parameter_prefix, args.secret_prefix, args.apply,
                            fill_missing=args.fill_missing, profile=args.profile)
                else:
                    relocate(args.env_file, args.parameter_prefix, args.secret_prefix, args.apply)
            return 0
        command = args.command[1:] if args.command[:1] == ['--'] else args.command
        if not command:
            raise ConfigurationError('A production script command is required')
        from production_lock import production_lock
        with production_lock(args.env_file) as inherited:
            bootstrap = bootstrap_values(args.env_file)
            environment = script_environment(bootstrap, inherited)
        # Maintenance runs with its resolved snapshot, without holding or claiming
        # the deployment lock for the lifetime of a potentially long-running job.
        environment.pop('PRODUCTION_LOCK_HELD', None)
        os.execvpe(command[0], command, environment)
    except (ConfigurationError, OSError, KeyError):
        # No raw provider exception/request, CLI output, or credential values.
        print('Production configuration failed. Check bootstrap settings, store schema, AWS login and permissions',
              file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
