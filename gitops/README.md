# platform-gitops (content for the GitOps repository)

Copy this folder into a separate `platform-gitops` repository. Argo CD in each environment's
cluster watches it and keeps the cluster in sync with Git.

```
argocd/project.yaml                  AppProject "platform" (what may be deployed, who may sync)
apps/ai-gateway/<env>/application.yaml   Argo CD Application for that environment
apps/ai-gateway/<env>/values.yaml        Environment overrides (image tag)
```

## How a change reaches an environment

1. The ai-gateway pipeline builds and scans the image.
2. With `DEPLOY_MODE=gitops` it updates `apps/ai-gateway/<env>/values.yaml` (image tag) and
   `application.yaml` (chart revision = the same commit):
   - test: committed directly to `main`, Argo CD syncs within minutes;
   - int and prod: a merge request is opened in this repository. Merging it is the approval.
3. Argo CD syncs, runs the post-sync ingestion job, and shows drift if anyone changes the
   cluster by hand (self-heal reverts it).

Rollback: revert the promotion commit or merge request. Argo CD returns to the previous version.

## One-time setup per cluster

1. Install Argo CD (if not present), with EntraID SSO for the UI.
2. `kubectl apply -f argocd/project.yaml`
3. `kubectl apply -f apps/ai-gateway/<env>/application.yaml`
4. Give Argo CD read access to the ai-gateway and platform-gitops repositories (deploy tokens).
5. Set `DEPLOY_MODE=gitops` and `GITOPS_TOKEN` in the ai-gateway CI/CD variables, then remove
   the cluster deploy permissions from the ai-gateway runner role.
