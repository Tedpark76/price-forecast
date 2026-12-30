#!/usr/bin/env bash
# Google Cloud Shell 에 전체를 붙여 넣어 한 번만 실행합니다.
PROJECT_ID="project-0e073c66-9c7f-4147-80a"
SA_EMAIL="price-forecast@project-0e073c66-9c7f-4147-80a.iam.gserviceaccount.com"
REPO="Tedpark76/price-forecast"

gcloud config set project "$PROJECT_ID"
gcloud services enable iamcredentials.googleapis.com sts.googleapis.com sheets.googleapis.com
NUM=$(gcloud projects describe "$PROJECT_ID" --format="value(projectNumber)")

gcloud iam workload-identity-pools create github --location=global

gcloud iam workload-identity-pools providers create-oidc gold --location=global \
  --workload-identity-pool=github \
  --issuer-uri="https://token.actions.githubusercontent.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
  --attribute-condition="assertion.repository=='$REPO'"

gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
  --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/$NUM/locations/global/workloadIdentityPools/github/attribute.repository/$REPO"

echo
echo "GitHub 변수 WIF_PROVIDER 에 넣을 값:"
echo "projects/$NUM/locations/global/workloadIdentityPools/github/providers/gold"
