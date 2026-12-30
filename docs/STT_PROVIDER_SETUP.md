# Speech provider setup and portability

Provider choices are grouped by language. “Verified” records an operator-reported combination already in use; it is not a benchmark or a credential check. New combinations and mock-tested integrations remain Unverified until someone tests them with real speech.

## Provider setup

- **Deepgram**: English is the operator-reported combination. Enter the key under Connections. The app uses Nova-3 by default; model selection is available where the provider supports it.
- **Google Cloud Speech-to-Text V1**: Malayalam is operator-reported. Use a service-account JSON file or supported Application Default Credentials. The app keeps an imported JSON file in managed private storage.
- **Sarvam**: Malayalam is operator-reported. The current adapter uses the existing Saaras v3 real-time route. It is retained for existing users; this work does not silently move accounts to a different model or quota.
- **AssemblyAI**: English Universal-3 Pro and Universal-3 Multilingual are offered where supported. The integration is not operator-verified in this project.
- **Gladia**: Uses the V2 live session API and a selected EU (`eu1`) or US (`us1`) processing region. Existing V1 settings have no known region, so confirm the processing region once before Start. Audio is never moved to another region automatically. Gladia V2 language selection is per stream; multilingual mode is not offered.
- **Azure Speech**: English and Malayalam (`en-US`, `ml-IN`) are available. Enter the Speech resource key and region in Connections/settings. This route has not been tested against a live Azure resource in this project. The Azure Speech SDK has separate Microsoft license terms.
- **Local Whisper**: Uses a local compatible transcription server. English selects an English model; other supported languages use the multilingual model. Multi-Language sends no language hint to the local server.
- **AI4Bharat IndicConformer**: Optional, Malayalam-only and local. Install a compatible NeMo ASR environment separately, accept any model access terms yourself, download the model yourself, then prepare a local `.nemo` artifact with AI4Bharat NeMo and choose that file. The gated Hugging Face model page requires the user to review/accept its access terms; the app does not sign in, accept terms, or download weights. It does not install NeMo or send audio to a remote model service. Moving to another computer requires selecting the model again. The model has 120M encoder parameters; actual memory, hardware compatibility and live performance remain unverified here.

## Portable settings

Choose **Prepare settings export**, set whether credentials are included, then save the password-protected `.vvsecure` file. Use a password of at least 12 characters and keep it separate from the export. The export uses scrypt and AES-256-GCM; authentication failure, a wrong password, or damaged bytes stop import before settings are applied. Credential inclusion is off by default. If enabled, provider credentials and the contents of a managed Google service-account JSON are encrypted into the export.

On the destination computer, import the `.vvsecure` file and enter the same password. Legacy unencrypted JSON settings files remain importable. Existing destination values and credentials are retained unless their corresponding imported fields are explicitly included. Device selections and local model paths are machine-specific; choose the microphone and AI4Bharat model again after import. Model weights themselves are never included.

## Official references

- [Gladia live V2 quickstart](https://docs.gladia.io/chapters/live-stt/quickstart) and [supported languages](https://eu.docs.gladia.io/languages/supported-languages/)
- [AssemblyAI streaming message sequence](https://www.assemblyai.com/docs/streaming/message-sequence)
- [Azure Speech Python setup](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/quickstarts/setup-platform?tabs=linux), [language support](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/language-support), and [SDK license terms](https://aka.ms/csspeech/license/)
- [AI4Bharat IndicConformer model card and access terms](https://huggingface.co/ai4bharat/indicconformer_stt_ml_hybrid_ctc_rnnt_large) and [AI4Bharat NeMo source/setup](https://github.com/AI4Bharat/NeMo)
- [Sarvam real-time speech API](https://docs.sarvam.ai/api/api-guides-tutorials/speech-to-text/realtime-streaming)
- [Deepgram models and languages](https://developers.deepgram.com/docs/models-languages-overview/)
