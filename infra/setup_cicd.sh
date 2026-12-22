#!/bin/bash
# one-time setup for the deploy pipeline, run in cloud shell as project owner

gcloud config set project in3046-ug-21

gcloud services enable artifactregistry.googleapis.com run.googleapis.com iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com

gcloud artifacts repositories create ug21 --repository-format=docker --location=europe-west2 --description="UG-21 container images"

gcloud iam service-accounts create ug21-deployer --display-name="UG-21 GitHub Actions deployer"

gcloud projects add-iam-policy-binding in3046-ug-21 --member="serviceAccount:ug21-deployer@in3046-ug-21.iam.gserviceaccount.com" --role="roles/run.admin" --condition=None

gcloud artifacts repositories add-iam-policy-binding ug21 --location=europe-west2 --member="serviceAccount:ug21-deployer@in3046-ug-21.iam.gserviceaccount.com" --role="roles/artifactregistry.writer"

gcloud iam service-accounts add-iam-policy-binding ug21-backend@in3046-ug-21.iam.gserviceaccount.com --member="serviceAccount:ug21-deployer@in3046-ug-21.iam.gserviceaccount.com" --role="roles/iam.serviceAccountUser"

gcloud iam service-accounts add-iam-policy-binding ug21-frontend@in3046-ug-21.iam.gserviceaccount.com --member="serviceAccount:ug21-deployer@in3046-ug-21.iam.gserviceaccount.com" --role="roles/iam.serviceAccountUser"

gcloud iam workload-identity-pools create github --location=global --display-name="GitHub Actions"

gcloud iam workload-identity-pools providers create-oidc github-oidc --location=global --workload-identity-pool=github --display-name="GitHub OIDC" --issuer-uri="https://token.actions.githubusercontent.com" --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref" --attribute-condition="assertion.repository=='KiranK2135/CloudComputing'"

gcloud iam service-accounts add-iam-policy-binding ug21-deployer@in3046-ug-21.iam.gserviceaccount.com --role="roles/iam.workloadIdentityUser" --member="principalSet://iam.googleapis.com/projects/288288897852/locations/global/workloadIdentityPools/github/attribute.ref/refs/heads/main"
