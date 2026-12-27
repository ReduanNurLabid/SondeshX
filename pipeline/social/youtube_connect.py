"""Connects the YouTube channel once: python -m pipeline.social.youtube_connect

Run on the owner's own computer. Opens Google's sign-in, asks for permission to upload videos
only, and saves the three keys straight into the GitHub repository's secrets with the `gh`
command. No key is ever printed or written to disk.
"""
import base64
import hashlib
import http.server
import json
import secrets
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

REPO = "ReduanNurLabid/SondeshX"
SCOPE = "https://www.googleapis.com/auth/youtube.upload"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
WAIT_SECONDS = 600


def key_file() -> Path:
    if len(sys.argv) > 1:
        return Path(sys.argv[1])
    found = sorted((Path.home() / "Downloads").glob("client_secret*.json"), key=lambda p: p.stat().st_mtime)
    if not found:
        sys.exit("No client_secret file in your Downloads folder. Click Download JSON in Google Cloud first.")
    return found[-1]


def wait_for_code(server, state: str) -> str:
    """The code Google sends back to this computer. Other requests (a favicon) are ignored."""
    while not server.answer:
        server.handle_request()
        if server.expired:
            sys.exit("No answer from Google within 10 minutes. Run this again.")
    answer = server.answer
    if answer.get("state") != state:
        sys.exit("The answer did not match this sign-in. Run this again.")
    if "code" not in answer:
        sys.exit(f"Google did not give permission: {answer.get('error', 'unknown')}")
    return answer["code"]


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - name required by http.server
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
        known = "code" in query or "error" in query
        if known:
            self.server.answer = query
        self.send_response(200 if known else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<h2>Done. You can close this tab and go back to the terminal.</h2>" if known else b"")

    def log_message(self, *args):  # the address holds the code: never log it
        pass


class Server(http.server.HTTPServer):
    answer = None
    expired = False
    timeout = WAIT_SECONDS

    def handle_timeout(self):
        self.expired = True


def exchange(client: dict, code: str, verifier: str, redirect: str) -> str:
    body = urllib.parse.urlencode({
        "client_id": client["client_id"], "client_secret": client["client_secret"], "code": code,
        "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": redirect}).encode()
    try:
        with urllib.request.urlopen(TOKEN_URL, data=body, timeout=30) as r:
            reply = json.load(r)
    except urllib.error.HTTPError as err:
        sys.exit(f"Google refused the sign-in ({err.code}). Run this again.")
    if SCOPE not in reply.get("scope", "").split():
        sys.exit("The upload permission was not ticked. Run this again and allow it.")
    if not reply.get("refresh_token"):
        sys.exit("Google sent no lasting key. Run this again.")
    return reply["refresh_token"]


def save_secret(name: str, value: str):
    # Through stdin, so the value never shows in the process list.
    done = subprocess.run(["gh", "secret", "set", name, "--repo", REPO], input=value.encode(), capture_output=True)
    if done.returncode:
        sys.exit(f"Could not save {name} in GitHub: {done.stderr.decode(errors='replace')[:300]}")
    print(f"Saved {name}")


def main():
    if subprocess.run(["gh", "auth", "status"], capture_output=True).returncode:
        sys.exit("The gh command is not signed in to GitHub. Run: gh auth login")
    path = key_file()
    client = json.loads(path.read_text(encoding="utf-8")).get("installed")
    if not client:
        sys.exit("That key is not for a Desktop app. Create one with the type Desktop app.")

    server = Server(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    webbrowser.open(AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent select_account", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"}))
    print("Your browser is open. Choose the Sondesh Express channel and allow uploads.")
    refresh = exchange(client, wait_for_code(server, state), verifier, redirect)

    save_secret("YT_CLIENT_ID", client["client_id"])
    save_secret("YT_CLIENT_SECRET", client["client_secret"])
    save_secret("YT_REFRESH_TOKEN", refresh)
    print(f"YouTube is connected. You can now delete {path}")


if __name__ == "__main__":
    main()
