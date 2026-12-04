"""Sign in as the YouTube channel's owner and print the refresh token the uploader uses. Run it once (see README.md)."""

from google_auth_oauthlib.flow import InstalledAppFlow

from autohighlights_common.jobs import require_env

from youtube import TOKEN_URI, UPLOAD_SCOPE

AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
# After sign-in Google sends the browser to http://localhost:<PORT>/, which `docker compose run -p` forwards here.
PORT = 8080


def main() -> None:
    client_config = {
        "installed": {
            "client_id": require_env("YOUTUBE_CLIENT_ID"),
            "client_secret": require_env("YOUTUBE_CLIENT_SECRET"),
            "auth_uri": AUTH_URI,
            "token_uri": TOKEN_URI,
        }
    }
    flow = InstalledAppFlow.from_client_config(client_config, scopes=[UPLOAD_SCOPE])
    # bind_addr: inside a container the redirect arrives on the container's network interface, not on localhost.
    # prompt=consent: Google only issues a new refresh token when the consent screen is shown.
    credentials = flow.run_local_server(
        host="localhost", bind_addr="0.0.0.0", port=PORT, open_browser=False, prompt="consent",
    )
    print()
    print("Signed in. Put this line in the .env file at the repo root:")
    print(f"YOUTUBE_REFRESH_TOKEN={credentials.refresh_token}")


if __name__ == "__main__":
    main()
