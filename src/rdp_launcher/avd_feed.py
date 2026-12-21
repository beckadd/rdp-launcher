"""AVD ARM feed discovery, ResourceCollection XML parsing, and RDP download."""

from __future__ import annotations

import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from .clouds import AzureCloud
from .config import AvdResource, default_cache_dir

USER_AGENT = "com.microsoft.rdc.linux/1.0"


class FeedError(RuntimeError):
    """Raised when AVD feed discovery or RDP download fails."""


class FeedAuthError(FeedError):
    """Raised when the AVD feed rejects the bearer JWT (HTTP 401)."""


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _http_get_text(url: str, access_token: str, accept: str) -> tuple[str, str]:
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": accept,
            "User-Agent": USER_AGENT,
            "X-MS-User-Agent": USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            content_type = resp.headers.get("Content-Type", "")
            return resp.read().decode("utf-8-sig", errors="replace"), content_type
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        if exc.code == 401:
            www_auth = exc.headers.get("WWW-Authenticate", "") if exc.headers else ""
            detail = www_auth or body or exc.reason
            raise FeedAuthError(
                f"AVD feed rejected access token (HTTP 401): {detail}"
            ) from exc
        raise FeedError(
            f"AVD feed request failed (HTTP {exc.code}): {body or exc.reason}"
        ) from exc
    except OSError as exc:
        raise FeedError(f"AVD feed request failed: {exc}") from exc


def parse_feed_discovery_urls(payload: str, base_url: str) -> list[str]:
    """Extracts secondary feed URLs from a FeedDiscovery / TenantFeedURLs XML or JSON document."""
    text = payload.lstrip("\ufeff").strip()
    if not text:
        return []

    if text.startswith(("{", "[")):
        try:
            data = json.loads(text)
        except ValueError:
            return []
        urls: list[str] = []
        items = (
            data
            if isinstance(data, list)
            else data.get("feeds") or data.get("workspaces") or []
        )
        for item in items:
            if isinstance(item, str) and item.startswith("http"):
                urls.append(item)
            elif isinstance(item, dict):
                for key in ("url", "URL", "feedUrl", "feed_url", "FeedURL"):
                    val = item.get(key)
                    if isinstance(val, str) and val:
                        urls.append(urllib.parse.urljoin(base_url, val))
        return urls

    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return []

    if _local_tag(root.tag) == "ResourceCollection":
        return []

    urls = []
    for elem in root.iter():
        tag = _local_tag(elem.tag).lower()
        if tag in ("tenantfeedurl", "feed", "workspace", "resourcefeed"):
            for attr in ("FeedURL", "FeedUrl", "URL", "Url", "url", "href"):
                val = elem.attrib.get(attr)
                if val:
                    urls.append(urllib.parse.urljoin(base_url, val))
            if elem.text and elem.text.strip().startswith("http"):
                urls.append(elem.text.strip())
    return list(dict.fromkeys(urls))


def parse_resource_collection_xml(xml_text: str, base_url: str) -> list[AvdResource]:
    """Parses a [MS-TSWP] <ResourceCollection> XML feed into AvdResource items."""
    try:
        root = ET.fromstring(xml_text.lstrip("\ufeff"))
    except ET.ParseError as exc:
        raise FeedError(f"Could not parse AVD resource feed XML: {exc}") from exc

    resources: list[AvdResource] = []
    for pub in root.iter():
        if _local_tag(pub.tag) != "Publisher":
            continue
        workspace = pub.attrib.get("Name") or pub.attrib.get("ID") or "AVD Workspace"
        for res in pub.iter():
            if _local_tag(res.tag) != "Resource":
                continue
            res_id = res.attrib.get("ID") or res.attrib.get("Alias") or ""
            title = res.attrib.get("Title") or res.attrib.get("Alias") or res_id
            res_type = res.attrib.get("Type") or "Desktop"
            rdp_url = ""
            for rf in res.iter():
                if _local_tag(rf.tag) == "ResourceFile":
                    url = rf.attrib.get("URL") or rf.attrib.get("Url") or ""
                    if url:
                        rdp_url = urllib.parse.urljoin(base_url, url)
                        break
            if title and rdp_url:
                resources.append(
                    AvdResource(
                        resource_id=res_id or title,
                        title=title,
                        workspace=workspace,
                        rdp_url=rdp_url,
                        resource_type=res_type,
                    )
                )
    return sorted(resources, key=lambda r: (r.workspace.lower(), r.title.lower()))


def discover_avd_resources(cloud: AzureCloud, access_token: str) -> list[AvdResource]:
    """Fetches all AVD desktops and RemoteApps available to the signed-in account."""
    accept = (
        "application/x-msts-radc-discovery+xml;v=2.0, "
        "application/x-msts-webfeed-login+xml, "
        "application/xml, application/json"
    )
    payload, _ = _http_get_text(cloud.feed_discovery_url, access_token, accept=accept)
    feed_urls = parse_feed_discovery_urls(payload, cloud.feed_discovery_url)

    all_resources: list[AvdResource] = []
    seen_ids: set[str] = set()

    if not feed_urls:
        for item in parse_resource_collection_xml(payload, cloud.feed_discovery_url):
            if item.resource_id not in seen_ids:
                seen_ids.add(item.resource_id)
                all_resources.append(item)
        return all_resources

    for feed_url in feed_urls:
        feed_xml, _ = _http_get_text(
            feed_url,
            access_token,
            accept="application/x-msts-radc-discovery+xml;v=2.0, application/xml",
        )
        for item in parse_resource_collection_xml(feed_xml, feed_url):
            if item.resource_id not in seen_ids:
                seen_ids.add(item.resource_id)
                all_resources.append(item)

    return sorted(all_resources, key=lambda r: (r.workspace.lower(), r.title.lower()))


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" ._")
    return cleaned or "desktop"


def download_resource_rdp(
    upn: str,
    resource: AvdResource,
    access_token: str,
    cache_dir: Path | None = None,
) -> Path:
    """Downloads the signed .rdpw/.rdp file for an AVD resource into the local cache."""
    content, _ = _http_get_text(resource.rdp_url, access_token, accept="*/*")
    acct_hash = hashlib.sha256(upn.strip().lower().encode("utf-8")).hexdigest()[:12]
    res_hash = hashlib.sha256(resource.resource_id.encode("utf-8")).hexdigest()[:8]
    target_dir = (cache_dir or default_cache_dir()) / "feeds" / acct_hash
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{_safe_filename(resource.title)}-{res_hash}.rdpw"
    target.write_text(content, encoding="utf-8")
    target.chmod(0o600)
    return target
