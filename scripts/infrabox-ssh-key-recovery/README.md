# InfraBox SSH deploy key recovery

Repair one InfraBox GitHub project's checkout credentials by project name or UUID.
The public key is registered as a read-only GitHub Deploy key named `InfraBox`.
The private key is stored in the existing `repository.private_key` database field.

## Requirements

- Local Python 3, `kubectl`, GitHub CLI (`gh`), and `ssh-keygen`.
- Network access to the Kubernetes cluster and configured GitHub Enterprise host.
- A GitHub token that can read the target repository and manage its Deploy keys.
  Store only the raw token in the token file. The script supplies it to `gh`;
  a separate `gh auth login` is unnecessary.
- Permission to exec into the InfraBox API container. Database operations reuse
  the API container's installed libraries and connection configuration.
- For SSH verification, either local Git and SSH, or a running job Pod with
  Python 3, Git, and SSH in its `function` container.
- The GitHub SSH host key must already be trusted in the verification environment.
  SSH verification uses `StrictHostKeyChecking=yes`.

## Quick start

From the InfraBox repository root:

```sh
cd scripts/infrabox-ssh-key-recovery
```

Check a project without making changes:

```sh
python3 infrabox-rotate-ssh.py dhaas-operator
```

A project UUID works in the same position:

```sh
python3 infrabox-rotate-ssh.py 045480b8-3566-4c3b-adcf-b8d1bc027c44
```

Repair the project and verify SSH clone locally:

```sh
python3 infrabox-rotate-ssh.py dhaas-operator --apply
```

To verify from an existing sleep job Pod instead, find the current Pod name:

```sh
kubectl --kubeconfig ../../credentials/eu-de-1.yaml get pods -n infrabox-worker
```

Replace `SLEEP_POD_NAME` with the running sleep job's Pod name:

```sh
python3 infrabox-rotate-ssh.py dhaas-operator --apply --probe-pod SLEEP_POD_NAME
```

The Pod is only used for a temporary SSH clone check. The script does not change
its normal SSH identity, and removes the temporary private key and checkout.
It does not create the sleep Pod.

## Configuration

Credential paths are resolved relative to the InfraBox repository, regardless
of the shell's current directory.

| Option | Default |
| --- | --- |
| `--github-token-file` | `<repo>/credentials/git-token` |
| `--kubeconfig` | `<repo>/credentials/eu-de-1.yaml` |
| `--github-host` | `github.wdf.sap.corp` |
| `--system-namespace` | `infrabox-system` |
| `--worker-namespace` | `infrabox-worker` |
| `--api-deployment` | `infrabox-api` (container `api`) |
| `--probe-pod` | Unset: verify locally |

For example, use another cluster's kubeconfig:

```sh
python3 infrabox-rotate-ssh.py rms \
  --kubeconfig /absolute/path/to/kubeconfig \
  --github-token-file /absolute/path/to/git-token
```

Keep credential files outside version control. This directory contains only
the script, documentation, and tests; generated private keys are temporary.

## Update behavior

1. Resolve exactly one GitHub project, confirm its repository identity, and
   compare its stored key fingerprint with GitHub Deploy keys. Check mode only
   compares configuration; it does not perform a clone.
2. With `--apply`, create a new RSA 3072-bit key pair and register its public key
   as a read-only Deploy key.
3. Verify a shallow SSH clone of the repository's default branch.
4. Update `repository.private_key` only if the previous database value has not
   changed concurrently, then read back and verify the new fingerprint.

If the stored key is already registered, `--apply` reports `unchanged`. Use
`--apply --force` only when you intentionally want to replace that key. Existing
Deploy keys are retained so other running jobs can continue using them.

Successful updates report `result: updated` with the project ID, Deploy key ID,
and public fingerprint. Rerun the affected job afterward: existing Pods retain
their previous credentials. This script does not restart builds automatically.
It does not update Owner OAuth tokens or configure GitHub API authentication.
Projects with a custom Project Secret / SSH Key override are rejected because
that override takes precedence over `repository.private_key`.

## Failure handling

- If SSH verification fails, the database is not changed and the script attempts
  to remove only the Deploy key it just created.
- A concurrent database change is preserved; the new Deploy key is retained for reconciliation.
- If an update response is lost, the script reads back the fingerprint. If the
  database outcome cannot be determined or the old value is still visible, it
  retains the new Deploy key and reports its ID: a disconnected update can still
  commit later. Re-run check mode and reconcile the fingerprint before deleting it.
- `host_key_verification_failed` means the verification environment does not trust
  the GitHub SSH host. Verify the host key through your trusted source and add it
  to that environment's `known_hosts` before retrying.
- GitHub `401` / `403` errors require checking the token and repository permissions.
- Pod/database errors require checking cluster access, the selected API container,
  project identity, and whether the project has a custom SSH Key override. Raw
  database errors are suppressed to avoid disclosing credential-bearing parameters.

## Local tests

```sh
python3 test_rotate_ssh.py
python3 infrabox-rotate-ssh.py --help
```

The tests cover registered-key preservation, verification-before-update ordering,
failure cleanup, concurrent changes, and uncertain database commit results. They
do not contact GitHub, Kubernetes, or the database.
