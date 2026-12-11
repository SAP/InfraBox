"""Server-side policy for GitHub App credentials exposed to jobs."""
import json
import os
import re

from pyinfraboxutils.github_app import GitHubAppError, get_github_app, normalize_repository


def _get_job_policy(project_id, job_name):
    try:
        projects = json.loads(os.environ.get('INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS', '{}'))
        if not isinstance(projects, dict):
            raise ValueError('Expected a project map')
    except (TypeError, ValueError) as exc:
        raise GitHubAppError('Invalid GitHub App job authentication configuration') from exc
    project_id = str(project_id)
    if project_id not in projects:
        return

    policy = projects[project_id]
    if not isinstance(policy, dict):
        raise GitHubAppError('Invalid GitHub App job authentication project policy')
    jobs = policy.get('jobs')
    if (not isinstance(jobs, list) or not jobs
            or any(not isinstance(job, str) or not job.strip() for job in jobs)):
        raise GitHubAppError('GitHub App job authentication requires explicit job names')
    # Match full job paths, ignoring only InfraBox retry suffixes on each segment.
    job_name = re.sub(r'[.][0-9]+(?=/|$)', '', job_name)
    if job_name not in jobs:
        return
    secret = policy.get('pull_requests_secret')
    if secret is not None and (not isinstance(secret, str) or not secret.strip()):
        raise GitHubAppError('GitHub App pull requests secret must be a nonempty name')
    return policy


def is_github_app_secret(project_id, job_name, secret_name):
    """Recognize an operator-bound reference; no credentials are issued here."""
    policy = _get_job_policy(project_id, job_name)
    return (policy is not None and policy.get('pull_requests_secret') is not None
            and policy['pull_requests_secret'] == secret_name)


def configure_github_job_auth(data, env_var_refs=None):
    # Use only identities loaded from the database by /api/job/job. In particular,
    # job.repo, environment variables and generated job definitions are untrusted.
    if data['project']['type'] != 'github':
        return
    policy = _get_job_policy(data['project']['id'], data['job']['name'])
    if policy is None:
        return
    secret = policy.get('pull_requests_secret')
    secret_env_names = [key for key, value in (env_var_refs or {}).items()
                        if secret is not None and value == secret]

    repository = data['repository']
    repository.pop('github_api_token', None)
    # name is the short repository name; owner is the InfraBox project owner.
    name = normalize_repository('{}/{}'.format(repository.get('github_owner') or '',
                                               repository.get('name') or ''))
    if name != normalize_repository(policy.get('repository')):
        raise GitHubAppError('GitHub App job authentication repository does not match project')
    is_pull_request = data['build'].get('is_pull_request')
    if is_pull_request is not False and not (is_pull_request is True
                                            and policy.get('allow_pull_requests') is True):
        if secret_env_names:
            raise GitHubAppError('GitHub App secret is not allowed for this build')
        return
    contents_enabled = 'repositories' in policy or secret is None
    if not contents_enabled and not secret_env_names:
        return

    app = get_github_app()
    if app is None:
        raise GitHubAppError('GitHub App job authentication requires an enabled App')
    if contents_enabled:
        repositories = policy.get('repositories')
        if isinstance(repositories, list) and any(
                normalize_repository(repo).split('/')[0] != name.split('/')[0]
                for repo in repositories):
            repository['github_contents_tokens'] = app.get_contents_tokens(repositories)
        else:
            repository['github_contents_token'] = app.get_contents_token(name, repositories)
    if secret_env_names:
        token = app.get_pull_requests_token(name)
        for key in secret_env_names:
            data['secrets'][key] = token
