"""Connects TikTok (through Buffer) once: python -m pipeline.social.buffer_connect

Run on the owner's own computer. Asks for the Buffer API key without showing it, checks that it
reaches the TikTok channel, and saves it straight into the GitHub repository's secrets.
"""
import getpass
import os
import sys

from pipeline.social import shorts
from pipeline.social.youtube_connect import save_secret


def main():
    print("Paste the Buffer key and press Enter. Nothing will show while you paste; that is normal.")
    key = getpass.getpass("Buffer key: ").strip()
    if not key:
        sys.exit("No key was pasted. Run this again.")
    os.environ["BUFFER_API_KEY"] = key
    try:
        name = shorts.tiktok_channel()["name"]
    except Exception as err:  # noqa: BLE001
        sys.exit(f"The key was not saved: {err}")
    print(f"Found the TikTok channel: {name}")
    save_secret("BUFFER_API_KEY", key)
    print("TikTok is connected.")


if __name__ == "__main__":
    main()
