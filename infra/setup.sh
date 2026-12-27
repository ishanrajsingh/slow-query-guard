#!/usr/bin/env bash
# One-time Azure setup. Run it in Azure Cloud Shell (https://shell.azure.com, Bash).
#
#   bash setup.sh <github-subject-prefix> [region]
#
# It creates a resource group and an identity that only this repository's main branch can use.
# The identity can change that resource group and nothing else. No password is created.
set -euo pipefail

subject=${1:?give the subject prefix, see docs/deploy.md}
region=${2:-centralindia}
group=slowguard
identity=slowguard-github

az provider register --namespace Microsoft.App --wait
az provider register --namespace Microsoft.ManagedIdentity --wait
az group create --name "$group" --location "$region" --output none
az identity create --resource-group "$group" --name "$identity" --location "$region" --output none
az identity federated-credential create --resource-group "$group" --identity-name "$identity" \
  --name github-main --issuer https://token.actions.githubusercontent.com \
  --subject "$subject:ref:refs/heads/main" --audiences api://AzureADTokenExchange --output none
az role assignment create --role Contributor --assignee-principal-type ServicePrincipal \
  --assignee-object-id "$(az identity show -g "$group" -n "$identity" --query principalId -o tsv)" \
  --scope "$(az group show --name "$group" --query id -o tsv)" --output none

echo
echo "Done. These three ids are not secrets:"
echo "AZURE_CLIENT_ID=$(az identity show -g "$group" -n "$identity" --query clientId -o tsv)"
echo "AZURE_TENANT_ID=$(az account show --query tenantId -o tsv)"
echo "AZURE_SUBSCRIPTION_ID=$(az account show --query id -o tsv)"
