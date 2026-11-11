"""Deploy the BA agent to Vertex AI Agent Engine.

Run from ba_agent/:
    python -m deployment.deploy --project avy-gev --region us-central1 --bucket my-staging-bucket \
        --snow-url https://instance.service-now.com \
        --fast-model "projects/avy-gev/locations/us/publishers/google/models/gemini-3.1-flash-lite" \
        --drafter-model "projects/avy-gev/locations/us/publishers/google/models/gemini-3.5-flash"

Before deploying, create your secrets in Secret Manager:
    # If OAuth (default):
    for s in snow-client-id snow-client-secret snow-username snow-password; do
      gcloud secrets create $s --replication-policy=automatic
      printf '%s' 'SECRET_VALUE' | gcloud secrets versions add $s --data-file=-
    done

    # If API Key (SNOW_AUTH_MODE=apikey):
    gcloud secrets create snow-api-key --replication-policy=automatic
    printf '%s' 'API_KEY_VALUE' | gcloud secrets versions add snow-api-key --data-file=-

And grant the Agent Engine service account (service-PROJECT_NUMBER@gcp-sa-aiplatform-re.iam.gserviceaccount.com)
roles/secretmanager.secretAccessor (and roles/storage.objectCreator on FDD_OUTPUT_BUCKET).
"""

import argparse
import os
import sys

import vertexai
from google.cloud.aiplatform_v1.types import SecretRef
from vertexai import agent_engines

from fdd_agent import config
from fdd_agent.agent import root_agent


def main() -> None:
    p = argparse.ArgumentParser(description="Deploy the BA FDD Agent to Vertex AI Agent Engine.")
    p.add_argument("--project", required=True, help="GCP project ID")
    p.add_argument("--region", default="us-central1", help="Vertex AI deployment region (e.g. us-central1)")
    p.add_argument("--bucket", required=True, help="Staging bucket name (no gs://)")
    p.add_argument("--snow-url", default=config.SNOW_INSTANCE_URL, help="ServiceNow instance URL")
    p.add_argument("--snow-auth-mode", default=config.SNOW_AUTH_MODE, choices=["oauth", "basic", "apikey"])
    p.add_argument("--snow-table", default=config.SNOW_TASK_TABLE, help="ServiceNow task table (e.g. sc_task)")
    p.add_argument("--fast-model", default=config.FAST_MODEL, help="Model for context synthesis")
    p.add_argument("--drafter-model", default=config.DRAFTER_MODEL, help="Model for drafting and review")
    p.add_argument("--output-bucket", default=config.FDD_OUTPUT_BUCKET, help="GCS bucket for generated FDDs (no gs://)")
    p.add_argument("--knowledge-bucket", default=config.KNOWLEDGE_GCS_BUCKET, help="GCS bucket for Knowledge Fabric documents (no gs://)")
    p.add_argument("--datastore-id", default=config.VERTEX_SEARCH_DATASTORE_ID, help="Vertex AI Search Data Store ID")
    p.add_argument("--update", default="", help="Existing reasoningEngine resource name to update")
    a = p.parse_args()

    if not a.snow_url:
        sys.exit("Error: --snow-url is required (or set SNOW_INSTANCE_URL in environment)")

    # extra_packages uploads the whole fdd_agent folder -> never ship local .env secrets.
    if os.path.exists(os.path.join("fdd_agent", ".env")):
        sys.exit(
            "Security check: 'fdd_agent/.env' exists and would be bundled into the deployment package.\n"
            "Rename it temporarily before deploying:\n"
            "    mv fdd_agent/.env .env.local\n"
            "Then run deploy, and rename it back afterwards."
        )

    if os.path.exists(os.path.join("fdd_agent", "templates", "fdd_base.docx")):
        print("Note: Including templates/fdd_base.docx for letterhead styling.")

    print(f"Initializing Vertex AI (Project: {a.project}, Region: {a.region}, Staging: gs://{a.bucket})...")
    vertexai.init(project=a.project, location=a.region, staging_bucket=f"gs://{a.bucket}")
    app = agent_engines.AdkApp(agent=root_agent, enable_tracing=True)

    env_vars = {
        "GOOGLE_GENAI_USE_VERTEXAI": "TRUE",
        "GOOGLE_CLOUD_PROJECT": a.project,
        "GOOGLE_CLOUD_LOCATION": a.region,
        "SNOW_INSTANCE_URL": a.snow_url,
        "SNOW_AUTH_MODE": a.snow_auth_mode,
        "SNOW_TASK_TABLE": a.snow_table,
        "FAST_MODEL": a.fast_model,
        "DRAFTER_MODEL": a.drafter_model,
        "FDD_OUTPUT_BUCKET": a.output_bucket,
        "KNOWLEDGE_GCS_BUCKET": a.knowledge_bucket,
        "VERTEX_SEARCH_DATASTORE_ID": a.datastore_id,
        "ENABLE_KNOWLEDGE_FABRIC": "TRUE",
    }


    if a.snow_auth_mode == "apikey":
        env_vars["SNOW_API_KEY"] = SecretRef(secret="snow-api-key", version="latest")
    elif a.snow_auth_mode == "basic":
        env_vars["SNOW_USERNAME"] = SecretRef(secret="snow-username", version="latest")
        env_vars["SNOW_PASSWORD"] = SecretRef(secret="snow-password", version="latest")
    else:  # oauth
        env_vars["SNOW_CLIENT_ID"] = SecretRef(secret="snow-client-id", version="latest")
        env_vars["SNOW_CLIENT_SECRET"] = SecretRef(secret="snow-client-secret", version="latest")
        env_vars["SNOW_USERNAME"] = SecretRef(secret="snow-username", version="latest")
        env_vars["SNOW_PASSWORD"] = SecretRef(secret="snow-password", version="latest")

    with open("requirements.txt") as f:
        requirements = [line.strip() for line in f if line.strip() and not line.startswith("#")]

    kwargs = dict(
        agent_engine=app,
        requirements=requirements,
        extra_packages=["./fdd_agent"],
        display_name="BA FDD Agent",
        description="Generates Functional Design Documents from ServiceNow SC Tasks with strict traceability.",
        env_vars=env_vars,
    )

    print(f"Submitting deployment to Agent Engine (Models: Fast={a.fast_model}, Drafter={a.drafter_model})...")
    remote = agent_engines.update(resource_name=a.update, **kwargs) if a.update else agent_engines.create(**kwargs)

    print("\n================ DEPLOYMENT SUCCESSFUL ================")
    print("Resource Name:", remote.resource_name)
    print("Pass this resource name to your agent router.")
    print("=======================================================\n")


if __name__ == "__main__":
    main()
