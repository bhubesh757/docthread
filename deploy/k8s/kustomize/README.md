# Kustomize overlays (optional)

For teams that manage everything with Kustomize or Argo CD/Flux "kustomize" apps. The base inflates the Helm
chart in deploy/helm/docthread, and each overlay patches it. Helm itself is the main, documented path (docs/21).

    kustomize build --enable-helm --load-restrictor LoadRestrictionsNone deploy/k8s/kustomize/overlays/dev | kubectl apply -f -
    kustomize build --enable-helm --load-restrictor LoadRestrictionsNone deploy/k8s/kustomize/overlays/production > rendered.yaml

`--load-restrictor LoadRestrictionsNone` is needed because the chart lives outside the kustomize folder.
