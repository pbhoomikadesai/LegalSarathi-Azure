import os
# Hugging Face internal proxies will be handled dynamically in GroqService

from pydantic_settings import BaseSettings
from dotenv import load_dotenv

load_dotenv()

class Settings(BaseSettings):
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "").strip()
    LOCAL_MODEL_PATH: str = os.getenv("LOCAL_MODEL_PATH", "backend/data/models/legal-llama-1b.gguf")
    
settings = Settings()
settings.GROQ_API_KEY = settings.GROQ_API_KEY.strip()

if not settings.GROQ_API_KEY and not os.getenv("AZURE_OPENAI_KEY"):
    import logging
    logging.warning("Neither GROQ_API_KEY nor AZURE_OPENAI_KEY is configured! LLM services will fail.")
