import re
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

HERE = Path(__file__).resolve().parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    teams_data: Path = Path(".local-data")
    teams_api_base_url: str = "https://model-test.phate.dev/v1"
    teams_api_key: SecretStr = SecretStr("")
    teams_model: str = "muse-glimmer"
    teams_agent_timeout: int = Field(default=300, ge=10, le=1800)


settings = Settings()

# 模組層級路徑常數：函式以呼叫時讀取，方便測試替換（install_reveal.py 亦匯入 VENDOR）。
DATA = settings.teams_data.resolve()
ROOT = DATA / "workspaces"
VENDOR = DATA / "reveal"
STATE_DIR = DATA / "state"

SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SLIDE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
NO_STORE = {"Cache-Control": "no-store"}
REF_CATEGORIES = {"documents", "images", "research", "downloads"}
