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
receive that export. `GITHUB_BASE_URL` contains only the plain HTTPS base URL.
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
