# Deploying the demo to Azure

The demo runs on Azure Container Apps with half a CPU and 1 GB of memory. It stops when nobody is
visiting, so the first visit after a quiet spell takes longer.

**Cost.** Azure's [free monthly amount](https://learn.microsoft.com/en-us/azure/container-apps/billing)
is 180,000 vCPU-seconds, 360,000 GiB-seconds and 2 million requests. At this size that is 100 hours
of running time a month. At most one copy runs. Beyond the free amount, use is taken from your
credit. [Azure for Students](https://azure.microsoft.com/en-us/free/students) needs no credit card,
and is disabled rather than billed when its credit runs out.

## One-time setup

1. Get this repository's sign-in subject. New GitHub repositories include numeric ids in it, so
   older guides give the wrong value.

   ```bash
   gh api repos/OWNER/REPO/actions/oidc/customization/sub --jq .sub_claim_prefix
   ```

2. Open [Azure Cloud Shell](https://shell.azure.com) (Bash), upload `infra/setup.sh` and run it with
   that value. Student accounts can only use some regions, so pass another region if it refuses.

   ```bash
   bash setup.sh "repo:OWNER@1/REPO@2" centralindia
   ```

3. Save the three ids it prints:

   ```bash
   gh variable set AZURE_CLIENT_ID --body "..."
   gh variable set AZURE_TENANT_ID --body "..."
   gh variable set AZURE_SUBSCRIPTION_ID --body "..."
   ```

4. Run the **Deploy demo** workflow. It ends by testing the live site and prints the address.

   Azure can only read a public image. In a private repository the image is private too, so make
   the package public in its GitHub settings first.

After that, every push to `main` that changes the demo deploys it.

## Remove everything

```bash
az group delete --name slowguard
```

## Run it locally

```bash
docker build -f demo/Dockerfile -t slowguard-demo .
docker run --rm -p 127.0.0.1:8080:8080 slowguard-demo
```

## Security

- Visitors send only numbers within limits and menu choices. No SQL or free text reaches the server.
- PostgreSQL runs inside the same container with no network port, as a non-root user.
- GitHub signs in to Azure with a short-lived token. Only the `main` branch can do so, and it can
  only change the `slowguard` resource group.
