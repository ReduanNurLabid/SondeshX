"""Connects the Facebook Page (and its Instagram) again: python -m pipeline.social.facebook_connect

Needed when Facebook ended the old connection, for example after a password change. Run on the
owner's own computer. Asks for a token from the Graph API Explorer and the app's id and secret
without showing them, turns them into a Page token that does not run out, checks what it may do,
and saves it straight into the GitHub repository's secrets.
"""
import getpass
import sys

import requests

from pipeline.social.post_reel import GRAPH, _facebook_ok
from pipeline.social.youtube_connect import save_secret

NEEDED = ("pages_show_list", "pages_read_engagement", "pages_manage_posts", "pages_manage_engagement",
          "read_insights", "instagram_basic", "instagram_content_publish")


def _get(path: str, **params) -> dict:
    try:
        return _facebook_ok(requests.get(f"{GRAPH}/{path}", params=params, timeout=30)).json()
    except requests.HTTPError as err:
        sys.exit(f"Nothing was saved. Facebook said: {err}")
    except requests.RequestException as err:      # its text would hold the address, and so the token
        sys.exit(f"Nothing was saved. Could not reach Facebook ({type(err).__name__}).")


def connect(token: str, app_id: str, app_secret: str, choose=input) -> dict:
    """The Page to post to: {"id", "name", "token"}. Ends the program with a clear reason otherwise."""
    allowed = {p["permission"] for p in _get("me/permissions", access_token=token)["data"] if p.get("status") == "granted"}
    missing = [p for p in NEEDED if p not in allowed]
    if missing:
        sys.exit("Nothing was saved. Add these permissions in the Graph API Explorer and make a new token:\n  "
                 + "\n  ".join(missing))
    long = _get("oauth/access_token", grant_type="fb_exchange_token", client_id=app_id, client_secret=app_secret,
                fb_exchange_token=token)["access_token"]
    pages = _get("me/accounts", fields="id,name,access_token", limit=100, access_token=long)["data"]
    if not pages:
        sys.exit("Nothing was saved. This token reaches no Page: choose Sondesh Express when Facebook asks which Pages to allow.")
    for n, page in enumerate(pages, 1):
        print(f"  {n}. {page['name']}")
    answer = choose("Which Page is Sondesh Express? Type its number: ").strip()
    if not answer.isdigit() or not 1 <= int(answer) <= len(pages):
        sys.exit("Nothing was saved. That is not one of the numbers.")
    page = pages[int(answer) - 1]
    about = _get("debug_token", input_token=page["access_token"], access_token=f"{app_id}|{app_secret}")["data"]
    if not about.get("is_valid") or about.get("expires_at"):
        sys.exit("Nothing was saved. Facebook gave a token that runs out. Run this again with a fresh token.")
    found = _get(page["id"], fields="instagram_business_account", access_token=page["access_token"])
    print("Instagram: " + ("connected" if found.get("instagram_business_account") else "NOT connected to this Page"))
    return {"id": page["id"], "name": page["name"], "token": page["access_token"]}


def main():
    print("Paste each value and press Enter. Nothing will show while you paste; that is normal.")
    values = [getpass.getpass(f"{name}: ").strip() for name in ("Token from the Graph API Explorer", "App ID", "App secret")]
    if not all(values):
        sys.exit("Something was left empty. Run this again.")
    page = connect(*values)
    save_secret("FB_PAGE_TOKEN", page["token"])
    save_secret("FB_PAGE_ID", page["id"])
    print(f"Facebook is connected: {page['name']}")


if __name__ == "__main__":
    main()
