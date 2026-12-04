"""SSH transport for GitHub checkout, including HTTPS submodule URLs."""
import os
import subprocess
from urllib.parse import urlsplit


def github_ssh_url(url, host):
    parsed = urlsplit(url)
    if (host and parsed.scheme in ('http', 'https')
            and parsed.hostname and parsed.hostname.lower() == host.lower()):
        return 'git@%s:%s' % (host, parsed.path.lstrip('/'))
    return url


def git_environment(host):
    env = os.environ.copy()
    for name in ('GIT_CONFIG_PARAMETERS', 'INFRABOX_GIT_TOKEN',
                 'INFRABOX_GIT_HOST', 'INFRABOX_GIT_ALLOWED_PATHS'):
        env.pop(name, None)
    env.update(GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='/bin/false', SSH_ASKPASS='/bin/false')
    config = [
        ('credential.helper', ''),
        ('http.followRedirects', 'false'),
        ('protocol.allow', 'never'),
        ('protocol.http.allow', 'always'),
        ('protocol.https.allow', 'always'),
        ('protocol.ssh.allow', 'always'),
    ]
    if host:
        for scheme in ('https', 'http'):
            config.append(('url.ssh://git@%s/.insteadOf' % host, '%s://%s/' % (scheme, host)))
    if os.environ.get('INFRABOX_GENERAL_DONT_CHECK_CERTIFICATES') == 'true':
        config.append(('http.sslVerify', 'false'))
    env['GIT_CONFIG_COUNT'] = str(len(config))
    for index, (key, value) in enumerate(config):
        env['GIT_CONFIG_KEY_%s' % index] = key
        env['GIT_CONFIG_VALUE_%s' % index] = value
    return env


def configure_submodule_urls(directory, host, env):
    """Normalize actual URLs too: Git's insteadOf matching is case-sensitive."""
    if not host or not os.path.isfile(os.path.join(directory, '.gitmodules')):
        return
    result = subprocess.run(
        ['git', 'config', '--file', '.gitmodules', '--null', '--get-regexp', r'^submodule\..*\.url$'],
        cwd=directory, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if result.returncode == 1:
        return  # No submodule URLs.
    if result.returncode:
        raise RuntimeError('Could not read submodule URLs')
    for record in result.stdout.split('\0'):
        if not record:
            continue
        name, url = record.split('\n', 1)
        ssh_url = github_ssh_url(url, host)
        if ssh_url != url:
            subprocess.check_call(['git', 'config', '--local', name, ssh_url], cwd=directory, env=env)
