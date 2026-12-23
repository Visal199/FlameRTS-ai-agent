from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), extra="ignore")

    database_url: str = "postgresql+psycopg://agent:agent@localhost:5432/agent"

    # "ollama" runs a free model on this computer. "claude" uses the paid Claude API and needs a key.
    ai_provider: Literal["ollama", "claude"] = "ollama"

    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:4b"
    ollama_context: int = 16384  # how much the model can keep in mind, in tokens; more needs more memory
    ollama_temperature: float = 0.4  # lower is more careful and repeatable, higher more varied
    ollama_think: bool = True  # think before answering: slower, but far fewer mistakes with numbers

    anthropic_api_key: str = ""
    claude_model: str = "claude-sonnet-5-6"
    max_output_tokens: int = 32000  # per model call; includes the model's thinking
    max_agent_steps: int = 12  # model calls per question
    history_turns: int = 20  # earlier questions sent back to the model

    # The first account needs no code. After that, people need this code to
    # sign up; if it is empty, sign-up is closed.
    signup_code: str = ""
    # Lets anyone who can reach the app sign up when there is no code.
    # start.ps1 turns this on, because that app is only reachable from its own computer.
    open_signup: bool = False
    session_days: int = 14
    cookie_secure: bool = False  # set true when the site runs on https

    daily_message_limit: int = 100  # per person, last 24 hours
    max_upload_mb: int = 25

    static_dir: str = "../frontend/dist"


settings = Settings()
