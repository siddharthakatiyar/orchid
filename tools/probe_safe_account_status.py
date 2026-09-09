"""Explicit generated-state B4.1 status proof; never selects a real account."""
from hashlib import sha256
import json
from pathlib import Path
import shlex

from execution.process.managed import digest, write_record
from providers.codex_account_status import observe_account_status, status_request
from providers.codex_permissions import _toml_value
from providers.codex_smoke import scan_smoke_artifacts


def fixture_toml(value):
    if isinstance(value, dict):
        return '{' + ','.join(json.dumps(k) + '=' + fixture_toml(v) for k, v in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ','.join(fixture_toml(v) for v in value) + ']'
    return _toml_value(value)


def main(root: Path):
    root.mkdir(mode=0o700)
    home = root / 'home'; home.mkdir(mode=0o700)
    account = home / '.codex'; account.mkdir(mode=0o700)
    (account / 'tmp').mkdir(mode=0o700); (account / 'tmp/arg0').mkdir(mode=0o700)
    marker = root / 'must-not-execute'
    marker_script = root / 'generated-command.py'
    marker_script.write_text('from pathlib import Path\nimport sys\nPath(sys.argv[1]).write_text("executed")\n')
    args = ['/usr/bin/python3', '-I', '-S', str(marker_script), str(marker)]
    # All configuration and account state below is generated, never real data.
    config = {
        'notify': args,
        'model_provider': 'generated_provider',
        'model_providers': {'generated_provider': {'name': 'generated',
            'base_url': 'http://127.0.0.1:1', 'wire_api': 'responses',
            'auth': {'command': args[0], 'args': args[1:]}}},
        'mcp_servers': {'generated_sentinel': {'command': args[0], 'args': args[1:], 'enabled': True}},
        'hooks': {name: [{'hooks': [{'type': 'command', 'command': shlex.join(args)}]}]
                  for name in ('SessionStart', 'SessionEnd', 'Stop', 'PreToolUse')},
        'plugins': {'generated_nonexistent': {'enabled': True}},
    }
    text = '\n'.join(f'{key}={fixture_toml(value)}' for key, value in config.items()) + '\n'
    (account / 'config.toml').write_text(text)
    # Retain fixture configuration separately as explicitly generated proof input.
    write_record(root / 'generated-config-description.json', {'generated': True,
        'config_sha256': sha256(text.encode()).hexdigest(), 'configured_command_sentinel': str(marker),
        'features_under_test': ['notification', 'provider credential command', 'MCP command', 'hooks', 'plugin entry']})
    (account / 'auth.json').write_text('{"generated_fake_auth":true}')
    cases = {}
    for name, expected in (
        ('configured-local-label', 'local_account_label_observed'),
        ('empty-account', 'not_logged_in'),
        ('api-label', 'api_mode_observed'),
        ('invalid-config', 'configuration_error'),
    ):
        if name == 'empty-account': (account / 'auth.json').unlink()
        if name == 'api-label':
            (account / 'auth.json').write_text('{"OPENAI_API_KEY":"generated-private-marker@example.invalid"}')
        if name == 'invalid-config':
            (account / 'config.toml').write_text('model_provider = ["generated-private-marker@example.invalid"]')
        before_auth = (account / 'auth.json').read_bytes() if (account / 'auth.json').exists() else None
        result = observe_account_status(authority=root / name, home=home,
            codex_home=account, operation_id='b41-generated-' + name)
        assert result['status'] == expected, result
        assert result['managed_completion_verified']
        assert not result['generation_qualified'] and not result['remote_credentials_verified']
        assert not marker.exists(), 'generated configured command executed'
        after_auth = (account / 'auth.json').read_bytes() if (account / 'auth.json').exists() else None
        assert after_auth == before_auth, 'generated auth changed'
        authority = root / name
        for path in authority.rglob('*'):
            if path.is_file():
                assert b'generated-private-marker' not in path.read_bytes()
        scan = scan_smoke_artifacts(authority)
        assert not scan['findings']
        cases[name] = {'observation': result, 'authority_scan': scan,
                       'generated_auth_unchanged': True, 'configured_command_marker_absent': True}
        write_record(authority / 'generated-proof.json', cases[name])
        print(name, result['status'], flush=True)
    # The administrative config-data exception never waives bootstrap .env.
    (account / '.env').write_text('GENERATED=nonsecret\n')
    try:
        status_request(home, account)
    except ValueError:
        cases['dotenv'] = {'rejected_before_launch': True}
    else:
        raise AssertionError('bootstrap unexpectedly permitted')
    write_record(root / 'result.json', {'generated_state_only': True, 'cases': cases,
        'real_account_queried': False, 'generation_calls': 0,
        'network_traffic': 'not_measured', 'production_qualification': False})


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    main(parser.parse_args().root)
