"""Create the project's limited logins (service principals) and save their secrets in .env.

Safe to run again: it only creates what is missing.

  pipeline   runs the pipeline. Must never be able to read the truth tables.
  backtest   the only login that may read the truth tables.
  ci         lets GitHub check the job definitions. No access to any data.
"""

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.iam import ComplexValue

from pipelines.platform_check.helpers import ENV_FILE, owner_client, read_env

NAMES = ("pipeline", "backtest", "ci")
# 180 days, in the format the API expects.
SECRET_LIFETIME = f"{180 * 24 * 60 * 60}s"


def ensure_identity(client: WorkspaceClient, name: str) -> str:
    """Create the login if needed, save its secret, and return its application ID."""
    display_name = f"assetiq-{name}"
    prefix = f"ASSETIQ_{name.upper()}"
    found = [p for p in client.service_principals.list() if p.display_name == display_name]
    if found:
        principal = found[0]
    else:
        principal = client.service_principals.create(
            display_name=display_name,
            active=True,
            entitlements=[
                ComplexValue(value="workspace-access"),
                ComplexValue(value="databricks-sql-access"),
            ],
        )
        print(f"created {display_name}")

    if f"{prefix}_CLIENT_SECRET" not in read_env():
        secret = client.service_principal_secrets_proxy.create(
            principal.id, lifetime=SECRET_LIFETIME
        )
        # The secret can only be read once, right now, so it goes straight into the private file.
        with ENV_FILE.open("a") as file:
            file.write(f"\n{prefix}_CLIENT_ID={principal.application_id}\n")
            file.write(f"{prefix}_CLIENT_SECRET={secret.secret}\n")
        print(f"saved a secret for {display_name} in .env")
    return principal.application_id


def main() -> None:
    client = owner_client(read_env())
    for name in NAMES:
        ensure_identity(client, name)


if __name__ == "__main__":
    main()
