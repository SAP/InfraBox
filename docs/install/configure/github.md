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

## GitHub App status reporting

To report commit statuses independently of project owners' OAuth tokens, register
and install a GitHub App with **Commit statuses: Read and write** permission.
Grant the installation access to each repository whose jobs should report status.
This integration handles status reporting only; existing OAuth login, webhooks,
and SSH checkout configuration remain in use.

Store the App ID, installation ID, and PEM private key as `app_id`,
`installation_id`, and `private_key` in Vault. Configure the existing Vault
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
```

The chart creates an ExternalSecret in the system namespace and mounts its
target Secret read-only into `github-review`. App credentials are not passed
to job containers. The App client signs short-lived JWTs, caches installation
tokens until one minute before expiry, and reloads credentials from the mounted
files when they change. An HTTP 401 triggers one token refresh and retry.
App authentication failures never fall back to an Owner token.

For an independently managed Kubernetes Secret, leave `external_secret.enabled`
false and provide the same three keys in `secret_name`. App support defaults to
disabled for existing installations. Publish a `github-review` image containing
this code before expecting the configuration to enable App authentication;
`build_3322` does not contain it. The GitHub App's Client ID is not required for
this installation-token flow and must not replace the existing OAuth client ID.
