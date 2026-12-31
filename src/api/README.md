# API
The API Component implements the API for *infraboxcli* and the running *jobs*.

## MCP token access
MCP tokens can access only projects their owner currently collaborates on. An empty
project scope includes all of these projects; an explicit scope restricts that set.
Membership is checked on each request, so removing a collaborator also removes
access through their existing MCP tokens. Build mutations additionally require
the token's trigger permission.

## HTTPS certificate verification
HTTPS clients verify server certificates and hostnames by default. Set
REQUESTS_CA_BUNDLE or CURL_CA_BUNDLE to a mounted PEM bundle containing the trusted
CA certificates required by GitHub, internal clusters, and Cachet. These clients
do not disable verification to accommodate untrusted certificates.

For chart deployments, set `general.ca_bundle_pem` to the Base64-encoded PEM
certificates of the internal root and intermediate CAs. The chart combines these
with the image's public CAs and, when mounted, the Kubernetes service-account CA.
API, GitHub Trigger/Review, Checker and optional Cachet containers use this bundle;
Job Runner prepares its own bundle for Requests and Git HTTPS. CA configuration
changes restart the service pods. Keep `general.dont_check_certificates` set to
`false` to also retain Git checkout and webhook certificate verification.

A project's Vault CA applies to AppRole authentication, token lookup and creation,
and secret reads. Without a project CA, Vault uses the normal trusted CA bundle.
Temporary project CA files are removed after the job-data response, including
failed requests. Kubernetes pod checks use an explicitly configured CA bundle or
the mounted service-account CA certificate.

## Run tests
```bash
infrabox run ib # Only required once
infrabox run ib/test/api
```

## Start with dummy data
For development purposes you may want to start the API with some dummy data. Make sure you have setup  your development environment like described in [our developer guide](/docs/dev.md).

First start `postgres` and `minio` with some [dummy data](/infrabox/utils/storage):

```bash
./ib.py services start storage
```

Then start `opa` and push the policies to `opa`:
```bash
./ib.py services start opa
```

Now start the API:

```bash
./ib.py services start api
```

The API Server starts up on port 8080.

## API Docs
After you have started the API you can access the docs at http://localhost:8080/doc
