"""Server-side policy for GitHub App credentials exposed to jobs."""
import json
import os
import re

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

    policy = projects[project_id]
    if not isinstance(policy, dict):
        raise GitHubAppError('Invalid GitHub App job authentication project policy')
    jobs = policy.get('jobs')
    if (not isinstance(jobs, list) or not jobs
            or any(not isinstance(job, str) or not job.strip() for job in jobs)):
        raise GitHubAppError('GitHub App job authentication requires explicit job names')
    # Match full job paths, ignoring only InfraBox retry suffixes on each segment.
    job_name = re.sub(r'[.][0-9]+(?=/|$)', '', data['job']['name'])
    if job_name not in jobs:
        return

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
        return

    app = get_github_app()
    if app is None:
        raise GitHubAppError('GitHub App job authentication requires an enabled App')
    repositories = policy.get('repositories')
    if isinstance(repositories, list) and any(
            normalize_repository(repo).split('/')[0] != name.split('/')[0]
            for repo in repositories):
        repository['github_contents_tokens'] = app.get_contents_tokens(repositories)
    else:
        repository['github_contents_token'] = app.get_contents_token(name, repositories)
