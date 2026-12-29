"""Admin tasks: create a group, invite a user, mint and revoke an API key, read stats.

Needs an admin or owner key:
    DOCTHREAD_API_KEY=sk_live_<owner key> python sdk/python/examples/admin_keys.py
"""

from docthread_sdk import Client, PermissionDeniedError


def main() -> None:
    with Client(auto_refresh=True) as client:  # swaps the API key for a short-lived JWT
        try:
            me = client.auth.me()
        except PermissionDeniedError:
            print("This key cannot read its own profile")
            return
        print(f"Signed in as {me.user_id} ({me.role}) in tenant {me.tenant_id}")

        client.admin.groups.create("field-crew", "Line workers and supervisors")
        user = client.admin.users.create("crew.lead@example.com", role="member", groups=["field-crew"])
        print(f"Invited {user.email} as {user.role}")

        created = client.admin.api_keys.create("ci-pipeline", role="member", expires_in_days=30)
        print(f"New key {created.prefix}... (store it now, it is shown once)")
        for key in client.admin.api_keys.list():
            print(f"  {key.id} {key.name} {key.prefix}")
        client.admin.api_keys.revoke(created.id)

        stats = client.admin.stats()
        print(f"requests_24h={stats.requests_24h} cache_hit_rate={stats.cache_hit_rate:.0%}")


if __name__ == "__main__":
    main()
