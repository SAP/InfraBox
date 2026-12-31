{{ define "ca_annotations" }}
{{ if .Values.general.ca_bundle_pem }}
annotations:
    checksum/client-ca: {{ .Values.general.ca_bundle_pem | sha256sum }}
{{ end }}
{{ end }}

{{ define "ca_init_container" }}
{{ if .root.Values.general.ca_bundle_pem }}
initContainers:
-   name: prepare-ca-bundle
    image: {{ include "image_repository" .root }}/{{ .image }}:{{ include "image_tag" .root }}
    securityContext:
        runAsUser: 0
        runAsNonRoot: false
        allowPrivilegeEscalation: false
        capabilities:
            drop: ["ALL"]
    command: ["python", "-c"]
    args:
    - |
        from pathlib import Path
        from requests.certs import where
        sources = [where(), "/etc/infrabox/ca-source/extra-ca.pem"]
        kubernetes_ca = Path("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
        if kubernetes_ca.is_file():
            sources.append(str(kubernetes_ca))
        bundle = Path("/etc/infrabox/ca/ca-bundle.pem")
        bundle.write_bytes(b"\n".join(Path(source).read_bytes() for source in sources) + b"\n")
        bundle.chmod(0o444)
    volumeMounts:
    -   name: client-ca-source
        mountPath: /etc/infrabox/ca-source
        readOnly: true
    -   name: client-ca-bundle
        mountPath: /etc/infrabox/ca
{{ end }}
{{ end }}

{{ define "env_ca" }}
{{ if .Values.general.ca_bundle_pem }}
-   name: REQUESTS_CA_BUNDLE
    value: /etc/infrabox/ca/ca-bundle.pem
{{ end }}
{{ end }}

{{ define "mounts_ca" }}
{{ if .Values.general.ca_bundle_pem }}
-   name: client-ca-bundle
    mountPath: /etc/infrabox/ca
    readOnly: true
{{ end }}
{{ end }}

{{ define "volumes_ca" }}
{{ if .Values.general.ca_bundle_pem }}
-   name: client-ca-source
    configMap:
        name: infrabox-client-ca
-   name: client-ca-bundle
    emptyDir: {}
{{ end }}
{{ end }}
