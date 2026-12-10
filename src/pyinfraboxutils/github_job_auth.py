"""Server-side policy for GitHub App credentials exposed to jobs."""
import json
import os

from pyinfraboxutils.github_app import GitHubAppError, get_github_app, normalize_repository


def configure_github_job_auth(data):
    # Use only identities loaded from the database by /api/job/job. In particular,
    # job.repo, environment variables and generated job definitions are untrusted.
    if data['project']['type'] != 'github':
        return
    try:
        projects = json.loads(os.environ.get('INFRABOX_GITHUB_APP_JOB_AUTH_PROJECTS', '{}'))
        if not isinstance(projects, dict):
            raise ValueError('Expected a project map')
    except (TypeError, ValueError) as exc:
        raise GitHubAppError('Invalid GitHub App job authentication configuration') from exc
    project_id = str(data['project']['id'])
    if project_id not in projects:
        return

    repository = data['repository']
    repository.pop('github_api_token', None)
    policy = projects[project_id]
    if not isinstance(policy, dict):
        raise GitHubAppError('Invalid GitHub App job authentication project policy')
    name = normalize_repository(repository['name'])
    if name != normalize_repository(policy.get('repository')):
        raise GitHubAppError('GitHub App job authentication repository does not match project')
    is_pull_request = data['build'].get('is_pull_request')
    if is_pull_request is not False and not (is_pull_request is True
                                            and policy.get('allow_pull_requests') is True):
        return

    app = get_github_app()
    if app is None:
        raise GitHubAppError('GitHub App job authentication requires an enabled App')
    repository['github_contents_token'] = app.get_contents_token(name, policy.get('repositories'))
