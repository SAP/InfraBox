"""Ephemeral, repository-scoped HTTPS credentials for the trusted checkout process."""
import json
import os
import re
import shlex
import sys
from urllib.parse import urlsplit


def github_url(url, host):
    for prefix in ('git@%s:' % host, 'ssh://git@%s/' % host):
        if host and url.startswith(prefix):
            return 'https://%s/%s' % (host, url[len(prefix):])
    parsed = urlsplit(url)
    if host and parsed.scheme == 'https' and parsed.netloc.lower() == host.lower():
        return url
    return None


def repository_path(path):
    path = path.strip('/')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', path):
        return None
    if any(part in ('.', '..') for part in path.split('/')):
        return None
    return path[:-4] if path.endswith('.git') else path


def git_environment(host, token, repositories):
    allowed = []
    for repository in repositories:
        url = github_url(repository, host) if repository else None
        if url:
            path = repository_path(urlsplit(url).path)
            if path:
                allowed.append(path)

    env = os.environ.copy()
    env.pop('GIT_CONFIG_PARAMETERS', None)
    env.update({
        'INFRABOX_GIT_TOKEN': token or '',
        'INFRABOX_GIT_HOST': host.lower(),
        'INFRABOX_GIT_ALLOWED_PATHS': json.dumps(allowed),
        'GIT_TERMINAL_PROMPT': '0',
        'GIT_ASKPASS': '/bin/false',
        'SSH_ASKPASS': '/bin/false',
    })
    # SSH submodules retain their existing transport, without the OAuth token.
    ssh = os.environ.get('GIT_SSH_COMMAND') or shlex.quote(os.environ.get('GIT_SSH', 'ssh'))
    env['GIT_SSH_COMMAND'] = ('env -u INFRABOX_GIT_TOKEN -u INFRABOX_GIT_HOST '
                              '-u INFRABOX_GIT_ALLOWED_PATHS ' + ssh)
    env['GIT_SSH_VARIANT'] = os.environ.get('GIT_SSH_VARIANT', 'ssh')
    config = [
        ('credential.helper', ''),
        ('credential.helper', '!%s %s' % (shlex.quote(sys.executable), shlex.quote(__file__))),
        ('credential.useHttpPath', 'true'),
        ('http.followRedirects', 'false'),
        ('protocol.allow', 'never'),
        ('protocol.https.allow', 'always'),
        ('protocol.ssh.allow', 'always'),
    ]
    if os.environ.get('INFRABOX_GENERAL_DONT_CHECK_CERTIFICATES') == 'true':
        config.append(('http.sslVerify', 'false'))
    env['GIT_CONFIG_COUNT'] = str(len(config))
    for index, (key, value) in enumerate(config):
        env['GIT_CONFIG_KEY_%s' % index] = key
        env['GIT_CONFIG_VALUE_%s' % index] = value
    return env


def main():
    # Git invokes helpers for get/store/erase; never persist credentials.
    if len(sys.argv) != 2 or sys.argv[1] != 'get':
        return
    fields = dict(line.rstrip('\n').split('=', 1) for line in sys.stdin if '=' in line)
    path = repository_path(fields.get('path', ''))
    if (fields.get('protocol') == 'https'
            and fields.get('host', '').lower() == os.environ['INFRABOX_GIT_HOST']
            and path in json.loads(os.environ['INFRABOX_GIT_ALLOWED_PATHS'])):
        token = os.environ.get('INFRABOX_GIT_TOKEN')
        if token and '\n' not in token and '\r' not in token:
            print('username=%s\npassword=x-oauth-basic\n' % token)


if __name__ == '__main__':
    main()
