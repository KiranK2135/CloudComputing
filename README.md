# Cloud Computing

UG-21 Land Cover Explorer for IN3046 Cloud Computing. You draw an area on the map, pick a year and a classifier, and the app classifies Landsat 8 Collection 2 imagery on Google Earth Engine. The method is based on Ouchra et al. (2023).

Live site: https://ug21-frontend-3guyqrk32a-nw.a.run.app

Backend API docs: https://ug21-backend-3guyqrk32a-nw.a.run.app/docs

## Project layout

`earth_engine/` classification pipeline (Waleed)

`backend/` FastAPI backend, results cache and request log (Kiran)

`frontend/` Leaflet map served by nginx (Kiran)

`.github/workflows/` tests and the deploy pipeline (Johan)

`infra/setup_cicd.sh` one-time Google Cloud setup for the pipeline (Johan)

`notebooks/` how each part was built and tested

## Deployment

The backend and frontend both run on Cloud Run in europe-west2 (London).

Every push to `main` runs `.github/workflows/deploy.yml`, which:

1. runs the 37 tests
2. builds the backend and frontend Docker images if the tests pass
3. pushes them to Artifact Registry (`ug21` repo), tagged with the commit ID
4. deploys both to Cloud Run
5. calls `/health` on the backend and loads the frontend, so the run fails if either is down

If the tests fail nothing gets deployed, and Cloud Run keeps serving the last working version.

The Google Cloud side was set up once with `infra/setup_cicd.sh`.

## Security

GitHub logs in to Google Cloud with Workload Identity Federation instead of a service account key. Each run gets a short-lived token, so there's no key stored in GitHub that could leak. We went with this instead of keeping a key in Secret Manager or GitHub secrets, because if there's no key there's nothing to rotate or leak in the first place.

The identity provider only accepts tokens from `KiranK2135/CloudComputing`, and only the `main` branch is allowed to use the deploy account.

Each service account only has what it needs:

`ug21-deployer` (used by GitHub) can deploy to Cloud Run, push to the `ug21` repo and run services as the two accounts below. It needs Run Admin rather than Run Developer because making a service public means setting its IAM policy.

`ug21-backend` has Earth Engine Writer, Firestore user, service usage, and access to the results bucket only.

`ug21-frontend` has no roles, since it only serves files.

Other things we did:

both containers run as a non-root user

CORS only allows our frontend (and the local preview), so other websites can't call the API from a browser

the frontend sends security headers (CSP, X-Frame-Options and others)

the results bucket is private

2-Step Verification is on for the Google and GitHub accounts used to set up the pipeline

Cloud Audit Logs record every deployment and who made it. Since the pipeline was added, every deploy has been made by `ug21-deployer` and not a personal account.

## Data storage

Cloud Storage caches finished results as `results/<sha256 of the request>.json`, so the file names don't contain any coordinates. A cached result is reused for 6 hours, and the bucket deletes files after 30 days.

Firestore logs one document per request: endpoint, year, classifier, status, how long it took and whether it came from the cache. No IP addresses or drawn shapes are stored. New documents get an `expire_at` field set 30 days ahead, and a Firestore TTL policy deletes them after that.

## Cost

Cloud Run only charges while it's handling a request, and scales down to zero instances when nobody is using it.

The cache means a repeat request doesn't run Earth Engine again. From our request log, 59% of successful requests came from the cache, taking 0.12 s on average compared to 9.99 s without it.

Old results and logs delete themselves after 30 days.

A $10 a month billing budget emails the project owners at 50%, 90% and 100%, plus a forecast alert. We used an alerts-only budget rather than a spend cap, so the app doesn't get switched off without warning.

Spend so far in December 2026 is about $0.02.

The Google Cloud pricing calculator estimates about $2.23 a month for 1,000 requests a month (1 vCPU, 1 GiB, 1 minute per request, concurrency 10, London).

## Monitoring

The Cloud Run metrics page shows request count, latency, instance count, CPU and memory.

An uptime check calls `/health` every 15 minutes from several regions and checks the reply contains `"status":"ok"`. If it fails for a minute, an email alert is sent. The timeout is 30 s, because waking the app up after it has scaled to zero took about 9 s in our test.

Internal errors are written to Cloud Logging, and users only get a short error message.

## Running the tests

```
pip install -r requirements-earth-engine.txt -r backend/requirements.txt httpx
pytest -v
```

## References

City St George's, University of London (2026) *IN3046 Cloud Computing lecture slides: Cloud Security and Trust; Serverless Applications and Monitoring; Cloud Scalability*. Moodle.

Google Cloud (n.d.) *Configure Workload Identity Federation with deployment pipelines*. Available at: https://docs.cloud.google.com/iam/docs/workload-identity-federation-with-deployment-pipelines (Accessed: 25 December 2026).

Google Cloud (n.d.) *Create, edit, or delete budgets and budget alerts*. Available at: https://docs.cloud.google.com/billing/docs/how-to/budgets (Accessed: 25 December 2026).

Google Cloud (n.d.) *Create public uptime checks*. Available at: https://docs.cloud.google.com/monitoring/uptime-checks (Accessed: 25 December 2026).

Google Cloud (n.d.) *Manage data retention with TTL policies*. Available at: https://docs.cloud.google.com/firestore/docs/ttl (Accessed: 25 December 2026).

Google GitHub Actions (n.d.) *google-github-actions/auth*. Available at: https://github.com/google-github-actions/auth (Accessed: 22 December 2026).

Ouchra, H. et al. (2023) FULL REFERENCE FROM PROPOSAL

Vargo, S. (2021) *Enabling keyless authentication from GitHub Actions*. Google Cloud Blog. Available at: https://cloud.google.com/blog/products/identity-security/enabling-keyless-authentication-from-github-actions (Accessed: 25 December 2026).
