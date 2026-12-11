"""Installation authentication for GitHub services and job dependencies."""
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


class GitHubAppTransientError(GitHubAppError):
    pass


def normalize_repository(repository):
    if (not isinstance(repository, str)
            or not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*/[A-Za-z0-9_.-]+', repository)
            or any(part in ('.', '..') for part in repository.split('/'))):
        raise GitHubAppError('Invalid GitHub repository')
    return repository.lower()


class GitHubApp:
    def __init__(self, api_url, credentials_path, session=None, verify=True):
        self.api_url = api_url.rstrip('/')
        self.credentials_path = credentials_path
        self.session = session or requests.Session()
        self.verify = verify
        self._credentials = None
        self._installations = {}
        self._tokens = {}
        self._lock = threading.Lock()

    def _read_credentials(self):
        try:
            values = []
            for name in ('app_id', 'private_key'):
                with open(os.path.join(self.credentials_path, name)) as stream:
                    values.append(stream.read().strip())
            if not all(values) or not values[0].isdigit():
                raise ValueError('Invalid App ID')
            return tuple(values)
        except (OSError, ValueError) as exc:
            raise GitHubAppError('Could not read GitHub App credentials') from exc

    def _post(self, url, **kwargs):
        try:
            return self.session.post(url, timeout=10, verify=self.verify,
                                     allow_redirects=False, **kwargs)
        except requests.RequestException as exc:
            raise GitHubAppTransientError('GitHub App request failed (%s)' % type(exc).__name__) from exc

    @staticmethod
    def _raise_http_error(response, operation):
        rate_limited = response.status_code == 403 and (
            response.headers.get('X-RateLimit-Remaining') == '0'
            or response.headers.get('Retry-After') is not None)
        error = GitHubAppTransientError if (response.status_code == 429
                                            or 500 <= response.status_code < 600
                                            or rate_limited) else GitHubAppError
        raise error('GitHub App %s request HTTP %s' % (operation, response.status_code))

    def _get_installation(self, repository, headers):
        try:
            response = self.session.get(self.api_url + '/repos/' + repository + '/installation',
                                        headers=headers, timeout=10, verify=self.verify,
                                        allow_redirects=False)
        except requests.RequestException as exc:
            raise GitHubAppTransientError('GitHub App request failed (%s)' % type(exc).__name__) from exc
        if response.status_code != 200:
            self._raise_http_error(response, 'installation')
        try:
            installation_id = response.json()['id']
            if type(installation_id) is not int or installation_id <= 0:
                raise ValueError('Invalid installation ID')
            return installation_id
        except (KeyError, TypeError, ValueError) as exc:
            raise GitHubAppError('Invalid GitHub App installation response') from exc

    @staticmethod
    def _app_headers(credentials, now):
        app_id, private_key = credentials
        try:
            encoded = jwt.encode({'iss': app_id, 'iat': int(now) - 60,
                                  'exp': int(now) + 540}, private_key, algorithm='RS256')
        except Exception as exc:
            raise GitHubAppError('Could not sign GitHub App JWT') from exc
        if isinstance(encoded, bytes):
            encoded = encoded.decode('ascii')
        return {'Authorization': 'Bearer ' + encoded,
                'Accept': 'application/vnd.github+json', 'User-Agent': 'InfraBox'}

    def _request_token(self, installation_id, headers, scope):
        response = self._post(
            self.api_url + '/app/installations/%s/access_tokens' % installation_id,
            headers=headers, json=scope)
        if response.status_code != 201:
            self._raise_http_error(response, 'token')
        try:
            data = response.json()
            if not isinstance(data['expires_at'], str):
                raise ValueError('Invalid expiry')
            expires_at = datetime.fromisoformat(data['expires_at'].replace('Z', '+00:00')).timestamp()
            token = data['token']
            if not isinstance(token, str) or not token or expires_at <= time.time() + 60:
                raise ValueError('Invalid token or expiry')
        except (KeyError, TypeError, ValueError) as exc:
            raise GitHubAppError('Invalid GitHub App token response') from exc
        return token, expires_at

    def get_pull_requests_token(self, repository):
        """Mint a fresh PR-read token for exactly the registered project repository."""
        repository = normalize_repository(repository)
        scope = {'repositories': [repository.split('/')[1]],
                 'permissions': {'pull_requests': 'read'}}
        with self._lock:
            headers = self._app_headers(self._read_credentials(), time.time())
            installation_id = self._get_installation(repository, headers)
            token, _ = self._request_token(installation_id, headers, scope)
            return token

    def get_contents_token(self, repository, repositories):
        """Mint a fresh read-only token, never sharing the service token cache."""
        repository = normalize_repository(repository)
        if not isinstance(repositories, list) or not 1 <= len(repositories) <= 500:
            raise GitHubAppError('Job authentication requires 1 to 500 explicit repositories')
        repositories = [normalize_repository(repo) for repo in repositories]
        owner = repository.split('/')[0]
        if any(repo.split('/')[0] != owner for repo in repositories):
            raise GitHubAppError('Job repositories must belong to the project repository owner')
        scope = {'repositories': sorted({repo.split('/')[1] for repo in repositories}),
                 'permissions': {'contents': 'read'}}
        with self._lock:
            headers = self._app_headers(self._read_credentials(), time.time())
            installation_id = self._get_installation(repository, headers)
            token, _ = self._request_token(installation_id, headers, scope)
            return token

    def get_contents_tokens(self, repositories):
        """Mint independent, read-only dependency tokens across installations."""
        if not isinstance(repositories, list) or not 1 <= len(repositories) <= 500:
            raise GitHubAppError('Job authentication requires 1 to 500 explicit repositories')
        repositories = sorted({normalize_repository(repo) for repo in repositories})
        with self._lock:
            headers = self._app_headers(self._read_credentials(), time.time())
            installations = {}
            owners = {}
            for repository in repositories:
                owner = repository.split('/')[0]
                # GitHub installs an App once per account. Discover via an
                # explicitly allowed repository, including personal accounts.
                if owner not in owners:
                    owners[owner] = self._get_installation(repository, headers)
                installations.setdefault(owners[owner], []).append(repository)
            tokens = {}
            for installation_id, group in installations.items():
                scope = {'repositories': sorted({repo.split('/')[1] for repo in group}),
                         'permissions': {'contents': 'read'}}
                token, _ = self._request_token(installation_id, headers, scope)
                tokens.update({repo: token for repo in group})
            return tokens

    def get_token(self, repository, force=False):
        repository = normalize_repository(repository)
        with self._lock:
            credentials = self._read_credentials()
            now = time.time()
            if credentials != self._credentials:
                self._installations.clear()
                self._tokens.clear()
                self._credentials = credentials
            installation_id, discovered_until = self._installations.get(repository, (None, 0))
            if force or now >= discovered_until:
                self._installations.pop(repository, None)
                if force:
                    self._tokens.pop(installation_id, None)
                installation_id = None
            token, expires_at = self._tokens.get(installation_id, (None, 0))
            if token and now < expires_at - 60:
                return token
            headers = self._app_headers(credentials, now)
            if installation_id is None:
                installation_id = self._get_installation(repository, headers)
                # Bound staleness after transfers or App reinstallation.
                self._installations[repository] = (installation_id, now + 300)
            token, expires_at = self._tokens.get(installation_id, (None, 0))
            if not force and token and now < expires_at - 60:
                return token
            self._tokens.pop(installation_id, None)
            token, expires_at = self._request_token(installation_id, headers, {})
            self._tokens[installation_id] = (token, expires_at)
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
        repository = '/'.join(target.path[len(prefix):].split('/')[:2])
        for attempt in range(2):
            token = self.get_token(repository, force=attempt == 1)
            response = self._post(url, json=payload, headers={
                'Authorization': 'Bearer ' + token,
                'Accept': 'application/vnd.github+json', 'User-Agent': 'InfraBox'})
            if response.status_code not in (401, 404):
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

