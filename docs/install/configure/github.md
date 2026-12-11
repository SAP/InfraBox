# Configure GitHub

To be able to use the GitHub integration you first have to create an OAuth application. See [here](https://developer.github.com/apps/building-integrations/setting-up-and-registering-oauth-apps/registering-oauth-apps/) for some instructions on how to create it.

As "Authorization callback URL" use:

    https://<YOUR_DOMAIN>/github/auth/callback

When configuring your InfraBox with `helm` set these options:

```yaml
github:
    # Enable Github
    enabled: true

    # Client ID of you Github App
    client_id: # <REQUIRED>

    # Client Secret of your Github App
    client_secret: # <REQUIRED>

    # A secret for the webhooks
    webhook_secret: # <REQUIRED>

    login:
        # If true then user can login with the Github account
        enabled: false

        # Github Login URL, change it if you use Github Enterprise
        url: https://github.com/login

        # If Github login is enabled you can limit access to users which belong to a certain set of
        # Github Organizations. Comma separated list for Github Organizations (i.e. "Org1,Org2,Org3")
        # If no organization is set everybody can login with its github ccount
        allowed_organizations:

    # Github API URL
    api_url: https://api.github.com
```

In case you use a GitHub Enterprise installation please also change

```yaml
github:
    login:
        url: <YOUR_GITHUB_ENTERPRISE_LOGIN_ENDPOINT>
    api_url: <YOUR_GITHUB_ENTERPRISE_API_ENDPOINT>
```

By default the login with a GitHub account to InfraBox is disabled. If you would like to enable it use

```yaml
github:
    login:
        enabled: true
```

Now your users can login with their GitHub account. If you want to limit login to users belonging to a certain set of GitHub Organizations you can additionaly specify a comma separated list of GitHub Organization names:

```yaml
github:
    login:
        allowed_organizations: Org1,Org2
```

With this only users who belong to at least one of the organization may be able to login.

## Checkout credentials and build access

GitHub clone, fetch, nested git jobs and submodules use SSH. HTTP(S) URLs on
the configured GitHub host are converted to SSH. Checkout uses the project's
SSH key (`repository.private_key` or its configured SSH-key secret), and never
falls back to the owner's OAuth token. The public key must be registered with
GitHub and grant access to every required repository; a deploy key only grants
access to its own repository.

`github.token_access` defaults to `false`. Setting it to `true` exports
`GITHUB_OAUTH_TOKEN` for API calls in trusted, non-PR builds; PR builds never
receive that export. `GITHUB_BASE_URL` contains only the plain HTTPS base URL
unless the optional GitHub App job authentication below is configured.
These settings do not affect checkout authentication.

To repair a missing or revoked deploy key, use the
[SSH key recovery script](../../../scripts/infrabox-ssh-key-recovery/README.md).

## GitHub App PR triggers and status reporting

To load PR commits and report commit statuses independently of project owners'
OAuth tokens, register and install a GitHub App with these repository permissions:

- **Pull requests: Read-only** to list PR commits.
- **Commit statuses: Read and write** to report job results.
- **Metadata: Read-only** (automatically included by GitHub).

Install the App in each organization (or personal account) and grant each
installation access to the repositories using this integration. For an existing
App, an administrator must approve the updated permissions on **each installation**
before deploying the trigger change. New organizations and repositories need no
code changes or installation ID mapping. Labels and draft state come from the existing PR webhook, so
Issues permission is not required. Checkout still uses SSH, so this integration
does not require Contents, Checks, or Administration permission. Existing OAuth
login and repository webhooks remain in use.

Store the App ID and PEM private key as `app_id` and `private_key` in Vault.
The client discovers the installation with `GET /repos/{owner}/{repo}/installation`
using an App JWT; a mounted `installation_id` is ignored. Configure the existing Vault
ClusterSecretStore and enable the following Helm values:

```yaml
github:
    app:
        enabled: true
        secret_name: infrabox-github-app
        external_secret:
            enabled: true
            store_name: vault-backend
            remote_key: system-access/infrabox/infrabox-status-app
            installation_id_property: ""
```

The chart creates an ExternalSecret in the system namespace and mounts its
target Secret read-only into `github-trigger` and `github-review`. App credentials
are not passed to job containers. The App client signs short-lived JWTs and caches
repository-to-installation lookups for five minutes. Tokens are cached separately
by installation until one minute before expiry, so repositories in the same
installation share a token and different installations use separate tokens.
Changes to the mounted App ID or private key clear both caches. An HTTP 401 or 404
from the PR commits or status API triggers one installation lookup and token
refresh before retrying, allowing recovery after repository transfers or App reinstallation.
App authentication failures never fall back to an Owner token.

For an independently managed Kubernetes Secret, leave `external_secret.enabled`
false and provide the same two keys in `secret_name`. App support defaults to
disabled for existing installations. Publish both `github-trigger` and
`github-review` images containing this code before enabling the configuration.
When upgrading from fixed-installation images, retain the existing `installation_id`
field until both services run the new images. The chart keeps syncing this legacy
field by default for upgrade compatibility; set `installation_id_property: ""`
after the image rollout (or for a new installation) to stop syncing it.
The GitHub App's Client ID is not required for
this installation-token flow and must not replace the existing OAuth client ID.

If the PR commits API fails, the webhook returns HTTP 502 before storing PR
metadata. After fixing access, redeliver the failed PR webhook or send a new PR
event. Updating PR metadata cannot change the environment of a generator that
has already started; that build needs to be retriggered.

## GitHub App authentication for job dependencies

Jobs that use `GITHUB_BASE_URL` to authenticate HTTPS dependencies (for example,
`go mod tidy` in vflow's `g/validation/mod`) can use a short-lived GitHub App token
without a user token. App jobs do not require `github.token_access`; keep that
setting unchanged if other jobs still depend on it. Source checkout continues
to use the project's SSH key.

Grant the App **Contents: Read-only** and approve the permission on the project's
installation and on each dependency owner's installation. Dependencies may belong
to organizations or personal accounts on the configured GitHub host; each must
be accessible to the App. Enable job authentication and explicitly allow jobs
and repositories for each InfraBox project UUID in operator-managed Helm values.
No repositories are implicitly included:

```yaml
github:
    enabled: true
    app:
        enabled: true
        job_auth:
            enabled: true
            projects:
                # vflow project; use your instance's project UUID.
                "4571429e-4162-47ee-9721-86b13df67d1a":
                    repository: velocity/vflow
                    jobs:
                        - g/validation/mod
                    repositories:
                        - velocity/roger
                        - d040180/bus
                    allow_pull_requests: false
```

`repository` must match the repository registered for that project. `repositories`
must list 1 to 500 repositories whose contents jobs may read; include the project
repository explicitly if jobs need HTTPS access to it too. `jobs` must be a nonempty
list of full job names, including parent paths for generated jobs. Matching is
exact after removing InfraBox retry suffixes: `g.1/validation.2/mod.1` matches
`g/validation/mod`. There is no wildcard or implicit selection of child jobs.
Unlisted jobs retain their existing authentication behavior. In particular, this
example does not migrate vflow's BGU jobs, which use `GITHUB_OAUTH_TOKEN` to access
`DI/csi-di-service-assembly` in another organization.

Set `allow_pull_requests: true` only when PR code may read these private
repositories, including code from forks. By default selected PR jobs receive
neither an App dependency token nor the owner's token. Enabling this option is
required for vflow's PR `g/validation/mod` job to use App authentication.

Deploy the updated API and job runner images before enabling the feature. The
chart then mounts the App credentials read-only into the API service as well as
the GitHub services. The signing key never goes to runners or job containers.
At job bootstrap, the API checks the stored project, job name, repository and PR identity,
then groups dependencies by installation and requests a fresh token for each,
restricted to that installation's listed repositories and `contents: read`.
It never shares the service token used for statuses.
For selected jobs it removes the owner's token from the bootstrap response,
including PR builds; App failures never fall back to it. Network failures, rate
limits and GitHub 5xx responses return HTTP 503 so the runner retries bootstrap.
Permanent configuration or permission errors return HTTP 400 and stop the job.

For dependencies under the project owner, the runner keeps providing
`GITHUB_BASE_URL=https://x-access-token:<token>@<github-host>`. For cross-owner
dependencies, it provides the plain HTTPS host in `GITHUB_BASE_URL` and passes
an inline credential helper through `GIT_CONFIG_PARAMETERS`. Git, including Git
invoked by `go mod`, selects the token by the case-insensitive owner/repository
name, with an exact repository boundary (`bus` does not match `bus-other`).
The helper requires a POSIX shell and `tr`, serves only HTTPS requests to the
configured host, and does not store tokens. In selected cross-owner jobs it
replaces existing credential helpers for that host, so cached user credentials
cannot override the App or save its tokens. Other hosts keep their helpers.
No global Git configuration is required. Tools that use HTTPS directly without
Git do not interpret these settings.

The runner does not automatically export `GITHUB_OAUTH_TOKEN` in App mode.
Explicit job environment variables and secrets are preserved; existing
`GIT_CONFIG_PARAMETERS` entries are retained. Existing scripts can keep:

```bash
set +x
git config --global url."${GITHUB_BASE_URL}".insteadOf "https://github.wdf.sap.corp"
set -x
go mod tidy
```

Docker-image jobs receive the Git settings in their runtime environment. For
dependency downloads during Docker or Compose image builds, the Dockerfile must
declare `ARG GIT_CONFIG_PARAMETERS` before the relevant `RUN` command (alongside
`ARG GITHUB_BASE_URL` if used). Deploy both updated API and runner images before
enabling a cross-owner policy; older runners cannot interpret the token map.

GitHub installation tokens expire after about one hour from job bootstrap. These
credentials are not refreshed while the job runs; fetch dependencies early or use
a dependency proxy for longer-running workflows. The runner masks the token in
its own configuration and build-command logs, but cannot mask arbitrary commands
inside a container. Avoid printing the URL or Git settings or retaining them in artifacts or image
layers (including Docker build arguments and committed container environments).

## GitHub App authentication for PR metadata

Jobs that read PR metadata through the GitHub API can bind an existing `$secret`
reference to a fresh installation token. Grant the App **Pull requests: Read-only**
and approve that permission on the installation containing the project repository.
Deploy the updated API before enabling this binding; the existing runner's secret
environment handling requires no change. Merge the following project entry into
the existing `github.app.job_auth.projects` map, preserving other project entries:

```yaml
github:
    enabled: true
    app:
        enabled: true
        job_auth:
            enabled: true
            projects:
                "062ff5bb-eb83-47f7-8af8-cd32acb1d2a6":
                    repository: bdh/datahub-app-base
                    jobs:
                        - generator/bootstrap
                    pull_requests_secret: BOT_GITHUB_ACCESS_TOKEN
                    allow_pull_requests: true
```

The selected job can keep its existing environment reference:

```json
"environment": {
    "BOT_GITHUB_ACCESS_TOKEN": {"$secret": "BOT_GITHUB_ACCESS_TOKEN"}
}
```

No stored project secret with this name is required. During job creation the API
accepts the reference only for the configured GitHub project and full job name,
including the same retry normalization described above. During bootstrap it
verifies the registered repository and PR policy, then requests a fresh token
restricted to that one repository with `pull_requests: read`. It supplies the token
through the secret environment channel; it is not saved in the database or job
definition. Multiple environment aliases for the bound secret share that token.
Without a matching reference, no PR token is issued.

Omit `repositories` for PR-only access. If dependency access is also configured,
the API issues separate Contents and PR tokens. Selected jobs do not receive the
owner's API token. The binding takes precedence over a stored secret of the same
name only for selected jobs; issuance failures never fall back to that stored
secret. Unlisted projects and jobs keep their existing secret handling and SSH
checkout. Removing the binding restores normal stored-secret lookup.

`allow_pull_requests: true` permits PR code, including code from forks, to receive
the scoped token. The App signing key remains in the API and GitHub services.
Installation tokens expire about one hour after bootstrap and are not refreshed
while the job runs. Fetch PR metadata early, before lengthy tests or builds.
Do not print the token or save it in artifacts: arbitrary container output is
not automatically masked. Validate the target GitHub API request with the App
token after deployment before treating the affected pipeline as recovered.
