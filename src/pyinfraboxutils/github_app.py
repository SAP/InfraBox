"""Installation authentication for GitHub triggers and commit statuses."""
import os
import re
import threading
import time
from datetime import datetime
from urllib.parse import urlsplit

import jwt
import requests


class GitHubAppError(Exception):
    pass


class GitHubApp:
    def __init__(self, api_url, credentials_path, session=None, verify=True):
        self.api_url = api_url.rstrip('/')
        self.credentials_path = credentials_path
        self.session = session or requests.Session()
        self.verify = verify
        self._credentials = None
        self._token = None
        self._expires_at = 0
        self._lock = threading.Lock()

    def _read_credentials(self):
        try:
            values = []
            for name in ('app_id', 'installation_id', 'private_key'):
                with open(os.path.join(self.credentials_path, name)) as stream:
                    values.append(stream.read().strip())
            if not all(values) or not values[0].isdigit() or not values[1].isdigit():
                raise ValueError('Invalid App IDs')
            return tuple(values)
        except (OSError, ValueError) as exc:
            raise GitHubAppError('Could not read GitHub App credentials') from exc

    def _post(self, url, **kwargs):
        try:
            return self.session.post(url, timeout=10, verify=self.verify,
                                     allow_redirects=False, **kwargs)
        except requests.RequestException as exc:
            raise GitHubAppError('GitHub App request failed (%s)' % type(exc).__name__) from exc

    def get_token(self, force=False):
        with self._lock:
            credentials = self._read_credentials()
            now = time.time()
            if (not force and credentials == self._credentials and self._token
                    and now < self._expires_at - 60):
                return self._token
            self._token = None
            app_id, installation_id, private_key = credentials
            try:
                encoded = jwt.encode({'iss': app_id, 'iat': int(now) - 60,
                                      'exp': int(now) + 540}, private_key, algorithm='RS256')
            except Exception as exc:
                raise GitHubAppError('Could not sign GitHub App JWT') from exc
            if isinstance(encoded, bytes):
                encoded = encoded.decode('ascii')
            response = self._post(
                self.api_url + '/app/installations/' + installation_id + '/access_tokens',
                headers={'Authorization': 'Bearer ' + encoded,
                         'Accept': 'application/vnd.github+json', 'User-Agent': 'InfraBox'},
                json={})
            if response.status_code != 201:
                raise GitHubAppError('GitHub App token request HTTP %s' % response.status_code)
            try:
                data = response.json()
                expires_at = datetime.fromisoformat(data['expires_at'].replace('Z', '+00:00')).timestamp()
                token = data['token']
                if not isinstance(token, str) or not token or expires_at <= time.time() + 60:
                    raise ValueError('Invalid token or expiry')
            except (KeyError, TypeError, ValueError) as exc:
                raise GitHubAppError('Invalid GitHub App token response') from exc
            self._credentials = credentials
            self._token = token
            self._expires_at = expires_at
            return token

    def post_status(self, url, payload):
        # The status URL comes from stored webhook data. Never send App tokens
        # to a different server, a different API endpoint, or a redirect.
        base, target = urlsplit(self.api_url), urlsplit(url)
        prefix = base.path.rstrip('/') + '/repos/'
        if (base.scheme != 'https' or target.scheme != base.scheme
                or target.netloc != base.netloc or target.username or target.password
                or target.query or target.fragment
                or not target.path.startswith(prefix)
                or not re.fullmatch(r'[^/]+/[^/]+/statuses/[0-9a-fA-F]{40}', target.path[len(prefix):])):
            raise GitHubAppError('Refusing untrusted GitHub status URL')
        for attempt in range(2):
            token = self.get_token(force=attempt == 1)
            response = self._post(url, json=payload, headers={
                'Authorization': 'Bearer ' + token,
                'Accept': 'application/vnd.github+json', 'User-Agent': 'InfraBox'})
            if response.status_code != 401:
                return response
        return response


_github_app = None


def get_github_app():
    global _github_app
    if os.environ.get('INFRABOX_GITHUB_APP_ENABLED') != 'true':
        return None
    if _github_app is None:
        _github_app = GitHubApp(
            os.environ['INFRABOX_GITHUB_API_URL'],
            os.environ.get('INFRABOX_GITHUB_APP_CREDENTIALS_PATH',
                           '/var/run/secrets/infrabox.net/github-app'),
            verify=os.environ.get('INFRABOX_GENERAL_DONT_CHECK_CERTIFICATES') != 'true')
    return _github_app

