"""Create the project's limited logins (service principals) and save their secrets in .env.

Safe to run again: it only creates what is missing.

  pipeline   runs the pipeline. Must never be able to read the truth tables.
  backtest   the only login that may read the truth tables.
  ci         lets GitHub check the job definitions. No access to any data.
  simulator  plays the outside supplier. May drop landing files, and nothing else.
  trainer    trains the model. The only one that reads the labels, next to the backtest.
  reader     for Power BI. Can read gold, and nothing else.
"""

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.catalog import PermissionsChange, Privilege
from databricks.sdk.service.iam import (
    AccessControlRequest,
    ComplexValue,
    GrantRule,
    PermissionLevel,
    RuleSetUpdateRequest,
)

from pipelines.workspace import CATALOG, ENV_FILE, owner_client, read_env

NAMES = ("pipeline", "backtest", "ci", "simulator", "trainer", "reader")
# 180 days, in the format the API expects.
SECRET_LIFETIME = f"{180 * 24 * 60 * 60}s"
RUN_AS_ROLE = "roles/servicePrincipal.user"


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


def let_owner_run_jobs_as(client: WorkspaceClient, application_id: str) -> None:
    """Creating a login doesn't include the right to start jobs under its name. Add it."""
    login = f"accounts/{client.config.account_id}/servicePrincipals/{application_id}"
    name = f"{login}/ruleSets/default"
    rules = client.account_access_control_proxy.get_rule_set(name=name, etag="")
    me = f"users/{client.current_user.me().user_name}"
    grants = list(rules.grant_rules or [])
    if any(g.role == RUN_AS_ROLE and me in (g.principals or []) for g in grants):
        return
    grants.append(GrantRule(role=RUN_AS_ROLE, principals=[me]))
    client.account_access_control_proxy.update_rule_set(
        name=name, rule_set=RuleSetUpdateRequest(name=name, etag=rules.etag, grant_rules=grants)
    )
    print("the owner can now start jobs as this login")


def let_read_job_code(client: WorkspaceClient, application_id: str) -> None:
    """The pipeline login runs code that the owner deploys, so it has to be able to read it."""
    home = f"/Workspace/Users/{client.current_user.me().user_name}/.bundle/assetiq"
    client.workspace.mkdirs(home)
    folder = client.workspace.get_status(home)
    client.permissions.update(
        "directories",
        str(folder.object_id),
        access_control_list=[
            AccessControlRequest(
                service_principal_name=application_id, permission_level=PermissionLevel.CAN_READ
            )
        ],
    )


def main() -> None:
    client = owner_client(read_env())
    ids = {name: ensure_identity(client, name) for name in NAMES}
    for name in ("pipeline", "backtest", "simulator", "trainer", "reader"):
        # Opens the door to the catalog. The bundle decides per schema what they can do inside.
        client.grants.update(
            "catalog",
            CATALOG,
            changes=[PermissionsChange(add=[Privilege.USE_CATALOG], principal=ids[name])],
        )
    for name in ("pipeline", "backtest", "trainer"):
        let_owner_run_jobs_as(client, ids[name])
        let_read_job_code(client, ids[name])


if __name__ == "__main__":
    main()
