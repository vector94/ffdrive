"""shotdecider, the teammate's screenshot decider, copied from LukeSamuel04/slimstore-vision-lab at commit d114748:
src/shotdecider's contracts, core, utils/io, utils/ai and the stage workers. Its batch runner, HTML export and command
line are left out. Its imports point here. To take a later version, copy the same folders again, rewrite
`shotdecider.` to `ffdrive.engines.video.shotdecider.lab.` in the imports, and make the changes below again.

Changed for ffdrive:
- utils/ai: the model wrappers keep their names and methods but run on this laptop's libraries. llama_op asks Ollama
  (llama3.1:8b unless chosen) instead of llama.cpp; ocr_op reads with Tesseract instead of RapidOCR; mediapipe_op finds
  faces with OpenCV (YuNet, else the Haar cascade) instead of MediaPipe's person segmentation; whisper_op is gone.
- workers/audio_worker: what was said comes from ffdrive's transcript (`transcript`), not from subtitles or Whisper.
- workers/profile_worker: the planner asks Ollama when it has the model, and plans without it when Ollama is missing or
  stops answering.
- workers/sandbox: a task runs in this process, since Ollama holds the model in its own.
- contracts/config: AIRuntimeConfig names the Ollama model and address; the person model is the YuNet file that ships
  with the engine.
- contracts/schemas: the audio source "ffdrive_transcript".
- core/profiler_algos: a plan without the LLM's chapters is judged by the picture alone. The original did so only for
  silent videos, so a talk with speech and no LLM kept no screenshot.
"""
