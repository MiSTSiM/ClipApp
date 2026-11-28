"""Social uploads: credential store, platform limits, YouTube/TikTok uploaders.

Pure upload logic — no server imports. Credentials live under config/ and
never appear in logs or error messages.
"""
import json
import os
from pathlib import Path

from googleapiclient.http import MediaFileUpload

ROOT = Path(__file__).resolve().parent if "__file__" in globals() else Path(os.getcwd())
CONFIG_DIR = ROOT / "config"
CONFIG_DIR.mkdir(exist_ok=True)

# Public platform-side limits (chars). Enforced with a clear error, never a
# silent truncation: the user should see WHY their title did not fit.
TITLE_LIMITS = {"youtube": 100, "tiktok": 2200}

# YouTube OAuth scope for uploading videos (verbatim — do not widen).
YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube.upload"


def _creds_path() -> Path:
    return CONFIG_DIR / "creds.json"


def load_creds() -> dict:
    try:
        with open(_creds_path(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def save_creds(creds: dict) -> None:
    CONFIG_DIR.mkdir(exist_ok=True)
    with open(_creds_path(), "w", encoding="utf-8") as f:
        json.dump(creds, f)


def creds_status() -> dict:
    """Which platforms have usable credentials right now."""
    return {
        "youtube": (CONFIG_DIR / "token.json").exists(),
        "tiktok": bool(str(load_creds().get("tiktok_sessionid") or "").strip()),
    }


_PRIVACY_LEVELS = ("public", "unlisted", "private")


def enforce_privacy(privacy: str) -> str:
    """Validate a YouTube privacy status."""
    p = str(privacy or "public").strip().lower()
    if p not in _PRIVACY_LEVELS:
        raise ValueError(
            f"Invalid privacy '{privacy}' - expected one of {', '.join(_PRIVACY_LEVELS)}")
    return p


def enforce_title_limit(platform: str, title: str) -> str:
    limit = TITLE_LIMITS.get(platform, 2200)
    if len(title) > limit:
        raise ValueError(
            f"{platform} title is {len(title)} chars; the limit is {limit}.")
    return title


# --- YouTube (official Data API v3) -----------------------------------------

def _get_credentials() -> "google.oauth2.credentials.Credentials":
    """Authorized user credentials, refreshing or running the OAuth flow.

    First connect opens the local browser (run_local_server) — acceptable at
    app runtime for a personal tool. Token persists to config/token.json.
    """
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token_path = CONFIG_DIR / "token.json"
    secrets_path = CONFIG_DIR / "client_secret.json"
    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path),
                                                      [YOUTUBE_SCOPE])
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except Exception as exc:
            raise RuntimeError(
                "YouTube token expired — run Connect YouTube again.") from exc
    elif not creds or not creds.valid:
        if not secrets_path.exists():
            raise RuntimeError(
                "Connect YouTube: add client_secret.json to config/ first "
                "(Google Cloud Console → OAuth client → Desktop app).")
        flow = InstalledAppFlow.from_client_secrets_file(
            str(secrets_path), [YOUTUBE_SCOPE])
        creds = flow.run_local_server(port=0)
    with open(token_path, "w", encoding="utf-8") as f:
        f.write(creds.to_json())
    return creds


def _youtube_client():
    """Built youtube client; module-level so tests can monkeypatch it."""
    from googleapiclient.discovery import build
    return build("youtube", "v3", credentials=_get_credentials())


def youtube_upload(video_path: str, title: str, description: str = "",
                   privacy: str = "public", tags: list[str] | None = None,
                   progress=None) -> str:
    """Resumable upload of one video; returns the youtube video id."""
    title = enforce_title_limit("youtube", title)
    privacy = enforce_privacy(privacy)
    if not os.path.exists(video_path):
        raise RuntimeError(f"Video file missing: {video_path!r}")
    youtube = _youtube_client()
    media = MediaFileUpload(video_path, chunksize=8 * 1024 * 1024,
                            resumable=True)
    request = youtube.videos().insert(
        part="snippet,status",
        body={
            "snippet": {"title": title, "description": description,
                        "categoryId": "22",
                        "tags": [t.strip() for t in (tags or []) if t.strip()]},
            "status": {"privacyStatus": privacy,
                       "selfDeclaredMadeForKids": False},
        },
        media_body=media,
        fields="id",
    )
    resp = None
    while resp is None:
        status, resp = request.next_chunk(num_retries=5)
        if status and progress:
            progress(status.progress())
    if progress:
        progress(1.0)
    return resp["id"]


# --- TikTok (unofficial, sessionid cookie automation) ------------------------

# Module-level binding of tiktok_uploader.upload.upload_video, set lazily so
# the heavy import stays out of server startup and tests can monkeypatch it.
_tiktok_upload_fn = None


def _ensure_tiktok_fn():
    global _tiktok_upload_fn
    if _tiktok_upload_fn is None:
        from tiktok_uploader.upload import upload_video
        _tiktok_upload_fn = upload_video
    return _tiktok_upload_fn


def _redact_sessionid(msg: str, sessionid: str) -> str:
    """Replace every plausible encoding of the sessionid with ***."""
    import urllib.parse
    out = msg
    for variant in (
        sessionid,
        urllib.parse.quote(sessionid),
        urllib.parse.quote_plus(sessionid),
        urllib.parse.quote(sessionid, safe=""),
        repr(sessionid),
    ):
        if variant:
            out = out.replace(variant, "***")
    return out


def tiktok_upload(video_path: str, description: str = "",
                  tags: list[str] | None = None,
                  progress=None, headless: bool = True,
                  draft: bool = False) -> dict:
    """Upload one video with sessionid cookie auth; {'ok': True} on success.

    TikTok has no upload-progress API here — progress is emitted in stages.
    The sessionid must never appear in error messages.

    draft=True saves to the TikTok app's drafts instead of posting: the
    library always clicks the selector at config.selectors.upload.post, so
    we swap that selector to the draft button for the duration of the call.
    """
    tag_str = " ".join("#" + t.strip().lstrip("#") for t in (tags or []) if t.strip())
    # Limit applies to the FINAL text — tags are part of the description.
    full_desc = enforce_title_limit(
        "tiktok", f"{description} {tag_str}".strip())
    sessionid = str(load_creds().get("tiktok_sessionid") or "").strip()
    if not sessionid:
        raise RuntimeError(
            "Add your TikTok sessionid in Post → Connect TikTok first.")
    if progress:
        progress(0.05)
    try:
        fn = _ensure_tiktok_fn()
        if draft:
            from tiktok_uploader import config as tconfig
            # TikTok's upload page keeps the draft action on its own
            # data-e2e button; swap the "post" selector just for this call.
            tconfig.selectors.upload.post = (
                "//button[@data-e2e='draft_button' or "
                "contains(., 'Save as draft') or contains(., 'Draft')]")
        if progress:
            progress(0.4)
        try:
            fn(filename=video_path, description=full_desc, sessionid=sessionid,
               browser="chrome", headless=headless)
        finally:
            if draft:
                try:
                    from tiktok_uploader import config as tconfig
                    tconfig.selectors.upload.post = (
                        "//button[@data-e2e='post_video_button']")
                except Exception:
                    pass
    except Exception as exc:
        # Redact the sessionid in every form it could take (raw, URL-encoded,
        # plus-encoded, quoted-repr). Everything raised inside the try is
        # scrubbed — no ValueError passthrough, or a library error would
        # leak the cookie into the UI banner.
        raise RuntimeError(
            "TikTok upload failed: " + _redact_sessionid(str(exc), sessionid)
        ) from exc
    if progress:
        progress(1.0)
    return {"ok": True}
