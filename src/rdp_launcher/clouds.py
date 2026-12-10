"""Azure cloud definitions for AVD authentication and feed discovery."""

from __future__ import annotations

from dataclasses import dataclass

# Official Microsoft Azure Virtual Desktop Client ID (first-party public client).
AVD_CLIENT_ID = "a85cf173-4192-42f8-81fa-777a763e6e2c"
AVD_REDIRECT_URI = f"ms-appx-web://Microsoft.AAD.BrokerPlugin/{AVD_CLIENT_ID}"


@dataclass(frozen=True)
class AzureCloud:
    key: str
    label: str
    login_host: str
    avd_resource: str
    feed_discovery_url: str

    @property
    def authorize_url(self) -> str:
        return f"https://{self.login_host}/organizations/oauth2/v2.0/authorize"

    @property
    def token_url(self) -> str:
        return f"https://{self.login_host}/organizations/oauth2/v2.0/token"

    @property
    def avd_scope(self) -> str:
        return f"{self.avd_resource}/.default openid profile offline_access"


CLOUDS: dict[str, AzureCloud] = {
    "usgov": AzureCloud(
        key="usgov",
        label="Azure US Government",
        login_host="login.microsoftonline.us",
        avd_resource="https://www.wvd.azure.us",
        feed_discovery_url="https://rdweb.wvd.azure.us/api/arm/feeddiscovery",
    ),
    "commercial": AzureCloud(
        key="commercial",
        label="Azure Commercial",
        login_host="login.microsoftonline.com",
        avd_resource="https://www.wvd.microsoft.com",
        feed_discovery_url="https://rdweb.wvd.microsoft.com/api/arm/feeddiscovery",
    ),
}

CLOUD_ORDER = ("usgov", "commercial")


def get_cloud(key: str) -> AzureCloud:
    return CLOUDS.get(key, CLOUDS["commercial"])


def guess_cloud_for_upn(upn: str) -> str:
    """Heuristically chooses Azure US Government for .mil/.gov UPNs, else Commercial."""
    domain = upn.strip().lower().rsplit("@", 1)[-1]
    if domain.endswith(".mil") or domain.endswith(".gov") or domain.endswith(".us"):
        return "usgov"
    return "commercial"
