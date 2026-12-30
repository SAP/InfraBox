package cleaner

import (
	"encoding/json"
	"fmt"

	apiExtV1Beta1 "k8s.io/api/extensions/v1beta1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/kubernetes/scheme"
	"k8s.io/client-go/rest"
)

// The service pins client-go to Kubernetes 1.9.3, which has no typed v1
// Ingress client. Use the stable endpoint directly, retaining the legacy types
// only as metadata carriers for the existing cleaner and its mocks. Never PUT
// these legacy objects: that would discard v1 spec fields such as pathType.
type ingressClient interface {
	List(metav1.ListOptions) (*apiExtV1Beta1.IngressList, error)
	Update(*apiExtV1Beta1.Ingress) (*apiExtV1Beta1.Ingress, error)
	DeleteCollection(*metav1.DeleteOptions, metav1.ListOptions) error
}

type networkingIngressClient struct {
	client    rest.Interface
	namespace string
}

func (c *networkingIngressClient) path() string {
	return fmt.Sprintf("/apis/networking.k8s.io/v1/namespaces/%s/ingresses", c.namespace)
}

func (c *networkingIngressClient) List(options metav1.ListOptions) (*apiExtV1Beta1.IngressList, error) {
	// includeUninitialized was removed from modern Kubernetes list requests.
	options.IncludeUninitialized = false
	raw, err := c.client.Get().AbsPath(c.path()).VersionedParams(&options, scheme.ParameterCodec).Do().Raw()
	if err != nil {
		return nil, err
	}
	list := &apiExtV1Beta1.IngressList{}
	if err := json.Unmarshal(raw, list); err != nil {
		return nil, err
	}
	return list, nil
}

func (c *networkingIngressClient) Update(ingress *apiExtV1Beta1.Ingress) (*apiExtV1Beta1.Ingress, error) {
	patch, err := json.Marshal(map[string]interface{}{
		"metadata": map[string]interface{}{
			"resourceVersion":            ingress.ResourceVersion,
			"finalizers":                 ingress.Finalizers,
			"deletionGracePeriodSeconds": ingress.DeletionGracePeriodSeconds,
		},
	})
	if err != nil {
		return nil, err
	}
	raw, err := c.client.Patch(types.MergePatchType).AbsPath(c.path(), ingress.Name).Body(patch).Do().Raw()
	if err != nil {
		return nil, err
	}
	updated := &apiExtV1Beta1.Ingress{}
	if err := json.Unmarshal(raw, updated); err != nil {
		return nil, err
	}
	return updated, nil
}

func (c *networkingIngressClient) DeleteCollection(options *metav1.DeleteOptions, listOptions metav1.ListOptions) error {
	listOptions.IncludeUninitialized = false
	body, err := json.Marshal(options)
	if err != nil {
		return err
	}
	return c.client.Delete().AbsPath(c.path()).VersionedParams(&listOptions, scheme.ParameterCodec).Body(body).Do().Error()
}
