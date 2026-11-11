# Data Storage Optimization: research notes

*Researched on 11 November 2026*

These notes list every tool and method we looked at, for each job in the app (working name: Slimstore), with a verdict and the sources. The choices we took from them are in the [main document](requirements.md), under "Technical choices (draft)".

**How far to trust this.** Most speed and accuracy figures below come from blogs and from the makers of the tools, and public leaderboards change often. Treat the figures as leads. The trials on our own recordings decide.

## 1. Speech to text

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| Whisper large-v3-turbo | The well-known open model. 99 languages, and it runs on every kind of machine. | Our default. |
| KB-Whisper | Whisper retrained on Swedish by KBLab at Sweden's National Library. Comes in the formats faster-whisper and whisper.cpp use. | Use for Swedish recordings. Its makers report word errors of 5.4, 4.1 and 5.2 on three Swedish tests, against 7.8, 9.5 and 11.3 for Whisper large-v3: about 47% fewer on average. |
| Parakeet TDT v3 (NVIDIA) | A much faster model covering 25 European languages. | Try for English where speed matters. One Mac test: 35 minutes of sound in 18 seconds, against 3 minutes for Whisper turbo. One table suggests it is weaker on Swedish (15.1% word errors against 7.9%), so not for Swedish. |
| Nemotron 3.5 Transcribe, Qwen3-ASR, Granite Speech 5.0, Cohere Transcribe | The leaders on the public English leaderboard in late 2026, at roughly 5 to 6% word errors. | Candidates for the PC later. They are aimed at NVIDIA hardware, and we could not confirm they run well on a Mac. |
| Online services | | Not allowed until Ericsson says so. |

How the model is run matters on a Mac. faster-whisper uses only the processor there, at roughly 8 to 12 times real time by one source. Mac-specific runners (mlx-whisper, WhisperKit, parakeet-mlx) are faster.

## 2. Who is speaking

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| pyannote Community-1 | The current open version of the main tool for telling speakers apart. Needs a free account to download. | Our pick, added last. |
| WhisperX | Bundles Whisper, precise word times and pyannote in one tool. | The simplest route once speaker names are added. |
| Sortformer (NVIDIA) | Built for live use on NVIDIA hardware. | Not needed. |
| DiariZen | An open alternative that did well in one independent test. | Worth a look if pyannote disappoints. |

## 3. Finding the slides in a recording

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| Match each picture to the known PDF slides | Compare one picture per second with the slides we already have. | Replaced: we now find the stretches first and match one picture per stretch, about 40 comparisons in place of 7,200. |
| slide-lecture-sync | A Python project that gives the time span of each slide of a given PDF. | Ready-made, worth a trial. |
| Slideo | Matches video pictures to PDF pages. Written in Rust, a proof of concept, GPL-3.0 licence. | Worth reading for its method. |
| MaViLS | A research method that combines the text on the slide, the picture and the speech. Code and test data are public. | The best source of ideas for hard cases. |
| Compare one picture per second, our own code | Call it a new slide when the picture changes and then stays still. | Fallback if PySceneDetect disappoints. |
| PySceneDetect | Rule-based detection of changes, reading the video directly. | Our pick for finding the stretches. See section 16. |
| TransNetV2 | A neural detector built for film cuts. More accurate than PySceneDetect on film. | More than slides need, and not tested on slides. |
| video2slides, slideextract | Small projects that pull unique slides out of a lecture video. | Worth a quick trial. |
| slidegeist, lecture2notes | Projects that give slides together with a timed transcript. | The closest to an all-in-one tool. Try slidegeist first. |

## 4. Reading text on pictures

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| Tesseract | The classic open text reader. Already installed. | Start here. |
| GLM-OCR | A small new model (about 0.9 billion parameters, MIT licence) that runs through Ollama. | Try it if Tesseract struggles. |
| PaddleOCR-VL | A small model at or near the top of current benchmarks. Apache 2.0 licence. | The accuracy leader among small models. |
| DeepSeek-OCR, olmOCR | Larger models aimed at very large batches of documents. | Not needed at our size. |

The newer models can also describe a slide's layout in text. That covers the brief's idea of describing a slide so it can be recreated.

## 5. What to keep from a recording

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| Text and slides (level A) | The brief's own idea. About 2 MB for two hours. | The largest saving. |
| Level A plus compressed sound (level B) | Sound stored in the Opus format at 16 to 24 kbit per second, the range its standard recommends for speech. Two hours come to about 14 to 22 MB by our calculation. | Our addition. People can still listen. |
| A smaller video (level C) | ffmpeg with the AV1 format, its screen-content mode, a low picture rate, and dropping repeated pictures. | For recordings that must stay as video. We found no reliable figure for the saving, so it has to be measured. |

## 6. One AI model that watches the whole video

Open models that run locally (LLaVA-Video, the Qwen-VL family, MiniCPM-V, InternVL) still trail the closed online models on long videos. They usually look at only 16 to 32 pictures per video, so they would miss most slides in a two-hour recording. Verdict: not for the core. A model like this could describe a single picture that matched no slide.

## 7. Search by meaning

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| EmbeddingGemma 2 | Google's open model, released 6 October 2026, Apache 2.0 licence. It puts text, pictures, video and sound in one space. Small: reports give about 567 MB of memory. | Try first. A typed question can find a slide picture. We found no public test scores yet. |
| Qwen3-Embedding | Open, Apache 2.0, in three sizes. The smallest (0.6 billion parameters) is the usual local pick for text. | The comparison for text. |
| BGE-M3 | An older model that handles many languages. | Fallback. |
| harrier-oss-v1-27b | The top open score for many languages in October 2026. 27 billion parameters. | Too heavy for the laptop. |
| ColPali family | Models that search pictures of pages directly, such as ColQwen. | A later extension for charts and diagrams. |

**From a public demonstration** ("Building a Video RAG with EmbeddingGemma2", Sam Witteveen). He built question answering over 15 videos with EmbeddingGemma 2 and Gemma 4. What we took from it:

- Text alone was the strongest single signal. Pictures and sound are an addition.
- The right piece came first about 60% of the time, and within the top 10 about 87% of the time. So the answering model should get several pieces.
- Shortening the numbers saves space but cost accuracy: about 36% at the shortest.
- His test method: the language model writes a question for each piece, then search is scored on finding that piece.
- Whisper transcribed a little better than the general model.
- He keeps every video, so his approach alone saves no storage.

## 8. Putting the best results first

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| No reranker | Use the search order as it is. | Start here. |
| BGE-reranker-v2-m3 | Open, Apache 2.0, many languages. The usual first choice. | Add if our test shows the right piece is found but ranked low. |
| Qwen3-Reranker | Open, in three sizes. | The alternative to compare. |
| Jina rerankers | Strong, but one version's licence forbids commercial use. | Check the licence first. |

## 9. Answering questions

Guides for a Mac with 24 GB of memory point to models of about 27 billion parameters from the Qwen family, or the larger Gemma 4 sizes. Gemma 4 at 12 billion parameters is listed for smaller machines. The guides disagree on exact model names, so check Ollama's library before downloading. Our plan: start with llama3.1, which is installed, then try Gemma 4 at 12 billion parameters, which leaves memory free for the rest of the app.

## 10. Reading documents

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| PyMuPDF | Fast reader for normal PDFs. In one test it matched a heavier tool's output while running about 27 times faster. | Our pick. Its licence is AGPL or paid, which matters for a commercial product. |
| MarkItDown | Microsoft's open tool for Office files. | Our pick for PowerPoint. Weak on PDFs. |
| Docling | IBM's open tool. Understands page layout. Heavy: about 2 GB of models. | Alternative for difficult PDFs. |
| MinerU, Marker | The top scorers on difficult and scanned PDFs. They want a graphics card. | For scanned documents, later. |

## 11. Fingerprints and nearly-the-same content

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| SHA-256 | The standard fingerprint for a whole file. | Our pick. It is the accepted standard, and Apple's chips speed it up. |
| BLAKE3 | A newer fingerprint. One test found it almost ten times faster on a 1 GB file. | Switch only if fingerprinting becomes the slow step. Not an official standard. |
| Perceptual hash (pHash) | A code for a picture that survives small changes. A resized or recompressed copy usually differs in only a few of its 64 bits. | Our pick for "looks the same". |
| PDQ | A similar code made by Meta. | Alternative. |
| Picture comparison with an AI model | Turn each picture into numbers and compare them. More robust, slower. | Our second check, used only when fingerprints are close. Sources recommend exactly this two-step approach. |
| MinHash | Finds texts that share most of their words. | Our pick for nearly-the-same text. It scored 0.742 against 0.612 for SimHash in the one test we found. |
| SimHash | An older method for the same job. | Not chosen. |

## 12. Ready-made duplicate finders

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| fclones | The fastest in published tests: about 35 seconds on 1.46 million files, against over 2 minutes for czkawka and rmlint and 5 minutes for jdupes. The test was run by its own author. | Use as a check on our duplicate results. |
| czkawka | Finds duplicates, empty files, broken files, similar pictures and similar videos. | Use as a check. Its "similar videos" could later find one recording saved in two formats. |
| rmlint, jdupes | Older tools for the same job. | Not needed. |

## 13. Where the search numbers are stored

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| sqlite-vec | An add-on that lets SQLite store and compare these numbers. | Our pick. Everything stays in the one catalogue file. |
| LanceDB | A database for these numbers that also runs inside the app. | Alternative if the collection grows large. |
| DuckDB | A database built for analysis. About three times faster than sqlite-vec in one test of a million rows. | Not needed at our size. |
| Qdrant | A separate server for very large collections. | For a real deployment, later. |

## 14. Shrinking PDFs and storing pictures

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| Ghostscript | Saves a PDF again with smaller pictures. AGPL licence. | Our pick for PDFs full of pictures. |
| qpdf | Tidies a PDF's structure without touching picture quality. | A safe first step. Saves less. |
| pdfcpu | Can remove repeated content inside a PDF. | Worth a trial. |
| WebP with no loss of quality | Keeps text sharp. One source says it is often 20 to 30% smaller than PNG. | Our pick for slide pictures. |
| PNG | The safe standard for pictures with text. Larger. | Fallback. |
| AVIF | Compresses best, but is very slow to make. | Not for now. |
| JPEG XL | Good for pictures with text, but few programs open it. | Not chosen. |
| JPEG | Blurs the edges of text. | Not for slides. |

## 15. Taking the sound and pictures out of a recording

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| ffmpeg, as a separate program | The standard tool. Reads nearly every format. | Our pick. |
| PyAV | ffmpeg's engine used from inside Python. faster-whisper already includes it. | Alternative with no temporary files, but more code. |
| OpenCV | A picture library. It was the fastest at reading pictures in order in one 2024 test. | Cannot read sound, so not enough alone. |
| TorchCodec | PyTorch's own reader, strongest when jumping around inside many videos. | No clear gain for reading one recording from start to end. |
| decord | An older reader for AI work. One comparison warns of memory problems. | Not chosen. |
| ffmpeg 8's Whisper filter | Since version 8.0 (22 August 2025), ffmpeg can turn speech into text itself, through whisper.cpp. It needs a build with that option switched on. | Interesting, but it ties us to one speech engine. |

Other facts:

- Speech-to-text engines such as Whisper and Parakeet expect sound with one channel at 16,000 samples per second.
- faster-whisper can read a video file directly and take out the sound itself, so a separate sound file is optional with that engine.
- In one older test, ffmpeg took about 1 minute 36 seconds to go through a 38-minute file, because it reads the whole file even when it keeps few pictures.
- Jumping straight to a chosen moment is fast. That suits the later step of taking one full-size picture per slide.

## 16. Removing repeated pictures from a recording

| Option | What it is | Verdict |
|----------------------|------------------------------------------|----------------------------------------|
| PySceneDetect | Open source under the BSD licence, version 0.7.3 from 8 November 2026, about 4,200 stars on GitHub. Reads the video directly and gives the start and end of each stretch. Five ways to spot a change, one of them based on picture fingerprints. It can ignore part of the picture, shrink pictures for speed, set a minimum stretch length, and write a spreadsheet of how much each picture differs from the last, for tuning. Its documentation advises against skipping pictures except at very high frame rates. One user reported about 20 minutes for an 80-minute H.265 video, and its makers say it lacks proper multi-threading. | Our pick for finding the stretches. We checked the version and features by installing it. |
| vid2slides | Made for Zoom and Meet recordings. Drops pictures that are mostly a face, finds a frame around the slides, spots slide changes with a hidden Markov model, and reads text with Tesseract. Last updated in 2020, needs conda, Linux or Mac only. | We copy its face filter and its slide-area detection, not the whole tool. |
| Our own code with imagehash | Compare the fingerprint of each picture with the one before, and keep one picture per stretch that stays the same. | Replaced by PySceneDetect for finding the stretches. imagehash is still used for merging repeats and matching the PDF. |
| ffmpeg freezedetect | Reports stretches where the mean difference between pictures stays under a noise level for at least a set time (by default -60 dB and 2 seconds). | Fast first try. Sensitive to anything moving in the picture. |
| ffmpeg select with a scene score, or scdet | Keeps or reports pictures where the change from the previous one passes a threshold. One tool uses 0.20, slidegeist uses 0.025 as its starting point, and scdet suggests 8 to 14 on its own scale. | Alternative. |
| ffmpeg mpdecimate | Drops nearly identical pictures. A 2026 change adds a mode that keeps one picture for each long run of repeats; we did not check which release has it. | Possible, but it gives no time spans directly. |
| Opencast video segmenter | Gives the exact times of slide changes in Opencast, a lecture-recording system. Uses ffmpeg's scene detection, a minimum segment length (60 seconds by default) and a stability setting. | Proven method to copy. |
| slidegeist | Slides and a timed transcript from a lecture video. Uses Opencast's tuning approach and takes each slide's picture 80% of the way through its stretch. | Baseline to compare against. |
| video2slides | Picture comparison or background modelling, then removes repeats with dhash, phash or ahash fingerprints. A study of the same approach found that a speaker's face moving produced many extra pictures. | Alternative baseline. |
| Video-2-Slide-Extractor | An OpenCV tool with a stability check and a similarity threshold for repeats. | Worth reading. |
| captube | A Rust tool that turns a slide lecture into a PDF of its unique slides, using ffmpeg's key pictures and fingerprints. | Shows the same idea. |
| imagededup | Finds duplicate and nearly duplicate pictures with four kinds of fingerprint or an AI model. Its documentation says fingerprints work well for exact or near-exact copies and the AI model for altered pictures. | Alternative for merging repeats. |

When we installed PySceneDetect's faster video reader on the Mac, it brought a second copy of ffmpeg's libraries next to OpenCV's, and macOS warned that this "may cause spurious casting failures and mysterious crashes". PySceneDetect can also read the video through OpenCV alone.

## 17. Turning speech into text in practice

| Point | What we found |
|----------------------|----------------------------------------------------------------------|
| faster-whisper version | 1.2.1, from 31 October 2025, is the newest release we found. |
| What it offers | A built-in Silero speech detector that skips silence, a batched mode that reads several stretches of sound at once, and int8 settings for running on a processor. |
| Invented text in silence | A known Whisper problem. The usual advice is to run a speech detector first, so silence never reaches the model. A speech detector can also drop quiet speech. |
| Repeated text | Whisper normally uses the text it just wrote as a hint for the next window, so one mistake can spread. Sources advise switching that off. A 2026 study measured very large error increases from it on one test set. |
| Spotting repeats | faster-whisper flags output that compresses too well, which is the mark of repeated text, and can try again. A filter for repeated phrases is also advised. |

## Sources

**Speech to text and speakers**

- [Speech-to-text leaderboard 2026](https://www.codesota.com/speech/stt-leaderboard)
- [Northflank: best open source speech-to-text in 2026](https://northflank.com/blog/best-open-source-speech-to-text-stt-model-in-2026-benchmarks)
- [Parakeet vs Whisper vs Nemotron](https://openwhispr.com/blog/parakeet-vs-whisper-vs-nemotron)
- [KB-Whisper large, model card](https://huggingface.co/KBLab/kb-whisper-large)
- [On-device speech-to-text on Apple silicon](https://dev.to/konrad_sierzputowski_c86a/how-i-benchmarked-on-device-speech-to-text-on-apple-silicon-whisper-vs-parakeet-dne)
- [Whisper large-v3-turbo vs Parakeet](https://www.arunbaby.com/speech-tech/0073-whisper-vs-parakeet-asr-decision/)
- [pyannote: top speaker diarization models in 2026](https://www.pyannote.ai/blog/top-7-speaker-diarization-apis-and-models-in-2026)
- [Benchmarking Diarization Models](https://arxiv.org/html/2509.26177v1)
- [WhisperX: diarization and word-level timestamps](https://www.forasoft.com/learn/ai-for-video-engineering/articles-ai/whisperx-diarization-word-level-timestamps)

**Slides and pictures**

- [PySceneDetect and TransNetV2 compared](https://arxiv.org/pdf/2501.03575)
- [slide-lecture-sync](https://github.com/DanValnicek/slide-lecture-sync)
- [Slideo](https://github.imc.re/hediet/slideo/blob/master/README.md)
- [MaViLS, Interspeech 2024](https://www.isca-archive.org/interspeech_2024/anderer24_interspeech.pdf)
- [video2slides](https://github.com/binh234/video2slides)
- [slideextract](https://github.com/szanni/slideextract)
- [slidegeist](https://pypi.org/project/slidegeist/)
- [lecture2notes](https://github.com/HHousen/lecture2notes/blob/96a03e1e830f8b3de6e31a919ae1dc9e5af0c354/doc/getting-started/about.rst)
- [Roboflow: best open-source OCR models in 2026](https://roboflow.com/blog/best-open-source-ocr-models)
- [Best local OCR models 2026](https://vdf.ai/blog/best-local-ocr-models/)
- [Perceptual image hashing guide](https://mixpeek.com/guides/perceptual-image-hashing-near-duplicate-detection)
- [How to choose a duplicate detection method](https://dataeval.readthedocs.io/en/v1.0.0-rc0/notebooks/h2_choose_duplicate_detection_method.html)
- [Image formats compared, 2026](https://dev.to/pixotter/jpeg-xl-vs-avif-vs-webp-which-format-wins-in-2026-3g6c)

**Sound and video**

- [RFC 7587, Opus bitrates for speech](https://www.rfc-editor.org/rfc/rfc7587.html)
- [Opus recommended settings](https://wiki.xiph.org/Opus_Recommended_Settings)
- [FFmpeg AV1 encoding guide](https://trac.ffmpeg.org/wiki/Encode/AV1?version=52)
- [Long video understanding, CVPR 2026](https://openaccess.thecvf.com/content/CVPR2026/papers/Doorenbos_Video_Panels_for_Long_Video_Understanding_CVPR_2026_paper.pdf)

**Taking the sound and pictures out of a recording**

- [A new "whisper" audio filter in FFmpeg](https://www.neowin.net/news/a-powerful-new-whisper-audio-filter-brings-ai-transcription-to-ffmpeg/)
- [FFmpeg 8.0 integrates Whisper](https://heise.de/-10522091)
- [TorchCodec announcement](https://pytorch.org/blog/torchcodec/)
- [Python video decoders compared](https://gh.hhj520.top/NevermindNilas/python-decoders-benchmarks)
- [Fast video reading in Python](https://towardsdatascience.com/lightning-fast-video-reading-in-python-c1438771c4e6)
- [How to extract frames from video with FFmpeg](https://dev.to/javidjamae/how-to-extract-frames-from-video-with-ffmpeg-7kk)
- [Fastest way to extract frames using ffmpeg](https://dev.library.kiwix.org/content/stackoverflow_en_nopic_2021-08/questions/10957412/fastest-way-to-extract-frames-using-ffmpeg)
- [faster-whisper: how it reads sound](https://github.com/SYSTRAN/faster-whisper/blob/2036d126343053c15ec9009df49b62a17126f81f/faster_whisper/audio.py)
- [Extracting sound for Whisper](https://dev.to/kyle_clipspeedai/how-to-extract-audio-from-video-and-transcribe-it-with-whisper-api-38c0)

**Removing repeated pictures**

- [PySceneDetect changelog](https://scenedetect.com/changelog/)
- [PySceneDetect command-line documentation](https://scenedetect.com/cli)
- [PySceneDetect speed discussion](https://www.github.com/Breakthrough/PySceneDetect/issues/342)
- [SceneStats, on PySceneDetect's performance limits](https://github.com/Breakthrough/SceneStats)
- [PySceneDetect licence](https://scenedetect.com/copyright)
- [vid2slides](https://github.com/patrickmineault/vid2slides)
- [ffmpeg freezedetect, source and options](https://ffmpeg.org/doxygen/8.0/vf__freezedetect_8c_source.html)
- [ffmpeg freezedetect, filter documentation](https://ayosec.github.io/ffmpeg-filters-docs/5.1/Filters/Video/freezedetect.html)
- [ffmpeg scdet filter](https://ayosec.github.io/ffmpeg-filters-docs/4.4/Filters/Video/scdet.html)
- [Opencast video segmentation](https://docs.opencast.org/r/12.x/admin/modules/videosegmentation/)
- [slidegeist](https://pypi.org/project/slidegeist/)
- [video2slides](https://github.com/binh234/video2slides)
- [Video to slides with background subtraction](https://learnopencv.com/video-to-slides-converter-using-background-subtraction/)
- [Study of the background estimation approach](https://cyberleninka.ru/article/n/develop-an-application-that-converts-videos-into-slides-utilizing-background-estimation-and-frame-differencing-in-opencv)
- [Video-2-Slide-Extractor](https://awesome.ecosyste.ms/projects/github.com%2Ftill0196%2Fvideo2slide_extractor)
- [captube](https://docs.rs/crate/captube/0.1.0/source/src/extract.rs)
- [imagededup](https://github.com/skysense/imagededup/blob/master/README.md)

**Turning speech into text in practice**

- [faster-whisper on Anaconda](https://anaconda.org/anaconda/faster-whisper)
- [faster-whisper review](https://www.promptquorum.com/power-local-llm/faster-whisper-review)
- [Why Whisper hallucinates on silence](https://www.dograh.com/feeds/blog/whisper-hallucination-silence)
- [Investigation of Whisper hallucinations](https://arxiv.org/html/2501.11378v1)
- [Study of previous-text conditioning in Whisper](https://arxiv.org/pdf/2603.06193)
- [Whisper repetition hallucination](https://yage.ai/share/whisper-repetition-hallucination-en-20260526.html)

**Search and answers**

- [Google Developers Blog: EmbeddingGemma 2](https://developers.googleblog.com/google-ai-edge-with-embeddinggemma-2/)
- [EmbeddingGemma 2: The Developer Guide](https://developers.googleblog.com/en/embeddinggemma-2-the-developer-guide/)
- [MarkTechPost: EmbeddingGemma 2 release](https://www.marktechpost.com/2026/10/06/google-deepmind-releases-embeddinggemma-2-a-740m-open-multimodal-embedding-model-built-on-gemma-4/)
- [Building a Video RAG with EmbeddingGemma2 (video)](https://www.youtube.com/watch?v=Q8T9lvtGFNw)
- [Best open-source embedding models for RAG in 2026](https://www.tigerdata.com/blog/finding-the-best-open-source-embedding-model-for-rag)
- [BentoML: open-source embedding models in 2026](https://www.bentoml.com/blog/a-guide-to-open-source-embedding-models)
- [ColPali engine](https://simple-repository.app.cern.ch/project/colpali-engine)
- [Best rerankers for RAG 2026](https://futureagi.com/blog/best-rerankers-for-rag-2026/)
- [Jina Reranker v3](https://cms.jina.ai/jina-reranker-v3-0-6b-listwise-reranker-for-sota-multilingual-retrieval/)
- [Best local models for a MacBook Pro M4 Pro with 24 GB](https://willitrunai.com/macs/m4-pro-24gb)
- [Best Ollama models 2026](https://www.morphllm.com/best-ollama-models)
- [Comparing embedded vector databases](https://www.actian.com/blog/developer/comparing-embedded-vector-databases/)
- [DuckDB vs SQLite for vector search](https://dailyaiworld.com/blogs/duckdb-vs-sqlite-analytical-query-latency-vector-agent-state-showdown)

**Documents and files**

- [Docling compared with Marker, MinerU, PyMuPDF4LLM and MarkItDown](https://docling.org/compare/)
- [Document parsing tools in 2026](https://stackbriefly.com/blog/document-parsing-tools-2026-docling-unstructured-tika-markitdown-pymupdf4llm)
- [PDF parsers for air-gapped systems](https://dev.to/ashokan/from-pdfs-to-markdown-evaluating-document-parsers-for-air-gapped-rag-systems-58eh)
- [text-dedup](https://github.com/ChenghaoMou/text-dedup)
- [In Defense of MinHash Over SimHash](https://arxiv.org/pdf/1407.4416)
- [fclones](https://x-cmd.com/install/fclones/)
- [rmlint benchmarks](https://rmlint.readthedocs.io/en/stable/_sources/benchmarks.rst.txt)
- [czkawka](https://github.com/qarmin/czkawka)
- [BLAKE3 announcement and tests](https://www.infoq.com/news/2020/01/blake3-fast-crypto-hash)
- [SHA-256 vs BLAKE3](https://mojoauth.com/security-guides/sha-256-vs-blake3)
- [Compressing PDFs on Linux](https://www.baeldung.com/linux/pdf-compress)
