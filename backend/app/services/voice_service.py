"""
Voice Service — Azure OpenAI Whisper (STT) / Groq Whisper + Azure Speech (TTS) / edge-tts
Supports official Azure cognitive speech services with robust local fallbacks.
"""

import io
import os
import asyncio
import tempfile
from pathlib import Path
from dotenv import load_dotenv

# Try three candidate paths in order, fall back to CWD
_p1 = Path(__file__).resolve().parents[3] / ".env"
_p2 = Path(__file__).resolve().parents[2] / ".env"
_p3 = Path.cwd() / ".env"

if _p1.exists():
    load_dotenv(dotenv_path=str(_p1))
elif _p2.exists():
    load_dotenv(dotenv_path=str(_p2))
elif _p3.exists():
    load_dotenv(dotenv_path=str(_p3))
else:
    load_dotenv()

# ── Azure config ─────────────────────────────────────────────────────────────
AZURE_OPENAI_ENDPOINT = os.getenv("AZURE_OPENAI_ENDPOINT", "")
AZURE_OPENAI_KEY = os.getenv("AZURE_OPENAI_KEY", "")
AZURE_OPENAI_VERSION = os.getenv("AZURE_OPENAI_VERSION", "2024-08-01-preview")
AZURE_OPENAI_WHISPER_DEPLOYMENT = os.getenv("AZURE_OPENAI_WHISPER_DEPLOYMENT", "whisper")

AZURE_SPEECH_KEY = os.getenv("AZURE_SPEECH_KEY", "")
AZURE_SPEECH_REGION = os.getenv("AZURE_SPEECH_REGION", "")

# Map of 2-letter lang codes to ISO-639-1 for Whisper language hint
LANG_TO_WHISPER = {
    "hi": "hi", "ta": "ta", "te": "te", "mr": "mr",
    "bn": "bn", "en": "en", "gu": "gu", "kn": "kn",
    "ml": "ml", "pa": "pa",
}

# Microsoft Neural voices per language
EDGE_TTS_VOICES = {
    "hi": ["hi-IN-SwaraNeural", "hi-IN-MadhurNeural"],
    "ta": ["ta-IN-PallaviNeural", "ta-IN-ValluvarNeural"],
    "te": ["te-IN-ShrutiNeural", "te-IN-MohanNeural"],
    "mr": ["mr-IN-AarohiNeural", "mr-IN-ManoharNeural"],
    "bn": ["bn-IN-TanishaaNeural", "bn-IN-BashkarNeural"],
    "en": ["en-IN-NeerjaNeural", "en-IN-PrabhatNeural", "en-US-AriaNeural"],
    "gu": ["gu-IN-DhwaniNeural", "gu-IN-NiranjanNeural"],
    "kn": ["kn-IN-SapnaNeural", "kn-IN-GaganNeural"],
    "ml": ["ml-IN-SobhanaNeural", "ml-IN-MidhunNeural"],
    "pa": ["pa-IN-OjaswineNeural", "pa-IN-GurpreetNeural"],
}

# Domain-specific legal vocabulary prompt per language
LEGAL_PROMPTS = {
    "en": (
        "This is an Indian legal query. Common terms: FIR, IPC, BNSS, BNS, Section, "
        "Article, Bail, Warrant, Arrest, High Court, Supreme Court, RTI, NALSA, "
        "Advocate, Magistrate, Summons, Chargesheet, Cognizable, Non-cognizable."
    ),
    "hi": (
        "यह एक भारतीय कानूनी प्रश्न है। सामान्य शब्द: FIR, धारा, जमानत, वारंट, गिरफ्तारी, "
        "उच्च न्यायालय, सर्वोच्च न्यायालय, RTI, वकील, मजिस्ट्रेट, चालान, संज्ञेय।"
    ),
    "ta": (
        "இது ஒரு இந்திய சட்ட கேள்வி. பொதுவான சொற்கள்: FIR, பிரிவு, ஜாமீன், வாரண்ட், "
        "கைது, உயர் நீதிமன்றம், RTI, வழக்கறிஞர்."
    ),
    "te": (
        "ಇది ఒక భారతీయ న్యಾಯ ప్రశ్న. సాధారణ పదాలు: FIR, సెక్షన్, బెయిల్, వారెంట్, "
        "అరెస్టు, హైకోర్టు, RTI, న్యాయవాది."
    ),
    "kn": (
        "ಇದು ಒಂದು ಭಾರತೀಯ ಕಾನೂನು ಪ್ರಶ್ನೆ. ಸಾಮಾನ್ಯ ಪದಗಳು: FIR, ಸೆಕ್ಷನ್, ಜಾಮೀನು, "
        "ವಾರೆಂಟ್, ಬಂಧನ, ಹೈಕೋರ್ಟ್, RTI, ವಕೀಲ."
    ),
    "mr": (
        "हा एक भारतीय कायदेशीर प्रश्न आहे. सामान्य शब्द: FIR, कलम, जामीन, वॉरंट, "
        "अटक, उच्च न्यायालय, RTI, वकील."
    ),
}

import httpx


class VoiceService:
    def __init__(self):
        self._use_azure_openai = False
        self._azure_openai_client = None
        self._groq = None
        self._use_azure_speech = False

        # 1. Check if Azure OpenAI credentials are set for STT
        if AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_KEY and AZURE_OPENAI_WHISPER_DEPLOYMENT:
            try:
                from openai import AzureOpenAI
                self._azure_openai_client = AzureOpenAI(
                    api_key=AZURE_OPENAI_KEY,
                    api_version=AZURE_OPENAI_VERSION,
                    azure_endpoint=AZURE_OPENAI_ENDPOINT
                )
                self._use_azure_openai = True
                print(f"[VoiceService] Azure OpenAI Whisper initialized: {AZURE_OPENAI_WHISPER_DEPLOYMENT}")
            except Exception as e:
                print(f"[VoiceService] Azure OpenAI Whisper load failed: {e}")

        # 2. Check if Azure Speech credentials are set for TTS
        if AZURE_SPEECH_KEY and AZURE_SPEECH_REGION:
            try:
                import azure.cognitiveservices.speech as speechsdk
                # Test credentials initialization
                _ = speechsdk.SpeechConfig(subscription=AZURE_SPEECH_KEY, region=AZURE_SPEECH_REGION)
                self._use_azure_speech = True
                print(f"[VoiceService] Azure AI Speech initialized for TTS: {AZURE_SPEECH_REGION}")
            except Exception as e:
                print(f"[VoiceService] Azure AI Speech initialization failed: {e}")

        # 3. Fallback: Initialize Groq Client for STT
        if not self._use_azure_openai:
            import groq as groq_sdk
            from app.core.config import settings
            api_key = settings.GROQ_API_KEY.strip() if settings.GROQ_API_KEY else None
            if not api_key:
                print("[VoiceService] Warning: GROQ_API_KEY is not configured!")
                return

            configs = [
                {
                    "name": "Method 1: Proxy-aware (Default)",
                    "client": lambda: groq_sdk.Groq(api_key=api_key)
                },
                {
                    "name": "Method 2: Proxy-aware with verify=False",
                    "client": lambda: groq_sdk.Groq(api_key=api_key, http_client=httpx.Client(verify=False))
                },
                {
                    "name": "Method 3: Direct connection (Bypass proxy)",
                    "client": lambda: groq_sdk.Groq(api_key=api_key, http_client=httpx.Client(trust_env=False))
                },
                {
                    "name": "Method 4: Direct connection with verify=False",
                    "client": lambda: groq_sdk.Groq(api_key=api_key, http_client=httpx.Client(trust_env=False, verify=False))
                }
            ]

            for config in configs:
                print(f"[VoiceService] Testing Groq connection using {config['name']}...")
                try:
                    test_client = config["client"]()
                    test_client.models.list()
                    print(f"[VoiceService] Success! Groq connection established using {config['name']}")
                    self._groq = test_client
                    break
                except Exception as e:
                    print(f"[VoiceService] {config['name']} failed: {e}")

            if not self._groq:
                print("[VoiceService] WARNING: All connection strategies failed! Defaulting to Method 1.")
                self._groq = configs[0]["client"]()

    def transcribe(self, audio_bytes: bytes, lang: str = "hi") -> str:
        """STT: audio bytes (WebM) → text via Azure OpenAI Whisper or Groq Whisper."""
        lang_code = lang.split("-")[0].lower()
        whisper_lang = LANG_TO_WHISPER.get(lang_code, "hi")
        initial_prompt = LEGAL_PROMPTS.get(lang_code, LEGAL_PROMPTS["en"])
        audio_file = ("audio.webm", io.BytesIO(audio_bytes), "audio/webm")

        if self._use_azure_openai:
            try:
                response = self._azure_openai_client.audio.transcriptions.create(
                    model=AZURE_OPENAI_WHISPER_DEPLOYMENT,
                    file=audio_file,
                    language=whisper_lang,
                    prompt=initial_prompt,
                    temperature=0.0,
                )
                text = (response.text or "").strip()
                print(f"[STT] Azure Whisper transcribed ({lang_code}): '{text[:120]}'")
                return text
            except Exception as e:
                print(f"[STT] Azure Whisper error: {e}. Trying fallback...")

        # Fallback to Groq Whisper
        if self._groq:
            try:
                response = self._groq.audio.transcriptions.create(
                    model="whisper-large-v3-turbo",
                    file=audio_file,
                    language=whisper_lang,
                    prompt=initial_prompt,
                    temperature=0.0,
                    response_format="verbose_json",
                )
                text = (response.text or "").strip()
                print(f"[STT] Groq Whisper transcribed ({lang_code}): '{text[:120]}'")
                return text
            except Exception as e:
                print(f"[STT] Groq Whisper error: {e}")
                return ""
        return ""

    async def _synthesize_azure(self, text: str, voice: str, filepath: str) -> bool:
        """Helper to call official Azure Cognitive Speech SDK for TTS."""
        try:
            import azure.cognitiveservices.speech as speechsdk
            
            speech_config = speechsdk.SpeechConfig(subscription=AZURE_SPEECH_KEY, region=AZURE_SPEECH_REGION)
            speech_config.speech_synthesis_voice_name = voice
            audio_config = speechsdk.audio.AudioOutputConfig(filename=filepath)
            
            synthesizer = speechsdk.SpeechSynthesizer(speech_config=speech_config, audio_config=audio_config)
            
            # Run the synchronous speak call in an executor thread to not block the event loop
            def _speak():
                return synthesizer.speak_text_async(text).get()
            
            result = await asyncio.get_event_loop().run_in_executor(None, _speak)
            
            if result.reason == speechsdk.ResultReason.SynthesizingAudioCompleted:
                return True
            else:
                print(f"[TTS] Azure Speech synthesis failed: {result.reason}")
                return False
        except Exception as e:
            print(f"[TTS] Azure Speech SDK error: {e}")
            return False

    async def synthesize(self, text: str, lang: str = "hi", voice_index: int = 0) -> str:
        """TTS: text → mp3 path via Azure Cognitive Speech or edge-tts."""
        lang_code = lang.split("-")[0].lower()
        voices = EDGE_TTS_VOICES.get(lang_code, ["hi-IN-SwaraNeural"])
        
        if not isinstance(voice_index, int) or voice_index < 0 or voice_index >= len(voices):
            voice_index = 0
        voice = voices[voice_index]

        tmp = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False, prefix="sarathi_tts_")
        tmp.close()

        # 1. Try Azure Speech Service (official TTS)
        if self._use_azure_speech:
            success = await self._synthesize_azure(text, voice, tmp.name)
            if success:
                print(f"[TTS] Azure Speech voice={voice}, saved={tmp.name}")
                return tmp.name
            else:
                print("[TTS] Azure Speech failed. Trying edge-tts fallback...")

        # 2. Fallback to edge-tts (free neural voices)
        import edge_tts
        communicate = edge_tts.Communicate(text=text, voice=voice, rate="+5%", pitch="+0Hz")
        await communicate.save(tmp.name)
        print(f"[TTS] Fallback edge-tts voice={voice}, saved={tmp.name}")
        return tmp.name
