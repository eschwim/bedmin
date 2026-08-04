"""BedrockDownloader: scrapes Mojang's download page and installs the server binary."""

import logging
import re
import stat
import zipfile
from pathlib import Path

import requests
from tqdm import tqdm

from config import (
    API_USER_AGENT,
    BEDROCK_LINKS_API_URLS,
    BEDROCK_LINUX_DOWNLOAD_TYPE,
    BEDROCK_LINUX_URL_PREFIX,
    DOWNLOAD_CHUNK_SIZE,
    DOWNLOAD_TIMEOUT,
    MAX_RETRIES,
    PRESERVED_SERVER_FILES,
    REQUEST_TIMEOUT,
    RETRY_BACKOFF,
    USER_AGENT,
    VERSION_FILE_NAME,
)

logger = logging.getLogger(__name__)


def parse_version(version: str) -> tuple[int, ...] | None:
    """Return a comparable tuple for a dotted version string, or None if unparseable."""
    if not isinstance(version, str) or not version.strip():
        return None
    try:
        return tuple(int(part) for part in version.strip().split("."))
    except ValueError:
        return None


def is_newer_version(candidate: str, installed: str) -> bool | None:
    """Whether candidate is a strictly newer release than installed.

    Returns None when either version cannot be parsed, so callers can refuse to
    act on an ambiguous comparison rather than guessing.
    """
    new, current = parse_version(candidate), parse_version(installed)
    if new is None or current is None:
        return None
    return new > current


class BedrockDownloader:
    def __init__(self, cache_dir: Path) -> None:
        self._cache = cache_dir
        self._cache.mkdir(parents=True, exist_ok=True)
        self._session = requests.Session()
        self._session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "identity",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })

    def get_latest_version_url(self) -> tuple[str, str]:
        """
        Return (version, download_url) for the latest Bedrock Dedicated Server.

        Primary source: Minecraft's official download-links API — the same
        endpoint minecraft.net's download page calls.
        Fallback: the Minecraft Wiki, which can lag official releases.
        """
        try:
            return self._version_from_api()
        except Exception as exc:
            logger.warning(
                "Download links API failed (%s), falling back to the Minecraft Wiki...", exc
            )
        try:
            return self._version_from_wiki()
        except Exception as exc:
            raise RuntimeError(
                f"Could not determine the latest Bedrock server version: {exc}\n\n"
                "Pass a direct URL to skip version detection:\n"
                "  bedmin server create --name NAME "
                "--url https://www.minecraft.net/bedrockdedicatedserver/bin-linux/bedrock-server-X.Y.Z.zip"
            ) from exc

    def _version_from_api(self) -> tuple[str, str]:
        """Query the official download-links API for the Linux server URL."""
        logger.info("Fetching latest Bedrock server version from the Minecraft download API...")
        last_error: Exception | None = None

        for api_url in BEDROCK_LINKS_API_URLS:
            try:
                resp = requests.get(
                    api_url,
                    headers={"User-Agent": API_USER_AGENT},
                    timeout=REQUEST_TIMEOUT,
                )
                resp.raise_for_status()
                links = resp.json()["result"]["links"]
                url = next(
                    link["downloadUrl"]
                    for link in links
                    if link.get("downloadType") == BEDROCK_LINUX_DOWNLOAD_TYPE
                )
            except (requests.RequestException, ValueError, KeyError, TypeError, StopIteration) as exc:
                logger.debug("Download API host %s unusable: %r", api_url, exc)
                last_error = exc
                continue

            version = self._version_from_download_url(url)
            logger.info("Latest version (from download API): %s", version)
            return version, url

        raise RuntimeError(f"No usable response from the download API ({last_error!r})")

    def _version_from_wiki(self) -> tuple[str, str]:
        """Query the Minecraft Wiki MediaWiki API for the latest Linux server URL."""
        logger.info("Fetching latest Bedrock server version from Minecraft Wiki...")
        # Use a plain UA for the wiki — browser-spoofing headers cause 403 there
        resp = requests.get(
            "https://minecraft.wiki/api.php",
            params={
                "action": "parse",
                "page": "Bedrock_Dedicated_Server",
                "prop": "wikitext",
                "format": "json",
            },
            headers={"User-Agent": API_USER_AGENT},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()

        wikitext = resp.json()["parse"]["wikitext"]["*"]
        versions = re.findall(
            re.escape(BEDROCK_LINUX_URL_PREFIX) + r"bedrock-server-([\d.]+)\.zip",
            wikitext,
        )
        if not versions:
            raise RuntimeError("No Linux server URLs found in wiki page.")

        latest = sorted(versions, key=lambda v: tuple(int(x) for x in v.split(".")))[-1]
        url = f"{BEDROCK_LINUX_URL_PREFIX}bedrock-server-{latest}.zip"
        logger.info("Latest version (from wiki): %s", latest)
        return latest, url

    @staticmethod
    def _version_from_download_url(url: str) -> str:
        """Return the version from an official Linux server URL, rejecting anything else.

        Guards against a compromised or spoofed source pointing the download
        somewhere other than Mojang's own release path.
        """
        if not isinstance(url, str) or not url.startswith(BEDROCK_LINUX_URL_PREFIX):
            raise RuntimeError(
                f"Refusing download URL outside {BEDROCK_LINUX_URL_PREFIX}: {url!r}"
            )
        filename = url[len(BEDROCK_LINUX_URL_PREFIX):]
        match = re.fullmatch(r"bedrock-server-([\d.]+)\.zip", filename)
        if not match:
            raise RuntimeError(f"Unexpected download filename: {filename!r}")
        return match.group(1)

    def download(self, url: str, version: str, dest_dir: Path, force: bool = False) -> Path:
        """
        Download and extract the server to dest_dir.
        Uses a local cache so repeated installs of the same version skip re-downloading.
        Returns dest_dir.
        """
        zip_path = self._get_cached_zip(version)
        if zip_path and not force:
            logger.info("Using cached download for version %s", version)
        else:
            zip_path = self._download_zip(url, version)

        logger.info("Extracting server to %s ...", dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        self._extract(zip_path, dest_dir)

        # Mark executable
        binary = dest_dir / "bedrock_server"
        if binary.exists():
            binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP)

        # Write version file
        (dest_dir / VERSION_FILE_NAME).write_text(version)
        logger.info("Server version %s installed at %s", version, dest_dir)
        return dest_dir

    def get_installed_version(self, server_path: Path) -> str | None:
        version_file = server_path / VERSION_FILE_NAME
        if version_file.exists():
            return version_file.read_text().strip()
        return None

    # --- Private ---

    def _download_zip(self, url: str, version: str) -> Path:
        logger.info("Downloading Bedrock server %s ...", version)
        resp: requests.Response | None = None
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                resp = self._session.get(url, stream=True, timeout=DOWNLOAD_TIMEOUT)
                resp.raise_for_status()
                break
            except requests.RequestException as exc:
                if attempt == MAX_RETRIES:
                    raise RuntimeError(f"Download failed after {MAX_RETRIES} attempts: {exc}") from exc
                import time
                time.sleep(RETRY_BACKOFF * attempt)

        assert resp is not None
        total = int(resp.headers.get("content-length", 0))
        zip_path = self._cache / f"bedrock-server-{version}.zip"
        tmp_path = zip_path.with_suffix(".tmp")

        with tmp_path.open("wb") as f, tqdm(
            total=total,
            unit="B",
            unit_scale=True,
            unit_divisor=1024,
            desc=f"bedrock-server-{version}.zip",
        ) as bar:
            for chunk in resp.iter_content(DOWNLOAD_CHUNK_SIZE):
                f.write(chunk)
                bar.update(len(chunk))

        tmp_path.rename(zip_path)
        logger.debug("Cached zip at %s", zip_path)
        return zip_path

    def _extract(self, zip_path: Path, dest_dir: Path) -> None:
        with zipfile.ZipFile(zip_path) as zf:
            members = zf.namelist()
            for member in tqdm(members, desc="Extracting", unit="file"):
                if member in PRESERVED_SERVER_FILES and (dest_dir / member).exists():
                    continue
                zf.extract(member, dest_dir)

    def _get_cached_zip(self, version: str) -> Path | None:
        path = self._cache / f"bedrock-server-{version}.zip"
        return path if path.exists() else None
