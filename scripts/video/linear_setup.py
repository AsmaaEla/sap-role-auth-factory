"""Point a Linear webhook at the local factory through a Cloudflare quick tunnel (personal Linear only).

    source scripts/video/live_env.sh                     # RAF_LINEAR_API_KEY from the Keychain
    uv run raf web --port 8765 &
    cloudflared tunnel --url http://127.0.0.1:8765        # prints https://<random>.trycloudflare.com
    uv run python scripts/video/linear_setup.py https://<random>.trycloudflare.com
    ...record...
    uv run python scripts/video/linear_setup.py --off     # removes the webhook again

Creates one webhook (Issue events, all public teams) with a fresh signing secret, gives the same
secret to the factory's real SAP workspace, and prints the team URL for RAF_LINEAR_TEAM_URL.
Neither the API key nor the secret is printed.
"""
import os
import secrets
import sys

import httpx

FACTORY = "http://127.0.0.1:8765"
LABEL = "RAF factory (demo video)"
LIVE = "live-sap-connection"


def gql(query: str, variables: dict | None = None) -> dict:
    r = httpx.post("https://api.linear.app/graphql", json={"query": query, "variables": variables or {}},
                   headers={"Authorization": os.environ["RAF_LINEAR_API_KEY"]}, timeout=30)
    r.raise_for_status()
    body = r.json()
    if body.get("errors"):
        raise SystemExit(f"Linear: {body['errors'][0].get('message')}")
    return body["data"]


def remove_old() -> int:
    hooks = gql("{ webhooks(first: 50) { nodes { id label } } }")["webhooks"]["nodes"]
    old = [h["id"] for h in hooks if h.get("label") == LABEL]
    for hid in old:
        gql("mutation($id: String!) { webhookDelete(id: $id) { success } }", {"id": hid})
    return len(old)


def main() -> None:
    if not os.environ.get("RAF_LINEAR_API_KEY"):
        raise SystemExit("RAF_LINEAR_API_KEY is not set: store the key in the Keychain ('Linear API key') "
                         "and source scripts/video/live_env.sh")
    if sys.argv[1:] == ["--off"]:
        print(f"removed {remove_old()} webhook(s)")
        return
    if len(sys.argv) != 2 or not sys.argv[1].startswith("https://"):
        raise SystemExit(__doc__)
    tunnel = sys.argv[1].rstrip("/")
    viewer = gql("{ viewer { email } }")["viewer"]["email"]
    if viewer.lower().endswith("@gorgias.com"):  # never the work workspace
        raise SystemExit("This Linear key belongs to a work account. Use a key from your personal Linear workspace.")

    fac = httpx.Client(base_url=FACTORY, timeout=30)
    fac.post("/api/session", json={"sandbox": LIVE}).raise_for_status()
    integ = fac.get("/api/integrations").json()
    path = integ["urls"]["linear"].split("/api/hooks/", 1)[1]
    if not path.startswith(LIVE + "/"):
        raise SystemExit(f"the factory did not join the real SAP workspace (got {path.split('/')[0]})")
    url = f"{tunnel}/api/hooks/{path}"

    removed = remove_old()
    secret = secrets.token_urlsafe(32)
    fac.post("/api/integrations/linear-secret", json={"secret": secret}).raise_for_status()
    hook = gql("""mutation($input: WebhookCreateInput!) { webhookCreate(input: $input) { success webhook { id enabled } } }""",
               {"input": {"url": url, "allPublicTeams": True, "resourceTypes": ["Issue"], "label": LABEL,
                          "secret": secret}})["webhookCreate"]
    if not hook["success"]:
        raise SystemExit("Linear did not create the webhook")

    me = gql("{ viewer { email organization { name urlKey } } teams(first: 5) { nodes { key name } } }")
    org, teams = me["viewer"]["organization"], me["teams"]["nodes"]
    print(f"webhook created (replaced {removed}) for workspace {org['name']!r}; signing secret set in the factory")
    for t in teams:
        print(f"  export RAF_LINEAR_TEAM_URL=https://linear.app/{org['urlKey']}/team/{t['key']}/active   # {t['name']}")


if __name__ == "__main__":
    main()
