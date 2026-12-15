# Configure LDAP

By default, configure the bind DN and password directly:

```yaml
account:
    ldap:
        # Enables LDAP, disables "account.signup.enabled"
        enabled: false

        # DN
        dn: # <REQUIRED>

        # Password
        password: # <REQUIRED>

        # Base
        base: # <REQUIRED>

        # URL
        url: # <REQUIRED>
```

To read the credentials from Vault, install External Secrets Operator and configure
a `ClusterSecretStore` named `vault-backend`. Enable the following values instead
of setting `account.ldap.dn` and `account.ldap.password`:

```yaml
account:
    ldap:
        enabled: true
        base: DC=example,DC=com
        url: ldaps://ldap.example.com:636
        external_secret:
            enabled: true
            store_name: vault-backend
            store_kind: ClusterSecretStore
            remote_key: system-access/ldap
            dn_property: user
            password_property: password
            dn_template: 'CN={{ .dn }},OU=ServiceAccounts,DC=example,DC=com'
```

For the Vault API path
`/v1/team/secret/data/system-access/ldap`,
the store must use namespace `team`, mount `secret`, and KV version 2.
`remote_key` is relative to that store and excludes the API prefix.

`dn_property` selects the Vault field exposed as `.dn` in the External Secrets
template. The example builds a full bind DN from the short username in `user`.
If Vault already contains the complete DN, select that field and leave
`dn_template` at its default, `{{ .dn }}`.

The operator refreshes the existing `infrabox-ldap` Secret every hour by default
(`external_secret.refresh_interval`). The API continues to use its `dn` and
`password` keys. Deploy the chart with this support before enabling the values,
verify that the ExternalSecret has synchronized, then restart the API pods to
load the credentials. Restart them after subsequent credential rotations too,
because environment variables in running pods do not update when a Secret changes.
