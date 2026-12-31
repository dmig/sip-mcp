import re
from pathlib import Path

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="SIP_MCP_", extra="ignore"
    )
    state: Path = Path("state")
    origin: str = "https://sip.example.org"
    user: str = "operator"
    callback: str = "https://client.example.org/oauth/callback"
    connectors_ca: Path = Path("connectors-intermediate.pem")
    live: bool = False
    destinations: set[str] = set()
    inbound_brief: str = ""
    ari_url: str = "https://pbx.home.example:8089"
    ari_ca: Path | None = None
    ari_user: str = "sip-mcp"
    ari_password: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")
    model: str = Field("gpt-realtime", pattern="^[a-zA-Z0-9._-]+$")
    max_seconds: int = Field(300, ge=10, le=900)

    @model_validator(mode="after")
    def check(self):
        if self.live and not (self.ari_password and self.openai_api_key):
            raise ValueError("Live mode needs ARI and OpenAI credentials")
        if not re.fullmatch(r"https?://[A-Za-z0-9.-]+:[0-9]+", self.ari_url):
            raise ValueError("Use a private ARI origin including port")
        if any(not re.fullmatch(r"\+[1-9][0-9]{6,14}", n) for n in self.destinations):
            raise ValueError("Expected E.164 destinations")
        return self
