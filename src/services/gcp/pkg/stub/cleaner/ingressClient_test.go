package cleaner

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/sirupsen/logrus"
	apiExtV1Beta1 "k8s.io/api/extensions/v1beta1"
	apiErrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/rest"
)

const ingressPath = "/apis/networking.k8s.io/v1/namespaces/test/ingresses"

func ingressTestClient(t *testing.T, handler http.HandlerFunc) (*networkingIngressClient, *kubernetes.Clientset, func()) {
	t.Helper()
	server := httptest.NewServer(handler)
	cs, err := kubernetes.NewForConfig(&rest.Config{Host: server.URL})
	if err != nil {
		server.Close()
		t.Fatal(err)
	}
	return &networkingIngressClient{client: cs.NetworkingV1().RESTClient(), namespace: "test"}, cs, server.Close
}

func TestNetworkingIngressCleanupUsesStableAPI(t *testing.T) {
	deleted := false
	client, _, closeServer := ingressTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != ingressPath {
			t.Errorf("unexpected endpoint: %s", r.URL.Path)
			http.NotFound(w, r)
			return
		}
		if r.URL.Query().Get("includeUninitialized") != "" {
			t.Error("removed includeUninitialized parameter was sent")
		}
		w.Header().Set("Content-Type", "application/json")
		switch r.Method {
		case http.MethodGet:
			fmt.Fprint(w, `{"apiVersion":"networking.k8s.io/v1","kind":"IngressList","items":[{"metadata":{"name":"web","namespace":"test"}}]}`)
		case http.MethodDelete:
			options := metav1.DeleteOptions{}
			if err := json.NewDecoder(r.Body).Decode(&options); err != nil {
				t.Error(err)
			}
			if options.PropagationPolicy == nil || *options.PropagationPolicy != metav1.DeletePropagationForeground {
				t.Error("foreground deletion policy was not preserved")
			}
			deleted = true
			fmt.Fprint(w, `{"apiVersion":"v1","kind":"Status","status":"Success"}`)
		default:
			t.Errorf("unexpected method: %s", r.Method)
		}
	})
	defer closeServer()
	cleaner := NewK8sCleaner(nil, logrus.WithField("test", t.Name()))
	clean, err := cleaner.cleanAllIngressInNamespace("test", client)
	if err != nil || clean || !deleted {
		t.Fatalf("clean=%v deleted=%v err=%v", clean, deleted, err)
	}
}

func TestNetworkingIngressForceDeleteOnlyPatchesMetadata(t *testing.T) {
	patched := false
	client, _, closeServer := ingressTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPatch || r.URL.Path != ingressPath+"/web" {
			t.Errorf("unexpected request: %s %s", r.Method, r.URL.Path)
		}
		if r.Header.Get("Content-Type") != "application/merge-patch+json" {
			t.Error("expected merge patch")
		}
		patch := map[string]interface{}{}
		if err := json.NewDecoder(r.Body).Decode(&patch); err != nil {
			t.Error(err)
		}
		if len(patch) != 1 || patch["metadata"] == nil {
			t.Error("patch must not include spec or status")
		}
		metadata := patch["metadata"].(map[string]interface{})
		if len(metadata["finalizers"].([]interface{})) != 0 || metadata["deletionGracePeriodSeconds"] != float64(0) || metadata["resourceVersion"] != "7" {
			t.Errorf("unexpected metadata patch: %v", metadata)
		}
		patched = true
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{"apiVersion":"networking.k8s.io/v1","kind":"Ingress","metadata":{"name":"web"},"spec":{"ingressClassName":"nginx","rules":[{"http":{"paths":[{"path":"/","pathType":"Prefix","backend":{"service":{"name":"web","port":{"number":80}}}}]}}]}}`)
	})
	defer closeServer()
	ingress := &apiExtV1Beta1.Ingress{ObjectMeta: metav1.ObjectMeta{
		Name: "web", Namespace: "test", ResourceVersion: "7", Finalizers: []string{"test/finalizer"},
	}}
	now := time.Now()
	deletedAt := metav1.NewTime(now.Add(-2 * deletionPeriodTolerance))
	ingress.DeletionTimestamp = &deletedAt
	cleaner := NewK8sCleaner(nil, logrus.WithField("test", t.Name()))
	if err := cleaner.enableIngressForceDeleteIfNecessary(ingress, now, "test", client); err != nil || !patched {
		t.Fatalf("patched=%v err=%v", patched, err)
	}
}

func TestNetworkingIngressErrorsAreNotIgnored(t *testing.T) {
	client, _, closeServer := ingressTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusForbidden)
		fmt.Fprint(w, `{"apiVersion":"v1","kind":"Status","status":"Failure","reason":"Forbidden","message":"denied","code":403}`)
	})
	defer closeServer()
	if _, err := client.List(metav1.ListOptions{}); !apiErrors.IsForbidden(err) {
		t.Fatalf("expected Forbidden, got %v", err)
	}
	if err := client.DeleteCollection(&metav1.DeleteOptions{}, metav1.ListOptions{}); !apiErrors.IsForbidden(err) {
		t.Fatalf("expected Forbidden, got %v", err)
	}
}

func TestNamespaceCleanupSelectsNetworkingV1Ingress(t *testing.T) {
	ingressListed := false
	_, cs, closeServer := ingressTestClient(t, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.URL.Path == "/api/v1/namespaces" {
			fmt.Fprint(w, `{"apiVersion":"v1","kind":"NamespaceList","items":[{"metadata":{"name":"kube-system"}},{"metadata":{"name":"test"}}]}`)
			return
		}
		kind, version := "", "apps/v1"
		switch {
		case r.URL.Path == ingressPath:
			ingressListed = true
			kind, version = "IngressList", "networking.k8s.io/v1"
		case strings.HasSuffix(r.URL.Path, "/deployments"):
			kind = "DeploymentList"
		case strings.HasSuffix(r.URL.Path, "/statefulsets"):
			kind = "StatefulSetList"
		case strings.HasSuffix(r.URL.Path, "/daemonsets"):
			kind = "DaemonSetList"
		case strings.HasSuffix(r.URL.Path, "/jobs"):
			kind, version = "JobList", "batch/v1"
		default:
			t.Errorf("unexpected endpoint: %s", r.URL.Path)
			http.NotFound(w, r)
			return
		}
		fmt.Fprintf(w, `{"apiVersion":%q,"kind":%q,"items":[]}`, version, kind)
	})
	defer closeServer()
	cleaner := NewK8sCleaner(cs, logrus.WithField("test", t.Name()))
	clean, err := cleaner.cleanAllNamespaces(cs)
	if err != nil || !clean || !ingressListed {
		t.Fatalf("clean=%v ingressListed=%v err=%v", clean, ingressListed, err)
	}
}
